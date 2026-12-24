"""Checks that every dense search makes before and after it queries Qdrant."""

from __future__ import annotations

from dataclasses import replace
from pathlib import Path

import pytest

from research_platform.ingestion.indexing import IndexInput, SnapshotIndexMismatch
from research_platform.search.application import _resolve_serving_profiles
from research_platform.search.contracts import SearchFilters
from research_platform.search.dense_search import (
    ProfileDenseIndexMismatch,
    UnsupportedRetrievalProfile,
    _qdrant_payload_conditions,
    _validate_hydrated_filter_eligibility,
    _validate_normalized_query_vector,
    _validate_search_request,
)

SERVING = _resolve_serving_profiles(
    Path(__file__).resolve().parents[1]
    / "benchmarks/phase2/frozen-profile-v10-qdrant.toml"
)
FILTERS = SearchFilters(
    year_from=2020,
    year_to=2024,
    paper_ids=("W1", "W2"),
    evidence_kinds=("table",),
    document_version_kinds=("published",),
)
PAYLOAD: dict[str, object] = {
    "paper_id": "W1",
    "document_id": "document",
    "extraction_id": "extraction",
    "snapshot_id": "snapshot",
    "publication_year": 2022,
    "evidence_kind": "table",
    "document_version_kind": "published",
}


@pytest.mark.parametrize(
    ("vector", "message"),
    [
        ((1.0,), "exactly 2"),
        ((0.0, 0.0), "L2-normalized"),
        ((float("nan"), 0.0), "finite numbers"),
    ],
)
def test_invalid_query_vectors_are_rejected(
    vector: tuple[float, ...], message: str
) -> None:
    with pytest.raises(ValueError, match=message):
        _validate_normalized_query_vector(vector, 2)


def test_profile_stages_must_match_the_kind_of_dense_search() -> None:
    configuration = SERVING.configuration
    _validate_search_request(SERVING.dense, configuration, 50)
    _validate_search_request(SERVING.hybrid, configuration, 50, hybrid_component=True)

    with pytest.raises(UnsupportedRetrievalProfile, match="lexical or fusion"):
        _validate_search_request(SERVING.hybrid, configuration, 50)
    with pytest.raises(UnsupportedRetrievalProfile, match="requires lexical"):
        _validate_search_request(
            SERVING.dense, configuration, 50, hybrid_component=True
        )
    with pytest.raises(UnsupportedRetrievalProfile, match="reranking"):
        _validate_search_request(SERVING.frozen, configuration, 50)
    with pytest.raises(ValueError, match="dense candidate limit"):
        _validate_search_request(SERVING.dense, configuration, 51)


def test_profile_and_index_must_name_the_same_dense_model() -> None:
    other = replace(SERVING.configuration, embedding_revision="other-revision")

    with pytest.raises(ProfileDenseIndexMismatch):
        _validate_search_request(SERVING.dense, other, 50)


def test_every_filter_becomes_a_qdrant_condition() -> None:
    conditions = {item["key"]: item for item in _qdrant_payload_conditions(FILTERS)}

    assert conditions["publication_year"]["range"] == {"gte": 2020, "lte": 2024}
    assert conditions["paper_id"]["match"] == {"any": ["W1", "W2"]}
    assert conditions["evidence_kind"]["match"] == {"any": ["table"]}
    assert conditions["document_version_kind"]["match"] == {"any": ["published"]}
    assert _qdrant_payload_conditions(SearchFilters()) == ()


@pytest.mark.parametrize(
    "change",
    [
        {"paper_id": "W3"},
        {"publication_year": 2019},
        {"publication_year": None},
        {"evidence_kind": "text"},
        {"document_version_kind": None},
    ],
)
def test_returned_evidence_is_checked_against_the_filters(
    change: dict[str, object],
) -> None:
    _validate_hydrated_filter_eligibility([IndexInput("e1", "text", PAYLOAD)], FILTERS)

    with pytest.raises(SnapshotIndexMismatch, match="requested dense filters"):
        _validate_hydrated_filter_eligibility(
            [IndexInput("e1", "text", {**PAYLOAD, **change})], FILTERS
        )
