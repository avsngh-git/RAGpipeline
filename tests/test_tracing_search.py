"""Search and citation tracing contract tests."""

from __future__ import annotations

import asyncio
from dataclasses import replace
from uuid import UUID

from research_platform.ingestion.indexing import (
    IndexInput,
    IndexMatch,
)
from research_platform.ingestion.snapshot_selection import SnapshotSelection
from research_platform.observability.content import TraceContent
from research_platform.observability.tracing import (
    ATTR_SEARCH_FALLBACK,
    ATTR_SEARCH_QUERY,
    ATTR_SEARCH_TOP_IDS,
    ATTR_SEARCH_TOP_SCORES,
    SPAN_CITATION_LOOKUP,
    SPAN_SEARCH,
    SPAN_SEARCH_DENSE,
    SPAN_SEARCH_ELIGIBILITY,
    SPAN_SEARCH_FUSION,
    SPAN_SEARCH_HYDRATE,
    SPAN_SEARCH_LEXICAL,
    SPAN_SEARCH_RERANK,
    SPAN_SEARCH_SELECT,
    capture_spans,
)
from research_platform.search.contracts import (
    SearchFilters,
)
from research_platform.search.dense_search import DenseSearchResponse, HydratedDenseHit
from research_platform.search.hybrid_search import HybridEvidenceSearch
from research_platform.search.lexical import (
    LexicalHit,
    LexicalSearchResult,
)
from research_platform.search.lexical_branches import (
    QDRANT_SCIENTIFIC_BM25_IDENTITY,
    LexicalBranchIdentity,
)
from research_platform.search.paper_graph import CitationDirection, CitationGraphReader
from research_platform.search.profiles import (
    CandidateLimits,
    DenseIndexIdentity,
    FusionSettings,
    RetrievalProfile,
)
from tests.search_executor_fakes import build_executor, search_request

SNAPSHOT_ID = UUID("f1336240-dda0-45fb-a5b1-ff399bd93436")
SNAPSHOT_CONFIG_ID = "sha256:" + "a" * 64
CHUNK_SELECTION_ID = "sha256:" + "b" * 64
DENSE_CONFIG_ID = "sha256:" + "c" * 64


def _profile() -> RetrievalProfile:
    return RetrievalProfile(
        snapshot=SnapshotSelection(
            snapshot_id=SNAPSHOT_ID,
            snapshot_configuration_id=SNAPSHOT_CONFIG_ID,
            chunk_selection_id=CHUNK_SELECTION_ID,
        ),
        lexical_index=QDRANT_SCIENTIFIC_BM25_IDENTITY,
        dense_index=DenseIndexIdentity(
            model="test-model",
            revision="revision-a",
            preprocessing_revision="passage-query-v1",
            dimensions=2,
            maximum_input_tokens=64,
            index_configuration_id=DENSE_CONFIG_ID,
        ),
        fusion=FusionSettings(rank_constant=60),
        candidate_limits=CandidateLimits(
            lexical_top_k=2,
            dense_top_k=3,
            fused_top_k=2,
            rerank_top_k=None,
        ),
    )


def _lexical_hit(evidence_id: str, score: float, row: int) -> LexicalHit:
    return LexicalHit(evidence_id, "W123", row, score)


def _dense_hit(evidence_id: str, rank: int, score: float) -> HydratedDenseHit:
    evidence = IndexInput(
        evidence_id=evidence_id,
        text="evidence text",
        payload={
            "paper_id": "W123",
            "document_id": "document",
            "extraction_id": "extraction",
            "snapshot_id": str(SNAPSHOT_ID),
        },
    )
    return HydratedDenseHit(rank=rank, score=score, evidence=evidence)


