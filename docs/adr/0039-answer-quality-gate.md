---
status: accepted
date: 2026-12-26
---

# A change to the answers is gated on answer quality

Changes [ADR-0028](0028-phase4-experiment-records-and-gate.md), which reported answer quality and never
gated it.

## Context

- `agent-dev` counted outcomes and kept claims. `answered` only means that code dropped no claim, so a
  change could make answers worse without any number showing it.
- During the redesign every change was judged by hand: a blind AI review of each claim, and a rule written
  beforehand. No command in the repository did this.
- The local 4B model rejects nearly every claim when it judges them, so it cannot be the judge.

## Decision

- `agent-dev` takes a `judge` option: any command that reads a prompt and prints JSON. It labels each claim
  for support and for value, from the question, the claims and their cited lines.
- `research-eval run --baseline` and `compare --gate` compare the counts with an earlier experiment on the
  same questions and exit 1 when a [limit](../operations/evaluation.md#checking-that-answers-did-not-get-worse)
  is broken.
- An answer that did not change keeps the labels of the baseline.
- The judge is chosen on the command line and is not a dependency. The app itself still runs without a
  hosted model.

## Evidence

Claude Sonnet judged saved answers to 24 questions that an AI reviewer had already labelled.

| Answers | Claims | Useful points | Weak claims | Filler |
| --- | ---: | ---: | ---: | ---: |
| 2B and 4B models (today's pair) | 117 | 57 | 18 | 42 |
| The same answers, judged again | 117 | 55 | 21 | 41 |
| 2B model alone, known to be worse | 61 | 23 | 22 | 16 |
| Search before ADR-0038, known to be worse | 112 | 43 | 25 | 44 |
| Wider search of ADR-0038 | 117 | 59 | 20 | 38 |

- The gate passes the same answers in both directions, and fails both versions that are known to be worse,
  each time on useful points.
- One of the three conditions set beforehand was missed. The judge should have agreed with the earlier
  labels on weak or not weak for 90% of the claims, and agreed on 104 of 117 (89%). It marked all 5 claims
  that the reviewer called weak, and 13 more. It is stricter, so its counts cannot be compared with the
  earlier rounds, only with its own.
- The limit for weak claims was 3 before this test. The same answers already moved by 3, so it is now 6.
  This was chosen after seeing the result.

## Consequences

- The gate catches clear losses. A loss of less than about 15% of the useful points passes.
- The labels come from a model, and agreement was measured against another model's labels, not a person's.
- With a hosted judge, questions, claims and the cited lines leave the laptop.
- Judging takes about 5 seconds for each answer.
