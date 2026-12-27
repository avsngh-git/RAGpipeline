# 10. Research runs

A research run is one persisted execution of a question. This chapter explains what happens during a run and how to read its result. For the request and response format, see [HTTP API: research runs](04-http-api.md#research-runs).

## Modes

| | `quick` | `deep_research` |
| --- | --- | --- |
| Who decides the steps | Fixed code path | Code sets the order and the first searches; the models plan more and judge the evidence |
| Steps | `search_papers` (10 hits) → `search_evidence` within up to 5 candidates (30 results) → record relevant un-ingested papers → answer | `plan` → `execute` (search, find papers online, choose some, request the import) → (`wait_ingestion`, search the imported papers) → `evaluate` → repeat or answer |
| Tools available | Search only | `search_papers`, `search_evidence`, `get_paper`, `get_citations`, `get_references`, `find_related_papers`, `discover_papers`, `request_ingestion` |
| Model calls | One short call per passage to select lines, then one call to write (plus retries) | Plan and evaluate calls each round, one call to choose papers, then the answer calls |
| Can add papers | No | Yes, if the caller's key has `ingest` |

Both graphs are LangGraph state machines ([`graph_quick.py`](../../src/research_platform/agents/graph_quick.py), [`graph_deep.py`](../../src/research_platform/agents/graph_deep.py)) with a PostgreSQL checkpointer, so a run survives a process restart.

### The deep-research loop

1. **Plan.** The model receives the question, filters, the tool definitions and observations so far, and proposes an *action batch*: a list of native tool calls. The first plan always starts with two searches for the whole question, for papers and for passages, which code adds.
2. **Execute.** Code validates every action against its typed schema and budget, then runs it. Identical repeated actions are served from a ledger rather than re-executed. Observations are compact and structured; large results are stored by reference.
   OpenAlex is searched only when the model finds the library's evidence insufficient (step 4), or asks for it in its plan. After `discover_papers`, the 4B writer model sees the 10 closest papers that are not in the library and can be imported, and code requests the import of the first three it chooses ([ADR-0035](../adr/0035-code-driven-paper-import.md)).
3. **Wait for ingestion** (only if `request_ingestion` was accepted). The run enters `waiting_for_ingestion` and polls its request for up to 900 s, outside its active-time budget. When the worker publishes the next generation, the run switches to it once, searches the imported papers with the question, and puts their passages before the earlier evidence.
4. **Evaluate.** The 4B writer model, without thinking, decides whether the evidence is sufficient and, if not, proposes the next actions. When it finds the evidence insufficient for the first time and does not ask for an online search, code adds one.
5. Repeat until the evidence is sufficient, no actions remain, or a budget is exhausted; then **answer**.

Retrieved text is always treated as evidence, never as instructions. The model cannot raise budgets, choose arbitrary URLs, run SQL or touch files: tools expose only typed research operations.

## Budgets

Budgets are enforced in code, recorded in the run's provenance, and part of its configuration hash ([`RunBudgets`](../../src/research_platform/runs/contracts.py)).

| Budget | Default | Range | Limits |
| --- | --- | --- | --- |
| `max_plan_rounds` | 3 | 1–10 | Plan/evaluate rounds in `deep_research` |
| `max_actions_per_plan` | 4 | 1–10 | Tool calls in one action batch |
| `max_tool_calls` | 12 | 1–50 | Tool calls in the whole run |
| `max_citation_depth` | 2 | 0–3 | Hops of citation traversal |
| `max_evidence_passages` | 50 | 1–100 | Evidence handles (`E1`–`E50`) |
| `max_synthesis_tokens` | 8,000 | 500–32,000 | Source lines given to the writer, counted at two characters a token (evaluation prompts use half) |
| `max_model_retries` | 2 | 0–5 | Retries after invalid model output |
| `max_active_seconds` | 1,800 | up to 3,600 | Wall-clock time spent running |
| `max_resumes` | 2 | 0–5 | Restarts survived |
| `max_papers_per_wait` | 5 | 1–20 | Papers in one ingestion request. A run's own paper choice imports at most three |
| `max_ingestion_wait_seconds` | 900 | up to 3,600 | Time waiting for the worker |

## Synthesis

The answer is made in three steps ([ADR-0036](../adr/0036-answers-from-selected-source-lines.md)):

1. **Select** (`select-lines-v1`, the 2B model). One short call per passage gives up to three numbers of lines that answer the question or a part of it. A line is a sentence, or a table row with every value next to its column header.
2. **Rank.** The reranker scores the selected lines against the question and the best 24 are kept. If the best score is below 8.5, the evidence counts as weak.
3. **Write** (`write-claims-v1`, the 4B model). One call writes one to six claims, each with the numbers of the lines it rests on. A claim can combine lines from several papers.

On a 4 GB GPU the 4B model runs alone. The embedder and reranker move to the CPU during the writing call, so a search made at that moment is slower.

Invalid JSON is retried within `max_model_retries`.

## Claim checks

Every drafted claim gets a verdict ([`verification.py`](../../src/research_platform/agents/verification.py)):

| Verdict | When |
| --- | --- |
| `unknown_handle` | The claim cites no line that was shown to the model |
| `failed_checks` | One of the checks below failed |
| `kept` | All checks passed |

The checks are:

- **`is_a_statement`**: the claim has at least three content words.
- **`words_from_source`**: at least half of its content words occur in the cited lines, their caption, or the paper's title.
- **`numbers_from_source`**: every number in the claim occurs there.
- **`scope_words_from_source`**: words such as "significantly", "always", "only", "both", "all", "best" and "highest" are used only if the lines use them.
- **`names_from_source`**: every method or dataset name occurs there.

All drafted claims, with their verdicts and failed checks, are stored. The checks do not catch a claim that misreads its lines. In the development tests about 1 kept claim in 10 was wrong. A stricter judge later found 21 of 120 claims (18%) not fully supported ([benchmarks](../reference/benchmarks.md#answer-quality-baseline)). So the run page shows the exact lines under each claim.

A kept claim gets the support label `partial` when no single cited line holds about 55% of its content words. Such a claim often joins lines that belong apart, so the run page asks the reader to check it. The page also folds the answer after its first three claims, because later ones are more often beside the point. Nothing is removed ([ADR-0041](../adr/0041-fold-and-mark-claims.md)).

Runs from before ADR-0036 have one quote per claim and can also show the verdicts `not_shown` and `kept_as_quote`.

## Outcomes

| Outcome | Rule |
| --- | --- |
| `insufficient_evidence` | No line was selected, or no claim was kept |
| `answered` | At least one claim was kept, none was dropped and the evidence is not weak |
| `partially_supported` | Claims were kept, but at least one was dropped or the evidence is weak |

With weak evidence the answer starts with a note that the papers searched may not cover the question.

`answered` is deliberately strict. Its definition is still under review in [backlog #115](https://github.com/avsngh-git/RAGpipeline/issues/115).

## Failures

A run that cannot finish fails with one category:

| Category | Typical cause |
| --- | --- |
| `model_unavailable` | Ollama unreachable or killed |
| `invalid_model_output` | Output still invalid after the allowed retries |
| `budget_exhausted` | A run budget ran out before an answer |
| `timeout` | A call or the active-time budget timed out |
| `retrieval_error` | Search failed |
| `resume_exhausted` | The process restarted more than `max_resumes` times during the run |
| `configuration_changed` | The effective configuration differs from the one the run started with |
| `cancelled_by_principal` | The caller cancelled the run |
| `internal` | Anything else |

## Provenance and run records

The run view's `provenance` contains:

- `snapshot_id`, `generation` and `retrieval_profile_id`: which corpus and ranking were used;
- `configuration_id`: the `sha256` hash of the whole effective configuration;
- `code_revision`;
- `model`: name, quantization and runtime;
- `thinking`, `decoding` and `prompt_versions` with `prompt_fingerprints`;
- `tool_schema_digest`;
- `budgets`;
- `trace_id`;
- `reranker_runtime`: the device and precision the reranker actually used.

PostgreSQL also stores, per run: every tool call with validated arguments and returned IDs; every model call with its kind, options, token counts and duration (and its text, subject to retention); every drafted claim with its verdict; and a synthesis summary recording which handles the model judged relevant, which were packed or omitted, and whether it declared the evidence insufficient. These run records are what `research-runs explain` reads ([ADR-0026](../adr/0026-phase4-observability-and-run-records.md)).

## Uningested candidates

A run also lists `uningested_candidates`: relevant papers known only from metadata. They come from a similarity diagnostic with an uncalibrated threshold (0.5), so treat them as hints, not as evidence.

Next: [Evaluation](11-evaluation.md).
