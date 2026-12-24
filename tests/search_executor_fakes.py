"""Fakes that let tests run the composed search executor without services or models."""

from __future__ import annotations

from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace
from uuid import UUID

from research_platform.ingestion.evidence import ExtractedTable, TableCell
from research_platform.ingestion.indexing import IndexInput, IndexMatch
from research_platform.search.active_profile import resolve_frozen_profile_path
from research_platform.search.application import (
    Phase2SearchExecutor,
    SnapshotEligibility,
)
from research_platform.search.contracts import (
    RetrievalMode,
    SearchFilters,
    SearchOperation,
    SearchRequest,
)
from research_platform.search.dense_search import (
    DenseSearchResponse,
    HydratedDenseHit,
)
from research_platform.search.lexical import LexicalHit, LexicalSearchResult
from research_platform.search.lexical_branches import LexicalBranchIdentity
from research_platform.search.profile_manifest import load_frozen_profile
from research_platform.search.reranker import CrossEncoderReranker

PROFILES = Path(__file__).resolve().parents[1] / "benchmarks/phase2"
SNAPSHOT_ID = UUID("4b11fab3-d4a5-4e7a-a58e-8654accf2c6c")
DOCUMENT_ID = UUID("aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa")
EXTRACTION_ID = UUID("bbbbbbbb-bbbb-4bbb-8bbb-bbbbbbbbbbbb")


class TokenCounter:
    def count_pair(self, query: str, evidence_text: str) -> int:
        return 16


class FailingScorer:
    def score_pairs(self, pairs: tuple[tuple[str, str], ...]) -> list[float]:
        raise RuntimeError("private model failure")


class Eligibility:
    async def read(self, snapshot_id: UUID, *, filters: SearchFilters):
        return SnapshotEligibility(
            paper_metadata={"W123": ("Synthetic paper", 2025)},
            evidence_counts_by_paper={"W123": 3},
        )


class SnapshotRepository:
    """Every snapshot selects the same evidence as the profile's own snapshot."""

    def __init__(self, selection) -> None:
        self._selection = selection

    async def snapshot_selection_for(self, snapshot_id: UUID):
        return replace(self._selection, snapshot_id=snapshot_id)


class Dense:
    """Returns every input in order, and records the profiles and reads it was given."""

    def __init__(
        self, inputs: tuple[IndexInput, ...], published: frozenset[UUID] = frozenset()
    ) -> None:
        self.inputs = {item.evidence_id: item for item in inputs}
        self.published = published
        self.profiles: list = []
        self.reads: list[tuple[UUID, tuple[str, ...]]] = []

    async def is_published(self, snapshot_id: UUID) -> bool:
        return snapshot_id in self.published

    async def read_evidence(self, snapshot_id, evidence_ids):
        self.reads.append((snapshot_id, tuple(evidence_ids)))
        return tuple(self.inputs[evidence_id] for evidence_id in evidence_ids)

    async def search_query(self, profile, query, *, limit, filters=SearchFilters()):
        self.profiles.append(profile)
        items = list(self.inputs.values())[:limit]
        return DenseSearchResponse(
            snapshot_id=profile.snapshot.snapshot_id,
            profile_id=profile.profile_id,
            index_configuration_id=profile.dense_index.index_configuration_id,
            requested_limit=limit,
            hits=tuple(IndexMatch(i.evidence_id, 0.5, i.payload) for i in items),
            candidate_count=len(items),
            truncated=False,
            applied_filters=filters,
            hydrated_hits=tuple(
                HydratedDenseHit(rank=rank, score=0.5, evidence=item)
                for rank, item in enumerate(items, start=1)
            ),
        )

    search_hybrid_component_query = search_query


class _EvidenceBranch:
    def __init__(self, profile, evidence_ids: tuple[str, ...]) -> None:
        self.profile = profile
        self.identity = LexicalBranchIdentity(
            role="evidence",
            profile_id=profile.profile_id,
            snapshot=profile.snapshot,
            candidate_limit=profile.candidate_limits.lexical_top_k,
        )
        self._evidence_ids = evidence_ids

    async def search_with_stats(self, query, *, limit, filters=SearchFilters()):
        return LexicalSearchResult(
            hits=tuple(
                LexicalHit(evidence_id, "W123", row, 1.0 / (row + 1))
                for row, evidence_id in enumerate(self._evidence_ids)
            ),
            available_count=len(self._evidence_ids),
            eligible_count=len(self._evidence_ids),
            limit=limit,
            truncated=False,
            applied_filters=filters,
        )


