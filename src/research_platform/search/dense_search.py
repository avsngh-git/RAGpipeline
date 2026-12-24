"""Shared contracts and checks for the dense search branch."""

from __future__ import annotations

import math
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Protocol, cast
from uuid import UUID

from research_platform.ingestion.evidence import EvidenceKind
from research_platform.ingestion.identity import DocumentVersionKind
from research_platform.ingestion.indexing import (
    DENSE_FILTER_PAYLOAD_REVISION,
    IndexConfiguration,
    IndexInput,
    IndexMatch,
    SnapshotIndexMismatch,
)
from research_platform.search.contracts import (
    DEFAULT_SEARCH_LIMITS,
    SearchFilters,
    SearchOperation,
    SearchResultStatus,
    _search_result_status,
    matches_filters,
)
from research_platform.search.profiles import RetrievalProfile


class DenseQueryEmbedder(Protocol):
    """Pinned-model query adapter used by profile-bound dense search."""

    async def embed_query(
        self, text: str, *, configuration: IndexConfiguration
    ) -> Sequence[float]: ...


@dataclass(frozen=True)
class HydratedDenseHit:
    """A ranked vector match paired with its authoritative selected source row."""

    rank: int
    score: float
    evidence: IndexInput


@dataclass(frozen=True)
class DenseSearchResponse:
    """Dense matches plus the exact count of records eligible under the filters."""

    snapshot_id: UUID
    profile_id: str
    index_configuration_id: str
    requested_limit: int
    hits: tuple[IndexMatch, ...]
    candidate_count: int
    truncated: bool
    applied_filters: SearchFilters
    hydrated_hits: tuple[HydratedDenseHit, ...] = ()

    @property
    def eligible_count(self) -> int:
        """Exact number of snapshot records available to rank before top-k."""
        return self.candidate_count

    @property
    def result_status(self) -> SearchResultStatus:
        """Report empty eligibility separately from an empty returned ranking."""
        return _search_result_status(self.eligible_count, len(self.hits))


class UnsupportedRetrievalProfile(ValueError):
    """The selected profile requires a retrieval stage this service does not own."""


class ProfileDenseIndexMismatch(SnapshotIndexMismatch):
    """Dense model and vector-index fields disagree with the executable adapter."""


def _validate_normalized_query_vector(vector: Sequence[float], dimension: int) -> None:
    if len(vector) != dimension:
        raise ValueError(f"query vector must contain exactly {dimension} values")
    values: list[float] = []
    for value in vector:
        if (
            isinstance(value, bool)
            or not isinstance(value, (int, float))
            or not math.isfinite(value)
        ):
            raise ValueError("query vector values must be finite numbers")
        values.append(float(value))
    norm = math.sqrt(math.fsum(value * value for value in values))
    if not math.isfinite(norm) or abs(norm - 1.0) > 1e-3:
        raise ValueError("query vector must be L2-normalized")


def _validate_search_request(
    profile: RetrievalProfile,
    configuration: IndexConfiguration,
    limit: int,
    *,
    hybrid_component: bool = False,
) -> None:
    if not isinstance(profile, RetrievalProfile):
        raise ValueError("profile must be a RetrievalProfile")
    if profile.reranker is not None:
        raise UnsupportedRetrievalProfile(
            "dense search cannot execute a profile requiring reranking"
        )
    if hybrid_component:
        if profile.lexical_index is None or profile.fusion is None:
            raise UnsupportedRetrievalProfile(
                "hybrid dense component requires lexical and fusion profile stages"
            )
    elif profile.lexical_index is not None or profile.fusion is not None:
        raise UnsupportedRetrievalProfile(
            "dense-only search cannot execute a profile requiring lexical or fusion stages"
        )
    dense_identity = profile.dense_index
    if dense_identity is None:
        raise UnsupportedRetrievalProfile(
            "dense search requires a dense index identity"
        )
    configured_limit = profile.candidate_limits.dense_top_k
    if (
        isinstance(limit, bool)
        or not isinstance(limit, int)
        or limit <= 0
        or limit > DEFAULT_SEARCH_LIMITS.max_candidate_limit
    ):
        raise ValueError("limit is outside the supported candidate bounds")
    if configured_limit is None or limit > configured_limit:
        raise ValueError("limit exceeds the profile's dense candidate limit")
    if (
        dense_identity.model != configuration.embedding_model
        or dense_identity.revision != configuration.embedding_revision
        or dense_identity.preprocessing_revision != configuration.preprocessing_revision
        or dense_identity.dimensions != configuration.vector_size
        or dense_identity.maximum_input_tokens != configuration.maximum_input_tokens
        or dense_identity.index_configuration_id != configuration.configuration_id
    ):
        raise ProfileDenseIndexMismatch(
            "retrieval profile does not match the configured dense index"
        )


def _has_active_filters(filters: SearchFilters) -> bool:
    return any(
        value is not None
        for value in (
            filters.year_from,
            filters.year_to,
            filters.paper_ids,
            filters.evidence_kinds,
            filters.document_version_kinds,
        )
    )


def _qdrant_payload_conditions(
    filters: SearchFilters,
) -> tuple[dict[str, object], ...]:
    if not _has_active_filters(filters):
        return ()
    conditions: list[dict[str, object]] = [
        {
            "key": "filter_payload_revision",
            "match": {"value": DENSE_FILTER_PAYLOAD_REVISION},
        }
    ]
    if filters.year_from is not None or filters.year_to is not None:
        year_range: dict[str, object] = {}
        if filters.year_from is not None:
            year_range["gte"] = filters.year_from
        if filters.year_to is not None:
            year_range["lte"] = filters.year_to
        conditions.append({"key": "publication_year", "range": year_range})
    for key, values in (
        ("paper_id", filters.paper_ids),
        ("evidence_kind", filters.evidence_kinds),
        ("document_version_kind", filters.document_version_kinds),
    ):
        if values is not None:
            conditions.append({"key": key, "match": {"any": list(values)}})
    return tuple(conditions)


def _validate_hydrated_filter_eligibility(
    evidence: Sequence[IndexInput], filters: SearchFilters
) -> None:
    if not _has_active_filters(filters):
        return
    valid_evidence_kinds = {
        "text",
        "table",
        "table_row_group",
        "caption",
        "figure",
        "equation",
    }
    valid_version_kinds = {"published", "preprint", "other", "unknown"}
    for item in evidence:
        payload = item.payload
        year_value = payload.get("publication_year")
        publication_year = (
            year_value
            if isinstance(year_value, int) and not isinstance(year_value, bool)
            else None
        )
        kind_value = payload.get("evidence_kind")
        evidence_kind = cast(
            EvidenceKind | None,
            kind_value if kind_value in valid_evidence_kinds else None,
        )
        version_value = payload.get("document_version_kind")
        version_kind = cast(
            DocumentVersionKind | None,
            version_value if version_value in valid_version_kinds else None,
        )
        paper_id_value = payload.get("paper_id")
        paper_id = paper_id_value if isinstance(paper_id_value, str) else None
        if not matches_filters(
            filters,
            operation=SearchOperation.EVIDENCE_SEARCH,
            paper_id=paper_id,
            publication_year=publication_year,
            evidence_kind=evidence_kind,
            document_version_kind=version_kind,
        ):
            raise SnapshotIndexMismatch(
                "authoritative evidence does not satisfy the requested dense filters"
            )
