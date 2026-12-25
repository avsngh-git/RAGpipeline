# Phase 2 search contract

Status: P2-02 implementation contract; local private API only. Limits are
provisional defaults for the laptop pilot and may be tuned from measured workload
evidence without changing the retrieval policy. This document specifies schemas
and service boundaries; HTTP routes are delivered later in P2-16.

## Operations

| Operation | Input | Result | Evidence text |
| --- | --- | --- | --- |
| Paper search | Query, finalized snapshot, retrieval profile, mode, filters, result limit | Ranked `PaperHit` values with bounded supporting `EvidenceHit` values | Included only in supporting evidence when source inspection is permitted |
| Evidence search | Same common request fields | Ranked source-linked `EvidenceHit` values | Included only when source inspection is permitted |
| Paper metadata | Metadata query and compatible filters | `PaperMetadataHit` values | Not present in the result schema |

Paper metadata cannot apply an evidence-kind filter. It has a separate result
type with no passage, chunk-summary, or debug-text field, so an adapter cannot
leak retained passages through this operation.

## Request fields

| Field | Type / default | Behavior |
| --- | --- | --- |
| `query` | Nonblank string; at most 2,000 characters | Trim surrounding whitespace; reject empty or oversized values |
| `snapshot_id` | UUID | Required; service resolves this exact snapshot |
| `retrieval_profile_id` | `sha256:` plus 64 lowercase hex characters | Required; service verifies compatibility with the snapshot |
| `mode` | `lexical`, `dense`, `hybrid`, or `reranked` | Required; unknown modes are invalid |
| `filters` | Object; all fields optional | Unknown fields are invalid |
| `limit` | Integer; default 10, range 1–50 | Bounds returned papers/evidence hits |

Provisional work bounds are serialized by `SearchLimits.to_dict()`:

| Limit | Default | Maximum |
| --- | ---: | ---: |
| Query characters | 2,000 | 2,000 |
| Returned results | 10 | 50 |
| Internal candidate pool | 50 | 200 |
| Supporting evidence per paper result | 3 | 5 |
| Evidence search hits per paper | 3 | 5 |
| Evidence context characters per page | 12,000 | 24,000 |
| Evidence context tokens per page | 4,000 | 8,000 |
| Paper IDs in one filter | — | 100 |
| Request timeout | 30 seconds | 30 seconds |

Internal candidate and per-paper limits are server configuration, not client
controls. The two per-paper limits are separately profile-bound: one limits supporting
passages inside a paper result, and the other limits hits returned by evidence
search. Evidence text and structured table context also share page-wide character
and token budgets. Token counting uses the profile's deterministic
`unicode-token-v1` policy. These limits are part of the effective retrieval
configuration identity. The pilot may revise them after measuring retrieval
quality, result diversity, latency and resource use.

## Retrieval profile identity

A profile binds these effective choices into one `sha256:` identity:

| Profile section | Identity inputs |
| --- | --- |
| Snapshot | Snapshot UUID, snapshot configuration ID, and exact chunk-selection ID |
| Chunk selection | Sorted member paper/document/extraction/chunk-configuration identities and sorted selected chunk IDs; no source text |
| Lexical index | Implementation and revision, analyzer and revision, normalization revision, index-format revision |
| Dense index | Embedding model/revision/preprocessing/dimensions/input limit plus the existing vector-index configuration ID |
| Reranker | Optional model, revision, preprocessing revision, and input limit |
| Fusion | Optional RRF method and rank constant |
| Candidate limits | Lexical, dense, fused, and rerank top-k values |
| Selection rules | Strongest-passage paper score and per-paper evidence limits |

The profile is canonical JSON with sorted keys, compact separators, UTF-8 encoding,
and a schema version. Its SHA-256 digest excludes Git revision and worktree state;
those are separate provenance fields. The serialized profile has no secret-bearing
fields. A profile may omit unused index stages; fusion requires both lexical and
dense identities, and each candidate limit must match an available stage. Model and
lexical implementation choices remain open until their approved pilot tasks.

