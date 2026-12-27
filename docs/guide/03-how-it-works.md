# 3. How it works

This chapter follows the data from a PDF to a checked answer. The [architecture overview](../architecture/overview.md) has the component table and a detailed sequence diagram; this chapter explains the reasoning.

## Components

```mermaid
flowchart TB
    subgraph Interfaces
        UI["Web UI /"]
        HTTP["HTTP API /v1"]
        MCPS["MCP server /mcp"]
    end
    subgraph Application
        CAP["ResearchCapabilities<br/>shared use cases"]
        EXEC["Run executor"]
        AGENT["LangGraph agent<br/>quick / deep_research"]
        TOOLS["ResearchTools<br/>typed, budgeted"]
        SEARCH["Search application<br/>lexical, dense, RRF, rerank"]
        VERIFY["Claim checks"]
    end
    subgraph Stores
        PG[("PostgreSQL<br/>authoritative")]
        QD[("Qdrant<br/>derived index")]
    end
    subgraph Background
        WORKER["research-worker<br/>ingestion queue"]
    end
    LLM["Ollama<br/>Qwen3.5-2B and 4B"]
    OA["OpenAlex"]

    UI --> HTTP
    HTTP --> CAP
    MCPS --> CAP
    CAP --> SEARCH
    CAP --> EXEC
    EXEC --> AGENT
    AGENT --> TOOLS
    TOOLS --> SEARCH
    TOOLS --> OA
    AGENT --> LLM
    AGENT --> VERIFY
    SEARCH --> QD
    SEARCH --> PG
    EXEC --> PG
    TOOLS -->|ingestion request| PG
    PG -->|outbox| WORKER
    WORKER --> OA
    WORKER --> QD
    WORKER --> PG
```

Everything except the worker and Ollama runs in one process: the FastAPI application. The API loads the embedding and reranker models once and shares them between HTTP search, the agent and MCP. On a 4 GB GPU, loading them a second time would not fit; that is why MCP runs inside the API instead of as a separate stdio server. The worker runs each import in a child process, because a process that has used CUDA keeps part of the GPU until it exits, and the 4B model needs that memory next.

