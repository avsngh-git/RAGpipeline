---
status: accepted
date: 2026-12-24
---

# Search reranks and returns more

Changes the limits of the profile accepted in [ADR-0017](0017-phase2-accepted-profile-v10.md). The
models, indexes, fusion and snapshot stay the same, so nothing is reindexed.

## Context

- A replay on 17 questions with 57 passages already judged useful showed that 35 to 45 of them reach the
  fused pool of 50, but only 22 to 25 survive the cut to 20 results and the limit of five per paper.
- The answer step ([ADR-0036](0036-answers-from-selected-source-lines.md)) reads one passage per model
  call, so more passages cost time but do not crowd each other out of a prompt.

## Decision

- Serve `frozen-profile-v11-wide.toml`: rerank all 50 fused candidates (was 16), no per-paper limit within
  an evidence page (was 5), and 24,000 characters or 8,000 tokens per result (was 12,000 and 4,000).
- Research runs ask for 30 passages (was 20) and may hold 50 (was 40), so that online abstracts and later
  searches still fit.
- Paper hits keep their limit of five supporting passages.

## Evidence

Both versions ran in the real app on the same library, with pass rules fixed beforehand.

| Measure | Before | Wider |
| --- | --- | --- |
| Known passages found on the quick path (of 57) | 22 | 32 |
| Useful points, 24 covered questions | 57 | 75 |
| Repeated or not useful claims | 55 | 41 |
| Partly supported or unsupported claims | 6 | 7 |
| Median run time | 37 s | 47 s |

The wider search was better on 14 questions, the same on 6 and worse on 4. On 11 questions outside the
library nothing changed: the warning appeared on all of them with both versions.

Deep research is about level. This test already had room for 50 passages:

| Measure, 4 questions outside the library | Before | Wider |
| --- | --- | --- |
| Useful points | 24 | 26 |
| Repeated or not useful claims | 3 | 2 |
| Partly supported or unsupported claims | 0 | 1 |
| Papers imported | 11 | 11 |
| Median active time, without import waiting | 183 s | 197 s |

The wider search was better on 2 questions and worse on 2. All 4 wider runs made useful points from
papers they had just imported.

## Consequences

- Quick runs take about 10 seconds longer.
- The labels come from one AI reviewer and one run per question.
- The Phase 2 held-out acceptance was measured with the old limits. The new profile names that acceptance
  file for its models and indexes, and has no held-out result of its own.