Chunk selection hashes the exact selected chunk IDs together with snapshot membership
and per-member chunk configuration. PostgreSQL persists those IDs, including a
backfilled exact selection for legacy members whose chunk configuration is null.
Experimental variants record their finalized parent and the parent's selection hash,
then can change only their own draft selection. Recompute and verify the profile
identity when building or publishing an index; a search request uses the persisted
selection rather than expanding a nullable configuration to all extraction chunks.
See [ADR-0009](../adr/0009-exact-snapshot-variant-lineage.md).

## Filters

| Field | Values | Semantics |
| --- | --- | --- |
| `year_from`, `year_to` | Nonnegative integers | Inclusive bounds; lower bound cannot exceed upper bound |
| `paper_ids` | 1–100 canonical OpenAlex work IDs (`W` followed by digits) | OR within this list |
| `evidence_kinds` | `text`, `table`, `table_row_group`, `caption`, `figure`, `equation` | OR within list; evidence search only |
| `document_version_kinds` | `published`, `preprint`, `other`, `unknown` | OR within list |

Different filter fields combine with AND. Missing metadata fails any filter that
requires it. Duplicate values and unknown fields are rejected. Filters are applied
consistently before component candidate limits so lexical, dense, fused, and
reranked modes see the same eligible set.

## Result fields and provenance

`PaperHit` contains a canonical paper ID, title/year, rank, component scores, and at
most five supporting evidence hits (three by default). Each `EvidenceHit` retains
the chunk ID, source evidence IDs, paper ID, document ID and version, version kind,
extraction ID, optional chunking configuration ID, evidence kind, source location,
rank, component scores, and text when private inspection is allowed.

A table evidence hit may include structured selected rows or oversized-cell
segments with caption, units, footnotes, header associations and source evidence IDs.
Its `text` field remains the bounded indexed chunk rendering; structured context
does not replace or clip it. Complete units that exceed a page budget are omitted
with source IDs and an explicit reason. See the
[table evidence context policy](https://github.com/avsngh-git/RAGpipeline/blob/v1.0.0/docs/reference/phase-2-table-evidence-context.md).

Each response includes `request_id`, resolved `snapshot_id`, retrieval profile and
effective configuration identities, requested and effective modes, exact
`eligible_count`, `result_status`, `ranking_interpretation`, warnings, `truncated`,
`omitted_count`, and ranked hits. `eligible_count` counts records satisfying the
snapshot and filters before the result limit (papers for paper/metadata search,
evidence records for evidence search). `result_status` is `no_eligible_records` when
that count is zero, `no_candidates_returned` when eligible records exist but no hit
was returned, or `ranked_candidates` when hits are present. Component scores are raw
method scores/ranks, not calibrated probabilities; a missing component is `null`.
Every response has `ranking_interpretation: ranking_only`: retrieval does not assess
answerability or verify claim support. No relevance cutoff is applied. Any future
cutoff must be calibrated and frozen for the exact effective mode and profile. A
fallback must report the effective mode and a warning.

## Access boundary

`RESEARCH_PLATFORM_EVIDENCE_ACCESS_PROFILE` is server-owned and accepts only
`disabled` (the default) or `trusted_private_local`. Neither request fields nor
forwarded headers can select or elevate the profile. Private inspection requires
both the artifact association and its reviewed permission evidence to permit
storage and indexing. Public passage display stays unavailable throughout Phase 2,
even when recorded display flags are true.

The reusable service policy enforces these rights before reading or returning
passage text. Metadata-only result schemas contain no evidence text. Search route
adapters must not add passage content to metadata summaries, diagnostics, or error
responses.

## Error categories

| Category | HTTP mapping when routes are added | Examples |
| --- | ---: | --- |
| `invalid_request` | 400 | Blank/oversized query, malformed ID, unknown field/mode, invalid range, unsupported filter |
| `access_denied` | 403 | Private inspection disabled or source storage/index permission absent |
| `resource_not_found` | 404 | Snapshot or retrieval profile does not exist |
| `incompatible_configuration` | 409 | Profile does not match the requested snapshot/evidence representation |
| `retrieval_unavailable` | 503 | Required index, model, or backing service is unavailable |
| `deadline_exceeded` | 504 | The bounded request timeout expires |

Responses must not expose SQL, local paths, secrets, passage text in metadata-only
operations, or internal exception details. Stable error codes and request IDs are
returned; implementation-specific diagnostics stay in server logs.