class _LexicalBranch:
    def __init__(self, profile: RetrievalProfile, result: LexicalSearchResult) -> None:
        self.profile = profile
        self.identity = LexicalBranchIdentity(
            role="evidence",
            profile_id=profile.profile_id,
            snapshot=profile.snapshot,
            candidate_limit=profile.candidate_limits.lexical_top_k,
        )
        self.result = result
        self.error: Exception | None = None
        self.calls: list[tuple[str, int, SearchFilters]] = []

    async def search_with_stats(
        self,
        query: str,
        *,
        limit: int,
        filters: SearchFilters = SearchFilters(),
    ) -> LexicalSearchResult:
        self.calls.append((query, limit, filters))
        if self.error is not None:
            raise self.error
        if filters == SearchFilters():
            return self.result
        return replace(
            self.result,
            hits=(),
            available_count=0,
            eligible_count=0,
            truncated=False,
            applied_filters=filters,
        )


class _DenseBranch:
    def __init__(
        self, hits: tuple[HydratedDenseHit, ...], available_count: int
    ) -> None:
        self.hits = hits
        self.available_count = available_count
        self.error: Exception | None = None
        self.calls: list[tuple[RetrievalProfile, str, int, SearchFilters]] = []

    def _response(
        self,
        profile: RetrievalProfile,
        query: str,
        limit: int,
        filters: SearchFilters,
    ) -> DenseSearchResponse:
        self.calls.append((profile, query, limit, filters))
        if self.error is not None:
            raise self.error
        selected_hits = self.hits if filters == SearchFilters() else ()
        available_count = self.available_count if filters == SearchFilters() else 0
        matches = tuple(
            IndexMatch(hit.evidence.evidence_id, hit.score, {}) for hit in selected_hits
        )
        return DenseSearchResponse(
            snapshot_id=profile.snapshot.snapshot_id,
            profile_id=profile.profile_id,
            index_configuration_id=profile.dense_index.index_configuration_id,
            requested_limit=limit,
            hits=matches,
            hydrated_hits=selected_hits,
            candidate_count=available_count,
            truncated=available_count > limit,
            applied_filters=filters,
        )

    async def search_hybrid_component_query(
        self,
        profile: RetrievalProfile,
        query: str,
        *,
        limit: int,
        filters: SearchFilters = SearchFilters(),
    ) -> DenseSearchResponse:
        return self._response(profile, query, limit, filters)


def _service(
    profile: RetrievalProfile,
) -> tuple[HybridEvidenceSearch, _LexicalBranch, _DenseBranch]:
    lexical_result = LexicalSearchResult(
        hits=(_lexical_hit("a", 9.0, 0), _lexical_hit("b", 8.0, 1)),
        available_count=5,
        eligible_count=5,
        limit=2,
        truncated=True,
    )
    lexical = _LexicalBranch(profile, lexical_result)
    dense = _DenseBranch(
        (_dense_hit("b", 1, 0.9), _dense_hit("c", 2, 0.8), _dense_hit("d", 3, 0.7)),
        available_count=5,
    )
    return HybridEvidenceSearch(lexical, dense), lexical, dense


def test_reranked_search_spans() -> None:
    search_stack = build_executor()
    try:
        with capture_spans() as exporter:
            asyncio.run(
                search_stack.executor.execute(
                    search_request(search_stack.profile),
                    request_id="trace-reranked-search",
                )
            )
    finally:
        search_stack.reranker.close()

    spans = exporter.get_finished_spans()
    search = next(span for span in spans if span.name == SPAN_SEARCH)
    children = {
        span.name
        for span in spans
        if span.parent is not None and span.parent.span_id == search.context.span_id
    }
    assert {
        SPAN_SEARCH_ELIGIBILITY,
        SPAN_SEARCH_RERANK,
        SPAN_SEARCH_HYDRATE,
        SPAN_SEARCH_SELECT,
    } <= children


