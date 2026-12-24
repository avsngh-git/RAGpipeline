"""CPU-only regressions for the composed Phase 2 search executor."""

from __future__ import annotations

import asyncio
import json
from dataclasses import replace
from pathlib import Path
from uuid import UUID

import pytest

from research_platform.config import Settings
from research_platform.ingestion.embeddings import EmbeddingInferenceBusy
from research_platform.search.application import (
    RetrievalExecutionFailure,
    SearchDependencyUnavailable,
    _load_generation_configuration,
)
from research_platform.search.contracts import RetrievalMode, SearchOperation
from tests.search_executor_fakes import EXTRACTION_ID, build_executor, search_request

ROOT = Path(__file__).resolve().parents[1]
LATER_SNAPSHOT = UUID("99999999-9999-4999-8999-999999999999")
UNPUBLISHED = UUID("88888888-8888-4888-8888-888888888888")


class _ExistingSnapshots:
    def acquire(self):
        class _Connection:
            async def __aenter__(self):
                return self

            async def __aexit__(self, *_exc):
                return None

            async def fetchval(self, _sql, snapshot_id):
                return snapshot_id in {LATER_SNAPSHOT, UNPUBLISHED}

        return _Connection()


@pytest.fixture
def stack():
    built = build_executor(published=frozenset({LATER_SNAPSHOT}))
    built.executor._pool = _ExistingSnapshots()
    yield built
    built.reranker.close()


def _run(stack, request, request_id: str = "synthetic"):
    return asyncio.run(stack.executor.execute(request, request_id=request_id))


def _use_dense_profile(stack):
    """Register a dense-only profile, as the runtime does for ``dense`` mode."""
    profile = replace(
        stack.profile,
        lexical_index=None,
        fusion=None,
        reranker=None,
        candidate_limits=replace(
            stack.profile.candidate_limits,
            lexical_top_k=None,
            fused_top_k=None,
            rerank_top_k=None,
        ),
    )
    stack.executor._profiles[profile.profile_id] = profile
    stack.executor._modes[profile.profile_id] = RetrievalMode.DENSE
    return profile


def test_executor_composes_fallback_table_context_and_paper_fusion(stack) -> None:
    evidence_response = _run(stack, search_request(stack.profile))
    paper_response = _run(
        stack, search_request(stack.profile, SearchOperation.PAPER_SEARCH)
    )

    assert [hit.chunk_id for hit in evidence_response.hits] == [
        f"sha256:{index:064x}" for index in (1, 2)
    ]
    assert evidence_response.requested_mode is RetrievalMode.RERANKED
    assert evidence_response.effective_mode is RetrievalMode.HYBRID
    assert (
        evidence_response.effective_configuration_id == stack.hybrid_profile.profile_id
    )
    table_hit = evidence_response.hits[0]
    assert table_hit.table_context is not None
    assert table_hit.table_context.caption == "Synthetic outcomes"
    assert [hit.paper_id for hit in paper_response.hits] == ["W123"]
    assert paper_response.effective_mode is RetrievalMode.HYBRID
    assert paper_response.hits[0].component_scores.fusion.score == 2 / 11
    assert paper_response.hits[0].supporting_evidence[0].table_context is not None
    assert stack.dense.profiles == [stack.hybrid_profile] * 2
    assert stack.tables.requested == [((EXTRACTION_ID, 0),)] * 2


def test_evidence_text_is_read_from_the_published_generation(stack) -> None:
    _run(stack, search_request(stack.profile))

    assert stack.dense.reads == [
        (stack.profile.snapshot.snapshot_id, tuple(stack.dense.inputs))
    ]


def test_executor_rejects_incompatible_profile_mode_before_search(stack) -> None:
    with pytest.raises(ValueError, match="mode does not match"):
        _run(stack, search_request(stack.profile, mode=RetrievalMode.HYBRID))

    assert stack.dense.profiles == []


def test_dense_embedding_saturation_is_a_safe_retrieval_failure(stack) -> None:
    profile = _use_dense_profile(stack)

    async def busy(*_args, **_kwargs):
        raise EmbeddingInferenceBusy("synthetic occupied worker")

    stack.dense.search_query = busy
    with pytest.raises(
        RetrievalExecutionFailure, match="^the required dense stage failed$"
    ):
        _run(stack, search_request(profile, mode=RetrievalMode.DENSE))


def test_published_generation_snapshot_is_served_in_dense_mode(stack) -> None:
    profile = _use_dense_profile(stack)
    response = _run(
        stack,
        search_request(profile, mode=RetrievalMode.DENSE, snapshot_id=LATER_SNAPSHOT),
    )

    (used,) = stack.dense.profiles
    assert response.snapshot_id == used.snapshot.snapshot_id == LATER_SNAPSHOT
    assert used.settings_id == profile.settings_id
    assert response.hits and response.hits[0].chunk_id in stack.dense.inputs


def test_published_generation_snapshot_is_served_in_reranked_mode(stack) -> None:
    response = _run(stack, search_request(stack.profile, snapshot_id=LATER_SNAPSHOT))

    (used,) = stack.lexical.profiles
    assert used.snapshot.snapshot_id == LATER_SNAPSHOT
    assert used.settings_id == stack.hybrid_profile.settings_id
    assert stack.dense.profiles == [used]
    assert response.snapshot_id == LATER_SNAPSHOT
    assert response.effective_mode is RetrievalMode.HYBRID
    assert response.effective_configuration_id == used.profile_id
    assert response.hits
    assert all(hit.component_scores.lexical is not None for hit in response.hits)


def test_unpublished_snapshot_is_incompatible(stack) -> None:
    with pytest.raises(ValueError, match="different snapshot"):
        _run(stack, search_request(stack.profile, snapshot_id=UNPUBLISHED))


def test_generation_configuration_needs_lexical_settings(tmp_path: Path) -> None:
    configs = ROOT / "configs"
    served = Settings(
        generation_configuration=configs
        / "phase35-generation-index-lexical.example.json"
    )
    assert _load_generation_configuration(served).lexical is not None

    dense_only = Settings(
        generation_configuration=configs / "phase35-generation-index.example.json"
    )
    with pytest.raises(SearchDependencyUnavailable, match="lexical settings"):
        _load_generation_configuration(dense_only)
    invalid = tmp_path / "invalid.json"
    invalid.write_text(json.dumps([]), encoding="utf-8")
    with pytest.raises(SearchDependencyUnavailable, match="invalid"):
        _load_generation_configuration(Settings(generation_configuration=invalid))
