---
status: accepted
date: 2026-12-26
---

# Remove Langfuse and the reproduce command

Changes [ADR-0026](0026-phase4-observability-and-run-records.md) and
[ADR-0028](0028-phase4-experiment-records-and-gate.md). The owner chose this on 2026-12-26.

## Context

- Langfuse was an optional trace viewer. It needs six containers and about 3 GiB of memory, and WSL now
  has 8 GiB for the whole app.
- `research-runs reproduce` checked that a stored configuration still hashes to the same ID and printed the
  settings to run it again. It matched only with the code of the run's own commit.
- Neither the app nor the evaluation commands use them.

## Decision

- Remove the Langfuse containers, its settings and page link, the OTLP export that only fed it, and its span
  attributes. Prompts and model output in `full` traces are now `research.llm.input` and
  `research.llm.output`.
- Remove `research-runs reproduce`.
- Keep the trace files, the Prometheus metrics, the run records with their stored configuration, and
  `research-runs explain`, which the run page also shows.
- Keep LangGraph's checkpoints. A run continues from them after the app restarts, for example while papers
  import, and a changed configuration is still refused.
- Keep LangGraph in quick mode. The runner treats both modes the same way, so plain Python would add a
  second path for budgets, restarts and failures.

## Consequences

- To repeat an old run, read its configuration and code revision with `research-runs show`.
- Data that Langfuse stored stays in its Docker volumes until someone deletes them.
