"""Tests for index identities and the evidence payload."""

from __future__ import annotations

import pytest

from research_platform.ingestion.indexing import (
    IndexConfiguration,
    _evidence_locator_payload,
)


def _configuration(*, collection_name: str = "phase1-test", vector_size: int = 2):
    return IndexConfiguration(
        collection_name=collection_name,
        embedding_model="pilot-selected-model",
        embedding_revision="revision-1",
        preprocessing_revision="text-normalization-1",
        vector_size=vector_size,
        distance="Cosine",
        batch_size=2,
        maximum_input_tokens=512,
    )


def test_index_configuration_round_trips_and_identifies_model_inputs() -> None:
    config = _configuration()
    assert IndexConfiguration.from_dict(config.to_dict()) == config
    assert IndexConfiguration.from_dict(config.to_dict()).configuration_id == (
        config.configuration_id
    )

    changed = IndexConfiguration(
        **{**config.__dict__, "embedding_revision": "revision-2"}
    )
    assert changed.configuration_id != config.configuration_id
    with pytest.raises(ValueError, match="fields or version"):
        IndexConfiguration.from_dict({**config.to_dict(), "unknown": True})


def test_dense_hydration_restores_all_section_source_spans() -> None:
    from research_platform.ingestion.evidence import (
        EvidenceSourceSpan,
        SourceLocation,
    )

    source_location = SourceLocation(page_index_zero_based=3)
    spans = (
        EvidenceSourceSpan(0, 0, 5, 0, 5, ("Methods",), source_location),
        EvidenceSourceSpan(1, 0, 5, 7, 12, ("Results",), SourceLocation()),
    )
    payload = _evidence_locator_payload(
        {
            "text": "alpha\n\ngamma",
            "evidence_metadata": {"source_spans": [span.to_dict() for span in spans]},
            "evidence_source_location": SourceLocation().to_dict(),
            "section_ordinal": None,
            "start_offset": None,
            "end_offset": None,
        }
    )

    assert len(payload["source_spans"]) == 2
    assert payload["source_spans"][0]["source_location"]["page_index_zero_based"] == 3
    assert payload["source_spans"][1]["section_ordinal"] == 1