The layers follow the [design rules](../design.md#rules). Routes, LangGraph nodes and MCP handlers never contain SQL, Qdrant queries or ranking logic. They call `ResearchCapabilities` (HTTP and MCP) or `ResearchTools` (the agent), which call the search, paper and run services. CI enforces this with an [import-boundary test](../../tests/test_phase5_gate_import_boundary.py).

## Stage 1: building the corpus

The corpus is built once, offline, with the `research-ingest` command. [Corpus and ingestion](08-corpus-and-ingestion.md) has the commands.

```mermaid
flowchart LR
    A["Discover<br/>OpenAlex search"] --> B["Review<br/>shortlist + manifest"]
    B --> C["Acquire<br/>permitted PDFs only"]
    C --> D["Extract<br/>Docling: sections, tables"]
    D --> E["Chunk<br/>section-aware"]
    E --> F["Snapshot<br/>validate + finalize"]
    F --> G["Generation<br/>build, verify, publish to Qdrant"]
```

- **Discovery** queries OpenAlex with versioned configurations and produces an explainable shortlist. A reviewer approves a manifest that records an inclusion or exclusion reason for every candidate.
- **Acquisition** downloads a PDF only from a bounded set of sources (OpenAlex content, Springer Nature, version-pinned arXiv, Glasgow Eprints) and only with recorded permission evidence: license, source URL, checksum and version. Papers without a permitted source stay metadata-only. See [ADR-0007](../adr/0007-bounded-direct-source-pdf-downloads.md).
- **Extraction** uses Docling's standard PDF pipeline. Tables keep headers, values, units, captions and footnotes; large tables are split into row groups that repeat their headers. An equation on its own line is kept with the paragraph before it. Results tables that fail validation are flagged for manual review instead of being silently accepted. See [ADR-0004](../adr/0004-phase1-pdf-extraction.md).
- **Chunking** respects section boundaries for prose and keeps table structure. Each chunk has a stable ID and character offsets into its section.
- **Snapshots** freeze membership, document versions and configuration. Finalizing a snapshot checks its papers, permissions and evidence. The search index is checked later, when a generation is verified. See [ADR-0001](../adr/0001-versioned-corpus-evidence.md) and [ADR-0002](../adr/0002-finalize-validated-snapshots.md).
- **Generations** publish a finalized snapshot into two Qdrant collections: passages and papers. `verify` compares exact evidence IDs, text hashes and payloads with PostgreSQL, and runs self-retrieval probes. A generation with correct counts but wrong IDs is not published. See [ADR-0023](../adr/0023-phase35-index-generations.md).

Every step is idempotent and resumable. Extraction and chunking keep separate checkpoints, a failed paper can be retried from the failed stage, and a crashed job's lease is reclaimed.

## Stage 2: search

The search pipeline has fixed steps:

1. **Validate** the query and filters, and resolve which records are eligible (snapshot membership, year range, paper IDs, evidence kinds, version kinds). Filters are applied before ranking, so they never depend on prompt text.
2. **Lexical retrieval**: BM25 with the `scientific-en-v1` analyzer, executed by Qdrant as sparse vectors with an IDF modifier. Top 50.
3. **Dense retrieval**: `Alibaba-NLP/gte-modernbert-base` embeddings, exact search in Qdrant. Top 50.
4. **Fusion**: Reciprocal Rank Fusion with rank constant 10. Top 50.
5. **Reranking**: the `cross-encoder/ettin-reranker-150m-v1` cross-encoder rescores all 50 fused candidates. If reranking fails, the response says so and returns the fused order. It never fails silently.
6. **Selection**: remove overlapping duplicates, attach up to 5 supporting passages to each paper hit, and keep the result within the evidence budget (8,000 tokens or 24,000 characters).
7. **Return** hits with lexical, dense, fusion and reranker ranks and scores, stable IDs, source spans and page locations.

[Search](09-search.md) covers modes, filters and response semantics.

## Stage 3: a research run

```mermaid
stateDiagram-v2
    [*] --> queued: POST /v1/research
    queued --> running: executor picks it up
    running --> waiting_for_ingestion: deep_research requested papers
    waiting_for_ingestion --> running: worker published next generation, or wait cap
    running --> completed: answer with an outcome
    running --> failed: failure category recorded
    completed --> [*]
    failed --> [*]
```

1. **Admission.** The API validates the request, checks the caller's scope and active-run limit, and writes a `queued` run to PostgreSQL before returning `202`.
2. **Pinning.** The executor pins the run to the currently published snapshot and generation, records the effective configuration and its `sha256` hash, and starts the LangGraph graph with a PostgreSQL checkpointer.
3. **Gathering evidence.**
   - `quick`: search papers (10 hits), take up to five candidates, search evidence within them (30 results), note relevant papers that are not ingested, then answer.
   - `deep_research`: the 2B model **plans** a batch of typed tool calls, and code puts two whole-question searches in front. Code validates and **executes** the batch, deduplicating identical calls. The 4B model then **evaluates** whether the evidence suffices. If it does not, OpenAlex is searched, the 4B chooses relevant papers and code requests the import of at most three. The run waits (at most 900 s, outside its active-time budget) for the worker, switches once to the new generation and searches the imported papers. The loop repeats until the evidence suffices or a budget runs out ([ADR-0035](../adr/0035-code-driven-paper-import.md)).
4. **Synthesis.** The 2B model reads one passage per call and picks up to three lines that answer the question; table rows are lines too. The reranker orders the picked lines, and the 4B model writes one to six claims from the best 24, naming the lines behind each claim.
5. **Verification.** For each claim, code checks that it cites lines that were shown and takes its content words, numbers, method names and scope words such as "both", "all" or "highest" from them. [Research runs](10-research-runs.md#claim-checks) lists the exact checks. Every draft and its verdict is stored, and kept claims keep their lines. A kept claim that no single line mostly covers is marked `partial`.
6. **Outcome.** The run completes as `answered`, `partially_supported` or `insufficient_evidence`, or fails with a category.
7. **Persistence.** The answer, claims with chunk and paper IDs, tool calls, model calls (with token counts and decoding settings), drafts and usage are written to PostgreSQL.

If the API restarts mid-run, the executor resumes the run from its last checkpoint, at most twice. A run whose effective configuration has changed since it started fails with `configuration_changed` rather than mixing configurations.

[Research runs](10-research-runs.md) covers budgets, outcomes and the response shape.

## Stage 4: explaining a run

Given a run ID, `research-runs explain` reads its run records (and optionally its JSONL trace spans) and names the stage where it lost its answer: planning, retrieval, evidence, generation, verification, model, budget, ingestion or infrastructure. See [Evaluation](11-evaluation.md#diagnosing-a-run).

## Why PostgreSQL and Qdrant both hold evidence text

Qdrant point payloads carry a copy of each passage with its `text_sha256`, so search can return evidence without a database round trip per hit. PostgreSQL stays authoritative: it decides membership and permissions, and generation verification checks every Qdrant hash against it. If Qdrant is lost, `research-ingest generations rebuild` replays the published generations from PostgreSQL and the stored artifacts. See [ADR-0022](../adr/0022-phase35-qdrant-search-and-content.md).

Next: [HTTP API](04-http-api.md).