class _PaperBranch:
    async def search_with_stats(self, query, *, eligible_ids, limit):
        assert eligible_ids == {"W123"}
        return SimpleNamespace(
            hits=(SimpleNamespace(paper_id="W123", score=1.0),), truncated=False
        )


class Lexical:
    def __init__(self, evidence_ids: tuple[str, ...]) -> None:
        self.evidence_ids = evidence_ids
        self.profiles: list = []

    async def evidence(self, profile):
        self.profiles.append(profile)
        return _EvidenceBranch(profile, self.evidence_ids)

    async def paper(self, profile):
        return _PaperBranch()


class EvidenceTables:
    def __init__(self) -> None:
        self.table = ExtractedTable(
            ordinal=0,
            caption="Synthetic outcomes",
            units="count",
            footnotes=(),
            header_rows=1,
            cells=(
                TableCell(0, 0, "Group"),
                TableCell(0, 1, "Outcome"),
                TableCell(1, 0, "Treatment"),
                TableCell(1, 1, "42"),
            ),
        )
        self.requested: list[tuple[tuple[UUID, int], ...]] = []

    async def load_tables_for_search(self, requested_tables):
        self.requested.append(tuple(requested_tables))
        key = (EXTRACTION_ID, self.table.ordinal)
        return {key: self.table} if key in requested_tables else {}


def evidence_input(index: int, *, table: bool = False) -> IndexInput:
    text = "Treatment | 42" if table else f"synthetic evidence {index}"
    table_rows = {
        "table_ordinal": 0,
        "header_rows_repeated": 1,
        "row_start_inclusive": 1,
        "row_end_exclusive": 2,
    }
    return IndexInput(
        evidence_id=f"sha256:{index:064x}",
        text=text,
        payload={
            "paper_id": "W123",
            "document_id": str(DOCUMENT_ID),
            "extraction_id": str(EXTRACTION_ID),
            "snapshot_id": str(SNAPSHOT_ID),
            "source_location": {"page_index_zero_based": 4},
            "source_spans": [],
            "evidence_metadata": table_rows if table else {},
            "evidence_kind": "table_row_group" if table else "text",
            "document_version": "published-2025",
            "document_version_kind": "published",
            "chunking_configuration_id": None,
            "section_ordinal": 0,
            "start_offset": 0,
            "end_offset": len(text),
        },
    )


def build_executor(*, published: frozenset[UUID] = frozenset()) -> SimpleNamespace:
    """The executor over three passages, the first a table row group.

    The reranker's model always fails, so ``reranked`` searches fall back to the
    hybrid order. Close ``reranker`` after use.
    """
    profile = load_frozen_profile(
        resolve_frozen_profile_path(PROFILES / "active-profile.toml")
    )
    hybrid_profile = replace(
        profile,
        reranker=None,
        candidate_limits=replace(profile.candidate_limits, rerank_top_k=None),
    )
    inputs = (evidence_input(1, table=True), evidence_input(2), evidence_input(3))
    dense = Dense(inputs, published)
    lexical = Lexical(tuple(item.evidence_id for item in inputs))
    tables = EvidenceTables()
    reranker = CrossEncoderReranker(
        profile.reranker,
        token_counter=TokenCounter(),
        scorer=FailingScorer(),
        timeout_seconds=1.0,
    )
    executor = Phase2SearchExecutor(
        pool=object(),
        repository=SnapshotRepository(profile.snapshot),
        eligibility_reader=Eligibility(),
        profiles_by_id={profile.profile_id: profile},
        modes_by_profile_id={profile.profile_id: RetrievalMode.RERANKED},
        hybrid_profile=hybrid_profile,
        lexical=lexical,
        dense=dense,
        reranker=reranker,
        evidence_repository=tables,
    )
    return SimpleNamespace(
        executor=executor,
        reranker=reranker,
        profile=profile,
        hybrid_profile=hybrid_profile,
        dense=dense,
        lexical=lexical,
        tables=tables,
    )


def search_request(
    profile,
    operation: SearchOperation = SearchOperation.EVIDENCE_SEARCH,
    *,
    mode: RetrievalMode = RetrievalMode.RERANKED,
    snapshot_id: UUID | None = None,
) -> SearchRequest:
    return SearchRequest(
        query="synthetic table outcomes",
        snapshot_id=snapshot_id or profile.snapshot.snapshot_id,
        retrieval_profile_id=profile.profile_id,
        mode=mode,
        operation=operation,
        filters=SearchFilters(),
        limit=10,
    )
