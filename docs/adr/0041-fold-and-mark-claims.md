---
status: accepted
date: 2026-12-27
---

# Later claims are folded and doubtful claims are marked, not removed

Adds to [ADR-0036](0036-answers-from-selected-source-lines.md). The writing prompt and the claims stay
the same.

## Context

The first baseline of the [answer-quality gate](0039-answer-quality-gate.md) had 120 claims on 24 covered
questions: 57 useful, 42 filler and 21 weak.

- **Filler is padding.** 16 of the 24 answers had exactly six claims, the maximum. Claims 4 to 6 held 31 of
  the 42 filler claims.
- **Weak claims join lines.** Claims that cite one line were weak in 5 of 66 cases, claims that cite more in
  16 of 54.

Two ways to remove them were tested, each with limits written down first. Both failed.

| Test, on covered questions | Useful | Filler | Weak |
| --- | ---: | ---: | ---: |
| 24 new questions, all claims | 57 | 45 | 27 |
| Without claims from low-ranked lines or that no single line covers | 46 | 34 | 15 |
| 48 questions, today's prompt | 107 | 91 | 38 |
| A prompt that asks for fewer statements and only new points | 83 | 46 | 48 |

## Decision

- The run page shows the first three claims of an answer. The others are one click away. The list of claims
  with their source lines stays complete.
- A kept claim gets the support label `partial` when no single cited line holds about 55% of its content
  words. The run page asks the reader to check its lines.

## Evidence

All three sets were labelled by the judge of ADR-0039. The baseline questions are also in the third set, with
newly written answers.

| Claims | Set | Useful | Filler | Weak |
| --- | --- | ---: | ---: | ---: |
| First three | Baseline | 40 | 11 | 16 |
| | 24 new questions | 39 | 17 | 13 |
| | 48 questions, new answers | 75 | 40 | 25 |
| Fourth and later | Baseline | 17 | 31 | 5 |
| | 24 new questions | 18 | 28 | 14 |
| | 48 questions, new answers | 32 | 51 | 13 |
| Marked `partial` | Baseline | 3 | 3 | 8 |
| | 24 new questions | 5 | 3 | 10 |
| | 48 questions, new answers | 11 | 8 | 13 |

- 56% of the first three claims were useful, and 32% of the later ones.
- 48% of the marked claims were weak, against 18% of all claims. The mark finds 31 of 86 weak claims.

## Consequences

- No claim is lost, so the counts of the answer-quality gate do not change.
- About a third of the useful points are behind the fold, and half of the marks are on claims that are fine.
- The API and MCP still return every claim, now with the label `partial` on marked ones.
- Runs from before this change have no marks. The fold also applies to them when their answer was joined from
  their claims.
