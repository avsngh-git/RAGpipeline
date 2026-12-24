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
- Not measured yet: the step inside the app, its time per run and the GPU handoff on the RTX 3050.
