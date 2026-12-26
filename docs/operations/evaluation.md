# Evaluation suites and run diagnosis

`research-eval` runs evaluation suites and keeps one experiment record per run
([ADR-0028](../adr/0028-phase4-experiment-records-and-gate.md), migration 025).
`research-runs explain` and `reproduce` diagnose and rebuild single research runs. All
commands read `RESEARCH_PLATFORM_DATABASE_URL`; development runs use
`research_phase1_review`.

The integration tests do not use these databases; they need disposable PostgreSQL and
Qdrant services ([integration test services](../../README.md#integration-test-services)).

## Suites

| Suite | Needs | What it measures |
| --- | --- | --- |
| `scripted-regression` | nothing live | the 33 scripted cases in `benchmarks/phase3/regression-cases-v3.json`; CI runs the same cases |
| `retrieval-dev` | the search services | paper and evidence NDCG@10, MRR@10, judged recall and judgment coverage on development calibration sets |
| `agent-dev` | the running API, worker and model; optionally a judge | a question set in one or both modes: judged claims, outcomes, durations |
| `security-live` | the model, with fake retrieval | the eight live injection and tool-abuse cases |

```bash
research-eval run scripted-regression
research-eval run retrieval-dev \
  --option profile_id=PROFILE_ID \
  --option datasets=CALIBRATION.json:ALIGNMENT.json
research-eval run agent-dev --option api=http://127.0.0.1:8001 --option judge="$JUDGE"
research-eval run security-live
```

Options use `--option KEY=VALUE`; `--notes` adds free text to the record.

- **`retrieval-dev`:** `profile_id` is required. `datasets` takes comma-separated
  `CALIBRATION:ALIGNMENT` path pairs; `mode` (default `reranked`) and `limit` (default 10)
  are optional.
- **`agent-dev`:** `tasks` defaults to `local-reference/phase3-runs/dev-tasks-v1.json`;
  `modes` lists `quick`, `deep_research` or both (the default); `judge` is the command that
  labels the claims (below); `run_timeout_seconds` defaults to 3,600; `resume_items` continues an interrupted sweep from its items file. It sends
  `RESEARCH_PLATFORM_API_KEY` (see [authentication](authentication.md)). A sweep of 42
  runs takes several hours on the RTX 3050.

Per-item results, which may contain question and answer text, are written only to
`local-reference/experiments/<experiment_id>/items.jsonl`. The database record keeps the
dataset, code revision, configuration, component versions, hardware, metrics and failures.

## Checking that answers did not get worse

`agent-dev` can judge the answers and compare them with an earlier experiment
([ADR-0039](../adr/0039-answer-quality-gate.md)). Run the current version once, then the
changed version with `--baseline`:

```bash
JUDGE='claude -p --model sonnet --tools "" --strict-mcp-config --no-session-persistence'
research-eval run agent-dev --option modes=quick --option tasks=QUESTIONS.json \
  --option judge="$JUDGE"
research-eval run agent-dev --option modes=quick --option tasks=QUESTIONS.json \
  --option judge="$JUDGE" --baseline EXPERIMENT_ID
```

The second command prints the rules with both values and exits 1 when one fails.
`research-eval compare BASELINE_ID CANDIDATE_ID --gate` does the same for two finished
experiments.

| Rule, for each mode | Limit |
| --- | --- |
| Finished runs | no fewer |
| Useful points (supported, answer the question, not a repeat) | at least 85% |
| Weak claims (partly supported or unsupported) | at most 6 more |
| Filler (supported, but a repeat or not useful) | at most 120% |
| Claims on questions that the library does not cover | at most 110% |

The limits fit about 24 covered questions; with far fewer, one answer can decide the result.

- **The judge** is any command that reads a prompt on standard input and prints JSON. It
  gets the question, the claims and the lines they cite, and not which version wrote them.
  It runs without a shell in an empty folder. Claims hold text from papers, so give it no
  tools. With a hosted model, that text leaves the laptop.
- **Labels.** Each claim gets a support label (`supported`, `partly`, `unsupported`) and a
  value label (`useful`, `repeat`, `not_useful`). They are saved with the claims in
  `items.jsonl`.
- **Same answer, same labels.** A judge does not label an answer the same way every time,
  so with `--baseline` an answer whose claims and lines did not change keeps its labels.
- **Questions** use the format of `dev-tasks-v1.json`. Set `unsupported` to `true` for a
  question that the library does not cover. Never use a held-out set.
- **A failed judge call** leaves the answer unjudged, and the gate then refuses to compare.
  Run the same command with `--option resume_items=ITEMS_FILE`: finished runs are kept and
  only the missing labels are made.

## Inspecting and comparing

```bash
research-eval list --suite agent-dev --limit 10
research-eval show EXPERIMENT_ID
research-eval compare BASELINE_ID CANDIDATE_ID --with-stages \
  --output local-reference/phase4/compare.md
```

`compare` requires the same suite and dataset. It reports metric deltas with a seeded
paired bootstrap, configuration differences and, with `--with-stages`, diagnosis-stage
counts. Its output path must be under `local-reference/`.

An interrupted sweep keeps the status `running`. Resuming with `resume_items` starts a new
experiment that skips the task and mode pairs already in the items file.

## Diagnosing one run

```bash
research-runs explain RUN_ID --spans local-reference/traces/research-api.jsonl
research-runs explain RUN_ID --json
```

`explain` names the stage where the run lost its answer: `planning`, `retrieval`,
`evidence`, `generation`, `verification`, `model`, `budget`, `ingestion` or
`infrastructure`, or `none` for an answered run and `in_progress` for an unfinished one.
It also lists findings such as `model_declared_insufficient`,
`planner_never_discovered` or `failed_check:numbers_from_source`. `--spans` adds span timings from
the JSONL traces.

## Reproducing one run

```bash
research-runs reproduce RUN_ID
```

`reproduce` recomputes the stored configuration hash, rebuilds the effective
configuration with the current code and prints a recipe: the run's `git_checkout`,
environment, mode, filters and seed. It exits 0 only when the hash and the rebuilt
configuration both match. Settings added after a run (for example
`max_synthesis_attempts` or the sampling values) make the rebuild differ, so check out the
recipe's `git_checkout` and run `reproduce` there.
