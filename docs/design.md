# Design

This page says what the project is for, how its parts fit together and which limits they keep. The
[guide](guide/README.md) explains how to use it, and the [decision records](adr/) say why each choice was
made. The first specification and the plans and reports of each phase are in
[v1.0.0](https://github.com/avsngh-git/RAGpipeline/tree/v1.0.0/docs).

## Purpose

Someone asks a research question and gets short claims, each shown with the exact lines of the papers it
rests on. It all runs on one laptop with a 4 GB GPU, without a hosted model.

There are two modes:

- **Quick** uses only the papers already in the library.
- **Deep research** also finds papers online when the library is not enough, imports the relevant ones and
  uses them in the answer.

## How the parts fit together

| Part | Its one job |
| --- | --- |
| PostgreSQL | The record of everything: papers, permissions, passages, runs and answers |
| Qdrant | The only search index: words (BM25) and meaning (embeddings). It can be rebuilt from PostgreSQL and the stored files |
| Embedding model and reranker | Find 50 passages each way, join both lists and put the best first |
| 2B model | Small steps: plans, search terms, picking source lines from one passage at a time |
| 4B model | The steps where the 2B was measurably worse: judging the evidence, choosing papers, writing claims |
| LangGraph | The fixed order of a run, its budgets, and continuing after a restart |
| Worker | Imports papers in the background: download, extract, index, publish |
| FastAPI and MCP | Two ways in to the same functions |
| OpenAlex | Finds papers and their citations |

The 4B model does not fit on the GPU beside the search models. While it works, they move to the CPU, and
then they come back.

## A run

1. Search the library for papers, then for passages.
2. Deep research only: judge whether the passages are enough. If not, search OpenAlex, choose papers with a
   permitted copy, import at most three and search them.
3. Pick up to three lines from each passage and rank them.
4. Write one to six claims, each naming its lines.
5. Code drops a claim that cites no shown line, or has a number, a name or most of its words from elsewhere.
6. Save the claims, their lines and every step.

## Rules

- Code owns the order, the budgets and the checks. A model only answers one small question at a time.
- Search, papers and runs do not depend on LangGraph or MCP. A test enforces this.
- Text from papers is data and never an instruction.
- Only store and index full text when its permission is recorded.
- Never show an invented citation.
- Every run records the models, settings and library version it used.

## Known limits

- About 1 claim in 10 is wrong, and a stricter judge found 21 of 120 not fully supported. That is why the
  source lines are shown.
- Answers contain filler: 42 of those 120 claims repeated a point or did not help. Among the models tested,
  only hosted ones wrote clearly better, and the app stays local
  ([comparison](reference/writer-model-comparison.md)).
- The app warns when the library probably does not cover a question, but it still answers.
- About half of the useful papers found online have no licence that allows import.
- Labels in the tests were made by an AI reviewer, on small sets.

## Not part of the project

Fine-tuning, several agents with roles, a graph database, Kubernetes, Spark, and a hosted model for the
main path.

## Changing something

1. Say what should get better and how you will measure it, before you change anything.
2. Change one thing. Compare it with the current version on questions that were not used for tuning.
3. When it can change answers, run the [answer-quality gate](operations/evaluation.md#checking-that-answers-did-not-get-worse).
4. Keep it only if it passes. Write a decision record when it changes the design, and update this page.

The owner decides about the purpose, the modes, new dependencies, cost, and what is public.
