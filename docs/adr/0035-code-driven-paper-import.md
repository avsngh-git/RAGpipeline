---
status: proposed
date: 2026-12-24
---

# Code finds, judges and imports papers in deep research

Amends [ADR-0024](0024-phase35-online-discovery-and-ingestion.md) decisions 2 and 3, and the first
plan in [owner decision 9](../reference/phase-4-owner-decisions.md). Quick mode is unchanged.

## Context

- The owner's purpose for the modes: deep research finds more papers online and imports the relevant
  ones; quick mode uses only the papers already in the library.
- The model never chose `request_ingestion` in 10 live runs, and 11 of 11 forced imports were refused
  because a table was flagged for manual review
  ([evaluation report](../reference/phase-3.5-evaluation-report.md)). The flagging rule would also
  flag 40 of the 100 papers in the accepted library.
- After an import, a new search ran only if the model asked for one, and its passages came after the
  earlier evidence, where a full prompt cuts them off.

## Decision

1. **Discovery** in the first plan returns up to 10 papers (was 5).
2. **Judging.** After a successful `discover_papers` call, the model judges the abstract of each paper
   that is not in the library, one small call per paper, best match first. A paper is judged once per
   run. Judging stops at the import limit. The judgments are recorded as `judge_abstracts`.
3. **Import.** Code sends the relevant papers to `request_ingestion`. The membership policy, budgets
   and one-import-per-run rule still apply. An abstract can influence only whether its own paper is
   judged relevant. The model may still propose an import itself.
4. **Search again.** When the run moves to the new generation, code searches the imported papers with
   the question. These passages (up to 10) go before the earlier evidence and do not count against
   `max_evidence_passages`.
5. **Tables.** Online ingestion leaves out a table flagged for manual review and imports the rest of
   the paper. The extraction configuration records `flagged_tables: omitted`. The reviewed manifest
   route still keeps flagged tables and requires their review.
6. **OpenAlex under load.** OpenAlex can refuse semantic searches while it is busy and say how long to
   wait. Discovery has 180 seconds instead of 30, enough for two retries that wait up to 60 seconds
   each. If every discovery call of a run fails, the run page says that only the library was used
   (finding `online_search_failed`).

The plan policy is `import-relevant-papers-v6`.

## Consequences

- A run that finds relevant papers takes longer: one short model call per abstract, then the import.
- An imported paper can lack a table that holds the answer.
- Acceptance needs a live test with papers that are known to answer a question and are hidden from
  the library. Until then this ADR stays proposed.
