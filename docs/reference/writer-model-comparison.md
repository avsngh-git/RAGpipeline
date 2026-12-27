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

## Why it was tested

In the [answer quality baseline](benchmarks.md#answer-quality-baseline), 63 of 120 claims were filler or
weakly supported. A stricter prompt and rules that drop claims had both failed, because they lost too many
useful claims ([ADR-0041](../adr/0041-fold-and-mark-claims.md)). That left the writing model itself: with
the same evidence, does a stronger model write better claims?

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

The labels mean:

| Label | Meaning |
| --- | --- |
| Useful | Fully supported by its lines, answers the question and adds a new point |
| Filler | Fully supported, but repeats an earlier claim or does not help to answer the question |
| Weak | Its lines support only a part of it, or none of it |

### The rule, written before any new answer

A model is better than the 4B only if all four hold:

1. On covered questions, at least as many useful claims.
2. Filler and weak claims together at most 75% of the 4B's.
3. No more weak claims.
4. On uncovered questions, at most 110% of the 4B's claims, because the right answer there is to decline.

Earlier repeat runs of the 4B alone moved useful claims by 7, filler by 4 and weak claims by 10. Smaller
differences are not evidence.

### Models

| Model | Where it ran | Settings |
| --- | --- | --- |
| Qwen3.5 4B, `Q4_K_M` (the app's writer) | Fully on the GPU | Temperature 0.3, thinking off |
| Gemma 4 E4B, QAT `UD-Q4_K_XL`, 4.2 GB | All 43 layers on the GPU | Temperature 0.3, thinking off |
| Qwen3.5 9B, `Q4_K_M`, 5.7 GB | 21 of 33 layers on the GPU, the rest on the CPU | As the 4B |
| Claude Haiku 5.5 and Sonnet 5.6 | Hosted by Anthropic, called through Claude Code | The tool's defaults, with some thinking |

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

Difference to the 4B in total claims, with 95% intervals from a paired bootstrap over the questions:

| | Useful | Filler | Weak |
| --- | ---: | ---: | ---: |
| Haiku 5.5 | +7 (−14 to 28) | −42 (−63 to −22) | −14 (−28 to 0) |
| Sonnet 5.6 | +50 (28 to 72) | −53 (−70 to −36) | −37 (−50 to −24) |
| Gemma 4 E4B | +8 (−11 to 27) | −3 (−22 to 16) | −8 (−24 to 9) |
| Qwen3.5 9B | −4 (−24 to 15) | +8 (−13 to 30) | +34 (16 to 53) |

The intervals show variation between questions only, not between repeat runs or judges.

### The 11 uncovered questions

| | Qwen3.5 4B | Haiku 5.5 | Sonnet 5.6 | Gemma 4 E4B | Qwen3.5 9B |
| --- | ---: | ---: | ---: | ---: | ---: |
| Claims | 29 | 2 | 1 | 39 | 36 |
| Questions declined | 3 | 10 | 10 | 0 | 5 |

### Speed, cost and verdict, on all 59 questions

| | Qwen3.5 4B | Haiku 5.5 | Sonnet 5.6 | Gemma 4 E4B | Qwen3.5 9B |
| --- | ---: | ---: | ---: | ---: | ---: |
| Seconds per answer, median | 21.0 | 7.5 | 4.4 | 16.0 | 45.6 |
| Seconds per answer, maximum | 31.0 | 15.8 | 8.2 | 24.7 | 66.5 |
| Claims dropped by the app's checks | 22 | 47 | 14 | 4 | 13 |
| List price per answer | local | $0.001 | $0.017 | local | local |
| Passes the rule | – | **Yes** | **Yes** | No | No |

Local times include loading the model for every answer, as the app does. The times cover the writing step
only, not a whole research run.

## What it suggests

- **The writer limits the answers here.** From the same source lines, Sonnet wrote more useful claims and
  far fewer weak ones. So the selected lines held more than the 4B got out of them.
- **Declining is part of quality.** The hosted models declined 10 of 11 uncovered questions with the same
  prompt. The local models usually answered from lines that did not fit.
- **A larger local model is not automatically better.** The 9B wrote more claims, and the extra ones were
  mostly weak or filler.
- **It is a trade-off, not only a ranking.** A hosted writer would send each question and its source lines
  to another company, and cost money per answer.

## Limits

- **Sonnet judged its own answers.** The judging was blind, but a judge can still favour its own style. The
  lead is large, but a different judge should confirm it.
- **The judge is a model, not a person.** It gave 246 of the 4B's 265 claims (93%) the same label as in the
  earlier test. In a check of 6 random answers, a second AI reader agreed with it on support for 28 of 34
  claims. In the other 6, the judge was the stricter one.
- **One run per question.** Repeat runs of the new models were not made.
- **The setups differ.** The Claude models did some thinking, and they ran without the app's temperature
  and seed. The local models had thinking off. So the test compares setups, not only models.
- **Known questions.** The questions and the prompt come from the development of the 4B setup. The prompt was
  not tuned for the other models.
- **One model is missing.** Gemma 4 12B was planned, but importing it left too little disk space on the
  laptop. It wrote no answers.

## Model files

| File | Repository and revision | SHA-256 |
| --- | --- | --- |
| `Qwen3.5-9B-Q4_K_M.gguf` | `unsloth/Qwen3.5-9B-GGUF` at `3885219b6810b007914f3a7950a8d1b469d598a5` | `03b74727a860a56338e042c4420bb3f04b2fec5734175f4cb9fa853daf52b7e8` |
| `gemma-4-E4B-it-qat-UD-Q4_K_XL.gguf` | `unsloth/gemma-4-E4B-it-qat-GGUF` at `8c5a9e4fd5482e2be20fe0bf013b4c262a8f4265` | `df0fd4ee07072c607c29a0a1cb4f98918426cca12f45a2776bdd6ee6d09a4de3` |

As with the other [benchmarks](benchmarks.md), the questions, answers and passages are not published.
