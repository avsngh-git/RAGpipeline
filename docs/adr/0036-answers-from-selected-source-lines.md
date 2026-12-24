---
status: proposed
date: 2026-12-24
---

# Answers are written from selected source lines, which are shown under each claim

Replaces the synthesis and verification decisions of
[ADR-0025](0025-verified-quote-synthesis-with-thinking.md) and
[ADR-0029](0029-claim-scope-words-and-prompt-trials.md), and adds a second model to
[ADR-0021](0021-phase3-qwen35-2b-gpu.md). Both research modes use the new step.

## Context

- One prompt asked the 2B model to choose passages, copy quotes, write claims and judge whether the
  evidence was enough. Each claim could cite one passage, so an answer could not combine papers.
- On the 21 development questions, the stored answers had a useful claim for 7. All 27 of their claims
  were supported.
- Splitting the work and letting a 4B model write gave a useful claim for 17 of 21. But 7 of 86 claims
  (8%) said something their lines do not, and 7 more were irrelevant claims on the two questions that
  the library cannot answer. A second variant gave 16 of 21 and 10%. These are single runs with
  AI-reviewed labels, so small differences mean little.
- No further check separated the wrong claims from the good ones: a 4B judge that caught more of them
  also dropped at least 30% of the good claims. The usual error is a misread table row.
- The owner chose these answers over the stricter old ones, with the source lines shown so that a
  reader can check each claim (2026-12-24).

## Decision

1. **Select.** The 2B model reads one passage per call, at temperature 0, and gives up to three numbers
   of lines that answer the question or a part of it. A line is a sentence, or a table row with values.
2. **Rank.** The reranker scores the selected lines. The best 24 go on, within
   `max_synthesis_tokens`.
3. **Write.** The 4B model (`RESEARCH_PLATFORM_LLM_WRITER_MODEL`) writes one to six claims. Each names
   the lines it rests on, which may come from several papers.
4. **Check.** Code drops a claim that cites no shown line, is not a full statement, or has a number,
   scope word or method name that its lines do not have, or fewer than half of its content words from
   them.
5. **Show.** Every citation stores the exact lines, with a table's caption. The run page prints them
   under the claim and says that the claims can be wrong.
6. **Insufficient evidence** is decided in code: no line was selected, or no claim was kept.
7. **GPU.** The 4B model does not fit beside the search models on a 4 GB GPU. For the writing call the
   embedder and reranker move to the CPU and the 2B unloads. The 4B unloads after its reply, and the
   search models move back. If the GPU stays full, they keep working on the CPU.

## Consequences

- "Supported" on a claim means that it passed the checks in decision 4. About 1 claim in 10 is wrong.
- The commentary, the quote fallback (`kept_as_quote`) and synthesis retries are gone. Older runs still
  load and show their quotes.
- A run makes one short model call per passage and one long one, instead of one to three long ones.
- Searches made while an answer is being written run on the CPU, so they are slower and can time out.
- Migration 030 must be applied, and the 4B model imported into Ollama, before this version runs.
- An answer from weak evidence is marked `partially_supported` and starts with a note that the papers
  may not cover the question (see below).

## Live test on the RTX 3050 (2026-12-24)

The app's answer step ran on the stored evidence of the 21 development questions, one run, with
AI-reviewed labels. Search and deep research were not part of it.

- 17 of 21 questions had a useful claim. 5 of 82 kept claims (6%) were unsupported and 12 partly
  supported.
- The step took 41 seconds at the median and 55 at most, of which 21 were the 4B's writing call.
- The 4B ran fully on the GPU, with a peak of 3,204 of 4,096 MiB in use. The search models were back on
  the GPU after every question, and their scores did not change.

## Questions that the library does not cover

The selection step never says no: it found lines for all 47 questions of a test on 2026-12-24, 23 of
them not covered. The writer then answers from unrelated lines. For example, it reported savings of
"31 million dollars" from an example table. So code looks at the reranker's score of the best selected
line. Labels are AI-reviewed.

| Highest score below which evidence counts as weak | Covered questions flagged | Uncovered questions flagged |
|---|---|---|
| 9.09, set on 31 questions and tested on 16 new ones | 2 of 8 | 8 of 8 |
| 8.5, all 47 questions | 1 of 24 | 22 of 23 |

- The rule set before the test allowed one wrong flag among the 8 covered questions. The check made two,
  so it does not refuse an answer. It adds a warning.
- In the app, the warning appeared on 5 of 7 quick runs on uncovered questions and on none of the deep
  runs that imported papers. One quick run escaped it because an entry in a reference list matched the
  question. Passages from reference lists are now left out of the evidence.
- 8.5 lies in the gap between most uncovered questions (up to 8.17) and the lowest covered one whose paper
  was found (8.82). It was chosen after seeing these scores and has not been tested on new questions.
- Two other versions of the writing prompt were tested in the same rounds, to reduce repeated and
  unhelpful claims. Neither passed the rule set for it, so the prompt is unchanged.
