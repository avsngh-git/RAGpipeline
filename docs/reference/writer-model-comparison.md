# Which model should write the answers?

On 27 December 2026 five models wrote answers from the same questions and the same evidence. Only the
writing model changed.

- **Claude Sonnet 5.6 wrote clearly better claims than the app's 4B model.** 80% of its claims were useful,
  against 45%, and 4 claims were weak, against 41.
- **Claude Haiku 5.5 also passed the rule set beforehand**, with less filler and fewer weak claims. Its small
  lead in useful claims is within the noise.
- **Neither larger local model passed.** Gemma 4 E4B was about level with the 4B, and Qwen3.5 9B was worse
  and twice as slow.

The app still writes with the local 4B. After seeing these results, the owner decided to keep the app fully
local (27 December 2026), so the two Claude models were used only in this test.

![Claims per writing model: useful, filler and weakly supported](images/writer-model-claims.svg)

Contents: [why it was tested](#why-it-was-tested) · [how the app writes an answer](#how-the-app-writes-an-answer)
· [method](#method) · [results](#results) · [model by model](#model-by-model) ·
[what it suggests](#what-it-suggests) · [limits](#limits) · [repeating the test](#repeating-the-test)

## Why it was tested

In the [answer quality baseline](benchmarks.md#answer-quality-baseline), 63 of 120 claims were filler or
weakly supported. A stricter prompt and rules that drop claims had both failed, because they lost too many
useful claims ([ADR-0041](../adr/0041-fold-and-mark-claims.md)). That left the writing model itself: with
the same evidence, does a stronger model write better claims?

The answer also says where to look next. If a much stronger model had done no better, the problem would lie
in the evidence that search finds and the app selects. If it does better, the writing step is losing quality
that the evidence allows.

## How the app writes an answer

The test replaced only step 3.

1. **Search** finds and ranks passages from the library.
2. **Select.** A 2B model picks the lines of each passage that answer the question. A reranker keeps the best
   24 at most.
3. **Write.** The writing model gets the question and these numbered lines. It writes up to six short claims
   and names the lines that each one rests on.
4. **Check.** Code drops a claim that cites no shown line, is not a full statement, shares fewer than half of
   its content words with its lines, or contains a number, method name or scope word that they do not have.
5. **Show.** The kept claims appear with the exact lines they cite.

The checks in step 4 catch clear errors only. A claim can pass them and still be weak or filler, which is why
the kept claims were also judged.

## Method

- **Questions.** 59 saved questions: 48 that the library covers and 11 that it does not.
- **Same input.** Every model got the source lines that the app had already selected, the app's current
  writing prompt and the same output format. Search and line selection were not part of the test.
- **Same checks.** Every draft then went through the app's own claim checks
  ([ADR-0036](../adr/0036-answers-from-selected-source-lines.md)). The counts below are of the claims that
  were kept.
- **One blind judging.** Claude Sonnet judged all 295 answers in one batch, in random order, without being
  told which model wrote them. It is the judge of the
  [answer-quality gate](../adr/0039-answer-quality-gate.md).
- **4B answers.** These were saved from a test earlier the same day and judged again with the others.

### The writing prompt

Every model got the app's current prompt, unchanged. It asks for 1 to 6 short statements and says:

- Start with the statement that answers the question most directly.
- Give the numbers of the facts that each statement rests on, and combine papers when they agree, differ or
  complete each other.
- State only what the facts say, and copy numbers, names and conditions exactly.
- Leave out facts that do not help.
- If the facts do not answer the question at all, return an empty list.
- Call something best only when citing the facts for both sides.

The full text is `write_messages` in
[`prompts.py`](../../src/research_platform/agents/prompts.py). An empty list is what this page calls
declining.

### How the claims were labelled

The judge saw the question, one answer's claims and the lines that each claim cites. It gave every claim two
labels:

- **Support**, from the cited lines alone: *supported* (the lines state all of it), *partly* (they state a part,
  or the claim leaves out a condition that changes its meaning) or *unsupported*.
- **Value**, for the person who asked: *useful* (answers the question or a part of it and adds a new point),
  *repeat* (an earlier claim made the point) or *not useful* (only about the topic, or too vague).

This page counts them in three groups:

| Label | Meaning |
| --- | --- |
| Useful | Fully supported by its lines, answers the question and adds a new point |
| Filler | Fully supported, but repeats an earlier claim or does not help to answer the question |
| Weak | Its lines support only a part of it, or none of it, whatever its value |

An invented example, for a line that says "Method A was faster than method B on dataset X":

| Claim | Label |
| --- | --- |
| "Method A was faster than method B on dataset X." | Useful, if the question asks about speed |
| "On dataset X, method B was slower than method A." | Filler: repeats the claim above |
| "Method A is faster than method B." | Weak: leaves out that this holds for dataset X |

### The rule, written before any new answer

A model is better than the 4B only if all four hold:

1. On covered questions, at least as many useful claims.
2. Filler and weak claims together at most 75% of the 4B's.
3. No more weak claims.
4. On uncovered questions, at most 110% of the 4B's claims, because the right answer there is to decline.

Earlier repeat runs of the 4B alone moved useful claims by 7, filler by 4 and weak claims by 10. Smaller
differences are not evidence.

The third and fourth parts are there because a model could otherwise win by writing more: more claims give more
useful ones, but also more wrong ones and more answers where there should be none.

### Models

| Model | Where it ran | Settings |
| --- | --- | --- |
| Qwen3.5 4B, `Q4_K_M` (the app's writer) | Fully on the GPU | Temperature 0.3, thinking off |
| Gemma 4 E4B, QAT `UD-Q4_K_XL`, 4.2 GB | All 43 layers on the GPU | Temperature 0.3, thinking off |
| Qwen3.5 9B, `Q4_K_M`, 5.7 GB | 21 of 33 layers on the GPU, the rest on the CPU | As the 4B |
| Claude Haiku 5.5 and Sonnet 5.6 | Hosted by Anthropic, called through Claude Code | The tool's defaults, with some thinking |

The candidates were chosen for the laptop. A model that does not fit in 4 GB of GPU memory runs partly on the
CPU, which is slower, so 9B was near the upper limit. E4B uses quantisation-aware training, which makes it
small enough to fit fully. Haiku and Sonnet were added as a reference for what a much stronger model gets out
of the same lines.

The local models ran on Ollama 0.35.0 with an 8,192-token context, on a laptop with a 4 GB RTX 3050.

## Results

### The 48 covered questions

| | Qwen3.5 4B | Haiku 5.5 | Sonnet 5.6 | Gemma 4 E4B | Qwen3.5 9B |
| --- | ---: | ---: | ---: | ---: | ---: |
| Claims | 236 | 187 | 196 | 233 | 274 |
| Useful | 107 (45%) | 114 (61%) | **157 (80%)** | 115 (49%) | 103 (38%) |
| Filler | 88 | 46 | 35 | 85 | 96 |
| Weak | 41 | 27 | **4** | 33 | 75 |
| Filler and weak, against the 4B | – | 57% | 30% | 91% | 133% |
| Questions with a useful claim | 42 | 44 | 46 | 45 | 44 |
| Answers with six claims, the maximum | 24 | 6 | 9 | 9 | 35 |

How this looks per answer:

| Covered answers, of 48 | Qwen3.5 4B | Haiku 5.5 | Sonnet 5.6 | Gemma 4 E4B | Qwen3.5 9B |
| --- | ---: | ---: | ---: | ---: | ---: |
| Useful claims per answer, mean | 2.2 | 2.4 | 3.3 | 2.4 | 2.1 |
| No weak claim | 20 | 27 | 44 | 24 | 8 |
| Two or more weak claims | 12 | 5 | 0 | 5 | 23 |
| Every claim useful | 1 | 5 | 20 | 1 | 0 |
| More useful claims than the 4B | – | 19 | 29 | 20 | 16 |
| Fewer useful claims than the 4B | – | 16 | 8 | 14 | 17 |
| As many | – | 13 | 11 | 14 | 15 |

Haiku's 27 answers without a weak claim include one answer without any claims.

Filler consists of two kinds:

| | Qwen3.5 4B | Haiku 5.5 | Sonnet 5.6 | Gemma 4 E4B | Qwen3.5 9B |
| --- | ---: | ---: | ---: | ---: | ---: |
| Repeats an earlier claim | 28 | 9 | 11 | 21 | 17 |
| Does not help to answer | 60 | 37 | 24 | 64 | 79 |

### How sure the differences are

![Difference to the 4B in useful, filler and weak claims, with 95% intervals](images/writer-model-differences.svg)

Difference to the 4B in total claims, with 95% intervals from a paired bootstrap over the questions:

| | Useful | Filler | Weak |
| --- | ---: | ---: | ---: |
| Haiku 5.5 | +7 (−14 to 28) | −42 (−63 to −22) | −14 (−28 to 0) |
| Sonnet 5.6 | +50 (28 to 72) | −53 (−70 to −36) | −37 (−50 to −24) |
| Gemma 4 E4B | +8 (−11 to 27) | −3 (−22 to 16) | −8 (−24 to 9) |
| Qwen3.5 9B | −4 (−24 to 15) | +8 (−13 to 30) | +34 (16 to 53) |

The bootstrap draws 48 questions at random with replacement, 10,000 times, and adds up the differences each
time. The interval holds the middle 95% of the results. When it includes 0, the difference may come from the
choice of questions. The intervals show variation between questions only, not between repeat runs or judges.

### The 11 uncovered questions

| | Qwen3.5 4B | Haiku 5.5 | Sonnet 5.6 | Gemma 4 E4B | Qwen3.5 9B |
| --- | ---: | ---: | ---: | ---: | ---: |
| Claims | 29 | 2 | 1 | 39 | 36 |
| Questions declined | 3 | 10 | 10 | 0 | 5 |

The right answer to these questions is no claims at all. In the app, answers like these carry a warning that
the papers may not cover the question ([ADR-0036](../adr/0036-answers-from-selected-source-lines.md)).

### The rule, part by part

| Part of the rule | Haiku 5.5 | Sonnet 5.6 | Gemma 4 E4B | Qwen3.5 9B |
| --- | --- | --- | --- | --- |
| 1. At least 107 useful claims | 114, yes | 157, yes | 115, yes | 103, **no** |
| 2. Filler and weak at most 75% | 57%, yes | 30%, yes | 91%, **no** | 133%, **no** |
| 3. At most 41 weak claims | 27, yes | 4, yes | 33, yes | 75, **no** |
| 4. At most 31 claims on uncovered questions | 2, yes | 1, yes | 39, **no** | 36, **no** |
| **Passes** | **Yes** | **Yes** | **No** | **No** |

### Speed, cost and verdict, on all 59 questions

| | Qwen3.5 4B | Haiku 5.5 | Sonnet 5.6 | Gemma 4 E4B | Qwen3.5 9B |
| --- | ---: | ---: | ---: | ---: | ---: |
| Seconds per answer, median | 21.0 | 7.5 | 4.4 | 16.0 | 45.6 |
| Seconds per answer, maximum | 31.0 | 15.8 | 8.2 | 24.7 | 66.5 |
| Claims dropped by the app's checks | 22 | 47 | 14 | 4 | 13 |
| List price per answer | local | $0.001 | $0.017 | local | local |
| Passes the rule | – | **Yes** | **Yes** | No | No |

Local times include loading the model for every answer, as the app does. The times cover the writing step
only, not a whole research run. The hosted times include the network. The price is the list price that Claude Code
reported for these calls, which include some text that the tool adds. It is not a bill.

## Model by model

- **Qwen3.5 4B, the app's writer.** Fast enough and fully on the GPU, but 88 of its 236 claims are filler and
  half of its answers use all six claims. It tends to fill the space it is given.
- **Claude Haiku 5.5.** It writes fewer claims (187) and leaves out much of the filler. Its interval for weak
  claims reaches 0, so only the drop in filler is clear. It lost the most drafts to the app's checks (47).
- **Claude Sonnet 5.6.** The only model with clearly more useful claims. 44 of its 48 answers have no weak claim,
  against 20 for the 4B. It reached this with fewer claims than the 4B, not more.
- **Gemma 4 E4B.** Level with the 4B on covered questions: slightly better on every count, but within the
  noise, and about 5 seconds faster. It never declined an uncovered question. It would be worth another look
  if the app itself decided when the library has no answer. That is not tested.
- **Qwen3.5 9B.** The largest local model that ran, and the weakest result. 35 of its 48 answers have six
  claims, and 23 have at least two weak ones. It declined more uncovered questions than the 4B (5 against 3),
  but wrote more claims on the rest.
- **Gemma 4 12B.** Planned, but not run. See [limits](#limits).

## What it suggests

- **The writer limits the answers here.** From the same source lines, Sonnet wrote more useful claims and
  far fewer weak ones. So the selected lines held more than the 4B got out of them.
- **Declining is part of quality.** The hosted models declined 10 of 11 uncovered questions with the same
  prompt. The local models usually answered from lines that did not fit.
- **A larger local model is not automatically better.** The 9B wrote more claims, and the extra ones were
  mostly weak or filler.
- **It is a trade-off, not only a ranking.** A hosted writer would send each question and its source lines
  to another company, and cost money per answer.

### What was decided

The app stays fully local and keeps the 4B. Running without a hosted model is part of the
[design](../design.md), and the claims are shown with their source lines so that a reader can check them. The
test gives a target for later local models: about 157 useful and 4 weak claims are possible from this evidence.

## Limits

- **Sonnet judged its own answers.** The judging was blind, but a judge can still favour its own style. The
  lead is large, but a different judge should confirm it.
- **The judge is a model, not a person.** It gave 246 of the 4B's 265 claims (93%) the same label as in the
  earlier test. In a check of 6 random answers, a second AI reader agreed with it on support for 28 of 34
  claims. In the other 6, the judge was the stricter one. That reader knew which
  model wrote one of the six answers.
- **One run per question.** Repeat runs of the new models were not made.
- **The setups differ.** The Claude models did some thinking, and they ran without the app's temperature
  and seed. The local models had thinking off. So the test compares setups, not only models.
- **Known questions.** The questions and the prompt come from the development of the 4B setup. The prompt was
  not tuned for the other models.
- **One model is missing.** Gemma 4 12B was planned, but importing it left too little disk space on the
  laptop. It wrote no answers.

## Repeating the test

- **What stays fixed:** the 59 questions, the selected lines, the prompt, the output format, the app's checks,
  the rule and the judge.
- **What to change:** the writing model (`RESEARCH_PLATFORM_LLM_WRITER_MODEL`).
- **Judge everything again together.** Labels from different judging runs should not be mixed. Include saved
  answers of the 4B, so that the judge's own variation shows.
- **Better next time:** repeat runs of each model, a second judge from another company, and a person's labels
  on a sample.
- **A simpler check of the whole app** is the [answer-quality gate](../operations/evaluation.md#checking-that-answers-did-not-get-worse).

The scripts, answers and labels of this test are in the owner's private files.

Settings of the local models: seed 20261002, at most 1,500 output tokens, and up to 2 repairs of malformed
output, of which none was needed. The Qwen models used `top_k` 20, `top_p` 0.8 and presence penalty 1.5. Gemma
used `top_k` 64, `top_p` 0.95 and no presence penalty. The hosted models were called through Claude Code
2.1.354 without tools. Its effort setting was left at the default and not recorded.

### Model files

| File | Repository and revision | SHA-256 |
| --- | --- | --- |
| `Qwen3.5-9B-Q4_K_M.gguf` | `unsloth/Qwen3.5-9B-GGUF` at `3885219b6810b007914f3a7950a8d1b469d598a5` | `03b74727a860a56338e042c4420bb3f04b2fec5734175f4cb9fa853daf52b7e8` |
| `gemma-4-E4B-it-qat-UD-Q4_K_XL.gguf` | `unsloth/gemma-4-E4B-it-qat-GGUF` at `8c5a9e4fd5482e2be20fe0bf013b4c262a8f4265` | `df0fd4ee07072c607c29a0a1cb4f98918426cca12f45a2776bdd6ee6d09a4de3` |

As with the other [benchmarks](benchmarks.md), the questions, answers and passages are not published.