def test_search_span_top_ids_and_scores() -> None:
    search_stack = build_executor()
    try:
        with capture_spans() as exporter:
            response = asyncio.run(
                search_stack.executor.execute(
                    search_request(search_stack.profile),
                    request_id="trace-top-hits",
                )
            )
    finally:
        search_stack.reranker.close()

    search = next(
        span for span in exporter.get_finished_spans() if span.name == SPAN_SEARCH
    )
    attributes = search.attributes or {}
    assert attributes[ATTR_SEARCH_TOP_IDS] == tuple(
        hit.chunk_id for hit in response.hits
    )
    assert len(attributes[ATTR_SEARCH_TOP_SCORES]) == len(
        attributes[ATTR_SEARCH_TOP_IDS]
    )


def test_query_text_only_at_full() -> None:
    search_stack = build_executor()
    try:
        with capture_spans(TraceContent.IDS) as ids_exporter:
            asyncio.run(
                search_stack.executor.execute(
                    search_request(search_stack.profile),
                    request_id="trace-query-ids",
                )
            )
        with capture_spans(TraceContent.FULL) as full_exporter:
            asyncio.run(
                search_stack.executor.execute(
                    search_request(search_stack.profile),
                    request_id="trace-query-full",
                )
            )
    finally:
        search_stack.reranker.close()

    ids_search = next(
        span for span in ids_exporter.get_finished_spans() if span.name == SPAN_SEARCH
    )
    full_search = next(
        span for span in full_exporter.get_finished_spans() if span.name == SPAN_SEARCH
    )
    assert ATTR_SEARCH_QUERY not in (ids_search.attributes or {})
    assert (full_search.attributes or {})[
        ATTR_SEARCH_QUERY
    ] == "synthetic table outcomes"


def test_fallback_attribute_on_reranker_failure() -> None:
    search_stack = build_executor()
    try:
        with capture_spans() as exporter:
            asyncio.run(
                search_stack.executor.execute(
                    search_request(search_stack.profile),
                    request_id="trace-reranker-fallback",
                )
            )
    finally:
        search_stack.reranker.close()

    rerank = next(
        span
        for span in exporter.get_finished_spans()
        if span.name == SPAN_SEARCH_RERANK
    )
    assert (rerank.attributes or {})[ATTR_SEARCH_FALLBACK] is True


def test_hybrid_stage_spans() -> None:
    profile = _profile()
    service, _lexical, _dense = _service(profile)

    with capture_spans() as exporter:
        asyncio.run(service.search_query(profile, "synthetic query"))

    names = {span.name for span in exporter.get_finished_spans()}
    assert {SPAN_SEARCH_LEXICAL, SPAN_SEARCH_DENSE, SPAN_SEARCH_FUSION} <= names


class _EmptyGraphConnection:
    class _Transaction:
        async def __aenter__(self) -> None:
            return None

        async def __aexit__(self, *_args: object) -> None:
            return None

    def transaction(self, **_kwargs: object) -> _Transaction:
        return self._Transaction()

    async def fetchrow(self, _query: str, *_arguments: object) -> dict[str, object]:
        return {
            "snapshot_exists": True,
            "resolved_count": 0,
            "local_paper_id": None,
            "snapshot_paper_id": None,
        }


class _GraphAcquire:
    def __init__(self, connection: _EmptyGraphConnection) -> None:
        self.connection = connection

    async def __aenter__(self) -> _EmptyGraphConnection:
        return self.connection

    async def __aexit__(self, *_args: object) -> None:
        return None


class _GraphPool:
    def acquire(self) -> _GraphAcquire:
        return _GraphAcquire(_EmptyGraphConnection())


def test_citation_lookup_span() -> None:
    with capture_spans() as exporter:
        asyncio.run(
            CitationGraphReader(_GraphPool()).read_one_hop(
                UUID("4b11fab3-d4a5-4e7a-a58e-8654accf2c6c"),
                "W123",
                CitationDirection.REFERENCES,
            )
        )

    assert any(
        span.name == SPAN_CITATION_LOOKUP for span in exporter.get_finished_spans()
    )
