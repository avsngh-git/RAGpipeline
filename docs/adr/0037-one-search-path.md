---
status: accepted
date: 2026-12-24
---

# Search has one path: Qdrant

Ends the fallback kept by [ADR-0022](0022-phase35-qdrant-search-and-content.md). The BM25S library of
[ADR-0010](0010-phase2-bm25s-lexical-index.md) is no longer a dependency.

## Context

- Since the Phase 3.5 cutover, Qdrant runs lexical and dense search and serves the evidence text. The
  older parts stayed as options: BM25S index files, evidence text read from PostgreSQL, a dense search
  over per-snapshot collections, and the E5 profiles.
- Two settings chose between them, so startup built one of several combinations and checked that they
  agreed. Every change to search had to work in all of them, but only one was in use.
- The options could not serve a generation with imported papers, which deep research needs.
- The parity test found the same results from both engines, 84 of 84 lexical and 336 of 336
  end-to-end ([report](https://github.com/avsngh-git/RAGpipeline/blob/v1.0.0/docs/reference/phase-3.5-lexical-parity-report.md)).

## Decision

- Remove the BM25S engine, its index files and commands (`index lexical-build`, `index lexical-query`),
  evidence text from PostgreSQL at search time, the per-snapshot dense search with its read leases, and
  serving of the E5 profiles.
- Remove `RESEARCH_PLATFORM_LEXICAL_ENGINE`, `RESEARCH_PLATFORM_CONTENT_SOURCE` and
  `RESEARCH_PLATFORM_LEXICAL_INDEX_ROOT`. They are ignored if still set.
- Keep PostgreSQL as the source of truth. It still checks, for every result, that the snapshot includes
  the passage and that indexing it is permitted.
- Keep the recorded BM25S scores as fixed values in a unit test. The live Qdrant test compares against an
  exact BM25 calculation.
- Keep the frozen profile files and reports as records.

## Consequences

- Ranking, results and the active profile do not change.
- A profile that names the BM25S index is refused at startup. To replay Phase 2 measurements that used
  BM25S or E5, check out a commit from before this change.
- `index rebuild` and its per-snapshot collections stayed at first, because finalizing a snapshot required
  them. Removed on 2026-12-25: finalizing checks evidence and rights only, and `generations verify` checks
  the index before `publish` can serve it. The `snapshot_index_states` table stays, so that older library
  bundles still load.
