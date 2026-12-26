---
status: accepted
date: 2026-12-24
---

# Code finds, judges and imports papers in deep research

Amends [ADR-0024](0024-phase35-online-discovery-and-ingestion.md) decisions 2 and 3, and the first
plan in [owner decision 9](https://github.com/avsngh-git/RAGpipeline/blob/v1.0.0/docs/reference/phase-4-owner-decisions.md). Quick mode is unchanged.

## Context

- The owner's purpose for the modes: deep research finds more papers online and imports the relevant
  ones; quick mode uses only the papers already in the library.
- The model never chose `request_ingestion` in 10 live runs, and 11 of 11 forced imports were refused
  because a table was flagged for manual review
  ([evaluation report](https://github.com/avsngh-git/RAGpipeline/blob/v1.0.0/docs/reference/phase-3.5-evaluation-report.md)). The flagging rule would also
  flag 40 of the 100 papers in the accepted library.
- After an import, a new search ran only if the model asked for one, and its passages came after the
  earlier evidence, where a full prompt cuts them off.

## Decision

1. **When to search online.** A run searches the library first. The 4B writer model, without thinking,
   then decides whether the evidence is sufficient. If it is not, the run searches OpenAlex
   (`discover_papers`, up to 10 papers). The model can call this tool itself. If it declares the
   evidence insufficient without calling it, code adds the search, once per run: in two live runs the
   2B model, which judged before, did exactly that, and the run went on to the answer. The owner asked
   for the model to decide (2026-12-24); before, every run searched online.
   Papers from every subject count. Until 2026-12-26 only papers that OpenAlex files under Computer
   Science were kept, which removed all 25 results for a question about text readability. In a replay (one AI review) of
   the papers offered to the model, 8 questions between computing and another subject got 128 fitting
   papers instead of 32, and 15 typical questions 183 instead of 184.
2. **Choosing.** After a successful `discover_papers` call, the 4B writer model sees the 10 most
   similar papers that are not in the library and can be imported (since 2026-12-25), in one list with title and the first 600 characters of
   the abstract. It gives the numbers of up to five whose subject matches the question, or none, and the
   first three are imported. A
   paper is listed once per run. The choice is recorded as `choose_papers`. For this call the search
   models leave the GPU, as they do for writing ([ADR-0036](0036-answers-from-selected-source-lines.md)).
3. **Import.** Code sends the chosen papers to `request_ingestion`. The membership policy, budgets and
   one-import-per-run rule still apply. An abstract can influence which listed papers are chosen, and
   nothing else. The model may still propose an import itself.
4. **Search again.** When the run moves to the new generation, code searches the imported papers with
   the question. These passages (up to 10) go before the earlier evidence and do not count against
   `max_evidence_passages`.
5. **Tables.** Online ingestion leaves out a table flagged for manual review and imports the rest of
   the paper. The extraction configuration records `flagged_tables: omitted`. The reviewed manifest
   route still keeps flagged tables and requires their review.
6. **Keyword fallback.** OpenAlex refuses semantic searches while it is busy, sometimes for hours. The
   run then does not wait. The 2B model writes up to four search terms, and code searches for papers
   that contain all of them (`discover_by_keywords`). While fewer than three papers match, code drops
   the last term and searches again. The model cannot call this tool itself.
7. **Telling the reader.** If every online search of a run fails, the run page says that only the
   library was used (finding `online_search_failed`).

The plan policy is `online-search-when-insufficient-v9`.

## How the choice was tested

Development data, one run, AI-reviewed labels (2026-12-24). "Library" is 17 questions with 22 library
papers known to hold evidence, chosen from the 20 most similar papers. "Online" is 60 papers found for 6
questions, of which 6 were labelled useful, 16 maybe and 38 not.

| Method | Library: known papers found | Library: papers picked | Online: useful / maybe / not picked |
|---|---|---|---|
| One yes-or-no call per abstract, 2B | not run | not run | 0 / 0 / 1 |
| One yes-or-no call per abstract, 4B | not run | not run | 1 / 2 / 2 |
| 5 most similar | 20 | 85 | 5 / 8 / 17 |
| Reranker, top 5 | 20 | 85 | 2 / 10 / 18 |
| Grade per paper, 4B | 17 | 85 | 4 / 8 / 18 |
| List, 2B | 17 | 65 | 4 / 6 / 11 |
| **List, 4B** | **20** | **37** | **5 / 4 / 5** |

The rule was set before the test: find as many known papers as the 5 most similar, with at most half of
the online picks not useful. Only the 4B list passed. For the two questions that the library cannot
answer it picked no papers for one and five for the other.

## Listing only papers that can be imported (2026-12-25)

In saved runs 21 of 51 different chosen papers could not be imported, because no copy may be stored.
The model was not told. Of 207 papers that were found and not chosen, 101 could have been imported.

A replay on 24 questions that the library does not cover compared three lists of up to 10 papers, using
the same searches (AI-reviewed from title and abstract, one run):

| List | Useful papers imported | Not useful papers imported | Questions with a useful import |
|---|---|---|---|
| 10 closest papers (before) | 35 | 7 | 16 |
| 10 closest that can be imported | 55 | 13 | 19 |
| **The same, plus open arXiv copies** | **61** | **12** | **18** |

The rule, set before the test, allowed at most 5 more not useful papers than before. The second list
missed it by one paper and the third met it. One changed label would change either result.

- A copy on arXiv, Springer or the Glasgow repository now counts when that copy itself is CC BY or public
  domain, even if the publisher's copy is not. It is downloaded from that host, because OpenAlex does not
  say which copy its own cache holds. The accepted licences did not change.
- OpenAlex gives arXiv links without a version. Code asks arXiv for the current version and stores that
  exact one ([ADR-0007](0007-bounded-direct-source-pdf-downloads.md)).
- The abstracts of the closest papers stay evidence, also when a paper cannot be imported.
- A paper that OpenAlex holds twice under one title is listed once.
- A copy whose version OpenAlex does not state is not imported.

In the real app, on 8 new questions (one run each, AI-reviewed), up to five papers per run gave 38 imports
instead of 16, but 31 useful points against 30 and a median of 339 seconds against 215. So the model still
picks up to five, and only the first three are imported.

With three, on 8 other questions: 20 imports against 12, 29 useful points against 28, 2 claims not fully
supported against 3, and a median of 280 seconds against 184. That is 52% longer, over the 30% limit set
before the test; every other limit was met. An import takes about a minute, so more papers cost time.

## How the keyword search was tested

Same kind of data and labels (2026-12-24). A question counts when the 4B list picked a useful paper.

| Questions | Semantic search | The question's words, joined with OR | Terms from the 2B |
|---|---|---|---|
| 12 new questions on subjects outside the library | refused | 7 | 10 |
| 6 development questions about details in library papers | 3 | not run | 1 |

The terms were worse than semantic search on the 6 questions, by more than the limit set before the
test, so they are the fallback and not the replacement. That test dropped every term with a digit, which
removed names such as ListT5. The app drops only terms without letters. This change is not tested.

About half of the useful papers had no licence that allows import.

## How the sufficiency verdict was tested

33 sets of evidence, labelled before any model call (2026-12-24, one AI review, one run). The rule was
set before the test: flag at least 80% of the insufficient sets and at most 40% of the sufficient ones.

| Judge | Insufficient sets flagged | Partly sufficient sets flagged | Sufficient sets flagged | Median time |
|---|---|---|---|---|
| 2B with thinking (used before) | 10 of 12 | 6 of 9 | 6 of 12 | 144 s |
| 2B without thinking | 4 of 12 | 1 of 9 | 6 of 12 | 2 s |
| **4B without thinking** | **11 of 12** | **8 of 9** | **7 of 12** | **14 s** |

No judge passed: each flags too many sufficient sets. The 4B replaces the 2B because it judges about as
well in a tenth of the time. Half or more of the runs with sufficient evidence also search OpenAlex,
with either model. The 4B can still choose none of the papers found.

## Consequences

- A run that finds new papers takes longer: one model call to choose, then the import.
- An imported paper can lack a table that holds the answer.

## Live test against quick mode (RTX 3050, 2026-12-24)

Seven questions that the library does not cover, each asked in both modes in the real app, one run each.
The review was by AI. It was meant to be blind, but paper titles often gave the mode away.

| | Quick | Deep research |
|---|---|---|
| Distinct useful, supported points | 4 | 32 |
| Kept claims | 22 | 38 |
| Claims that do not help | 17 | 6 |
| Time per run | 19 to 55 s | 279 to 473 s |

- All 7 deep runs imported papers and cited at least one in a useful claim (the rule asked for 4). Deep had
  more useful points on all 6 questions that counted (the rule asked for 4).
- Of 34 chosen papers 21 were imported. The other 13 had no copy that may be stored.
- 9 of the 28 useful deep claims rest on abstracts only. One claim was unsupported and one partly supported.
- More than half of each run is the import. The seven runs cost $0.22 in OpenAlex requests.
