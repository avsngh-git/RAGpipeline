"""Index identities and the evidence payload shared by index generations and search."""

from __future__ import annotations

import hashlib
import json
import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Literal, Protocol, cast
from uuid import UUID

import asyncpg  # type: ignore[import-untyped]

from research_platform.ingestion.evidence import EvidenceSourceSpan
from research_platform.ingestion.snapshot_selection import (
    SnapshotChunkSelection,
    SnapshotSelection,
)

DENSE_FILTER_PAYLOAD_REVISION = "dense-filter-payload-v1"
IndexDistance = Literal["Cosine", "Dot", "Euclid", "Manhattan"]
_DISTANCE_VALUES = {"Cosine", "Dot", "Euclid", "Manhattan"}
_COLLECTION_NAME = re.compile(r"^[A-Za-z0-9_-]{1,128}$")


@dataclass(frozen=True)
class IndexConfiguration:
    """All choices that change vector meaning, shape, batching or index identity."""

    collection_name: str
    embedding_model: str
    embedding_revision: str
    preprocessing_revision: str
    vector_size: int
    distance: IndexDistance
    batch_size: int
    maximum_input_tokens: int

    def __post_init__(self) -> None:
        for field_name in (
            "collection_name",
            "embedding_model",
            "embedding_revision",
            "preprocessing_revision",
        ):
            value = getattr(self, field_name)
            if not isinstance(value, str) or not value.strip():
                raise ValueError(f"{field_name} must be a non-empty string")
        if not _COLLECTION_NAME.fullmatch(self.collection_name):
            raise ValueError("collection_name contains unsupported characters")
        for field_name in ("vector_size", "batch_size", "maximum_input_tokens"):
            value = getattr(self, field_name)
            if isinstance(value, bool) or not isinstance(value, int) or value <= 0:
                raise ValueError(f"{field_name} must be a positive integer")
        if self.distance not in _DISTANCE_VALUES:
            raise ValueError("unsupported Qdrant distance metric")

    def to_dict(self) -> dict[str, object]:
        return {
            "schema_version": 1,
            "collection_name": self.collection_name,
            "embedding_model": self.embedding_model,
            "embedding_revision": self.embedding_revision,
            "preprocessing_revision": self.preprocessing_revision,
            "vector_size": self.vector_size,
            "distance": self.distance,
            "batch_size": self.batch_size,
            "maximum_input_tokens": self.maximum_input_tokens,
        }

    @classmethod
    def from_dict(cls, data: Mapping[str, object]) -> IndexConfiguration:
        expected = {
            "schema_version",
            "collection_name",
            "embedding_model",
            "embedding_revision",
            "preprocessing_revision",
            "vector_size",
            "distance",
            "batch_size",
            "maximum_input_tokens",
        }
        if set(data) != expected or data.get("schema_version") != 1:
            raise ValueError("unsupported index configuration fields or version")
        if isinstance(data["schema_version"], bool):
            raise ValueError("unsupported index configuration fields or version")
        for name in (
            "collection_name",
            "embedding_model",
            "embedding_revision",
            "preprocessing_revision",
            "distance",
        ):
            if not isinstance(data[name], str):
                raise ValueError(f"{name} must be a string")
        for name in ("vector_size", "batch_size", "maximum_input_tokens"):
            if isinstance(data[name], bool) or not isinstance(data[name], int):
                raise ValueError(f"{name} must be an integer")
        return cls(
            collection_name=cast(str, data["collection_name"]),
            embedding_model=cast(str, data["embedding_model"]),
            embedding_revision=cast(str, data["embedding_revision"]),
            preprocessing_revision=cast(str, data["preprocessing_revision"]),
            vector_size=cast(int, data["vector_size"]),
            distance=cast(IndexDistance, data["distance"]),
            batch_size=cast(int, data["batch_size"]),
            maximum_input_tokens=cast(int, data["maximum_input_tokens"]),
        )

    @property
    def configuration_id(self) -> str:
        canonical = json.dumps(
            self.to_dict(), sort_keys=True, separators=(",", ":"), ensure_ascii=False
        )
        return "sha256:" + hashlib.sha256(canonical.encode("utf-8")).hexdigest()


@dataclass(frozen=True)
class IndexInput:
    evidence_id: str
    text: str
    payload: Mapping[str, object]

    def __post_init__(self) -> None:
        if not isinstance(self.evidence_id, str) or not self.evidence_id.strip():
            raise ValueError("evidence_id must be a non-empty string")
        if not isinstance(self.text, str) or not self.text.strip():
            raise ValueError("index input text must be non-empty")
        for key in ("paper_id", "document_id", "extraction_id", "snapshot_id"):
            if not self.payload.get(key):
                raise ValueError(f"index payload must include {key}")


@dataclass(frozen=True)
class IndexMatch:
    evidence_id: str
    score: float
    payload: Mapping[str, object]


class SnapshotIndexNotReady(RuntimeError):
    """The requested snapshot/configuration pair is not currently searchable."""


class SnapshotIndexMismatch(RuntimeError):
    """The profile, snapshot, or persisted index identity do not agree."""


class SnapshotAccessDenied(PermissionError):
    """A normal serving path attempted to use a draft snapshot."""


class IndexConfigurationMismatch(RuntimeError):
    """A collection already exists with a different vector configuration."""


class IndexReconciliationRequired(RuntimeError):
    """PostgreSQL and Qdrant do not currently agree on snapshot membership."""


class VectorEmbedder(Protocol):
    """Adapter seam for the model selected by the 10-paper comparison."""

    async def embed(
        self,
        texts: Sequence[str],
        *,
        configuration: IndexConfiguration,
    ) -> Sequence[Sequence[float]]: ...


class IndexRepository:
    """Read the exact passages that a snapshot selects."""

    def __init__(self, pool: asyncpg.Pool) -> None:
        self._pool = pool

    async def snapshot_selection_for(self, snapshot_id: UUID) -> SnapshotSelection:
        async with self._pool.acquire() as connection:
            selection, _chunk_ids = await self._snapshot_selection_on_connection(
                connection, snapshot_id
            )
            return selection

    async def _snapshot_selection_on_connection(
        self, connection: asyncpg.Connection, snapshot_id: UUID
    ) -> tuple[SnapshotSelection, tuple[str, ...]]:
        snapshot = await connection.fetchrow(
            "SELECT configuration_id FROM snapshots WHERE id = $1", snapshot_id
        )
        if snapshot is None:
            raise ValueError("snapshot does not exist")
        rows = await connection.fetch(
            """
            SELECT item.paper_id, item.document_id, item.extraction_id,
                   item.chunking_configuration_id, selected.chunk_id
            FROM snapshot_items item
            LEFT JOIN snapshot_item_chunks selected
              ON selected.snapshot_id = item.snapshot_id
             AND selected.paper_id = item.paper_id
            WHERE item.snapshot_id = $1
            ORDER BY item.paper_id, selected.chunk_id
            """,
            snapshot_id,
        )
        members: list[SnapshotChunkSelection] = []
        member_keys: set[tuple[str, UUID, UUID]] = set()
        chunk_ids: list[str] = []
        for row in rows:
            paper_id = row["paper_id"]
            document_id = row["document_id"]
            extraction_id = row["extraction_id"]
            chunk_id = row["chunk_id"]
            if not isinstance(extraction_id, UUID) or not isinstance(chunk_id, str):
                raise SnapshotIndexMismatch(
                    "snapshot does not have a complete exact chunk selection"
                )
            key = (paper_id, document_id, extraction_id)
            if key not in member_keys:
                members.append(
                    SnapshotChunkSelection(
                        paper_id=paper_id,
                        document_id=document_id,
                        extraction_id=extraction_id,
                        chunking_configuration_id=row["chunking_configuration_id"],
                    )
                )
                member_keys.add(key)
            chunk_ids.append(chunk_id)
        selection = SnapshotSelection.from_members(
            snapshot_id=snapshot_id,
            snapshot_configuration_id=snapshot["configuration_id"],
            members=members,
            selected_chunk_ids=chunk_ids,
        )
        return selection, tuple(chunk_ids)


def _jsonb_object(value: object, field_name: str) -> dict[str, object]:
    if isinstance(value, str):
        try:
            value = json.loads(value)
        except json.JSONDecodeError as error:
            raise SnapshotIndexMismatch(
                f"stored {field_name} is invalid JSON"
            ) from error
    if not isinstance(value, Mapping):
        raise SnapshotIndexMismatch(f"stored {field_name} is not a JSON object")
    return dict(value)


def _evidence_locator_payload(row: Mapping[str, object]) -> dict[str, object]:
    text = row["text"]
    if not isinstance(text, str):
        raise SnapshotIndexMismatch("stored evidence text is malformed")
    metadata = _jsonb_object(row["evidence_metadata"], "evidence metadata")
    source_location = _jsonb_object(
        row["evidence_source_location"], "evidence source location"
    )
    raw_spans = metadata.get("source_spans")
    if raw_spans is None:
        section_ordinal = row["section_ordinal"]
        start_offset = row["start_offset"]
        end_offset = row["end_offset"]
        raw_spans = []
        if (
            isinstance(section_ordinal, int)
            and not isinstance(section_ordinal, bool)
            and isinstance(start_offset, int)
            and not isinstance(start_offset, bool)
            and isinstance(end_offset, int)
            and not isinstance(end_offset, bool)
            and end_offset > start_offset
        ):
            heading_path = metadata.get("heading_path", [])
            raw_spans = [
                {
                    "section_ordinal": section_ordinal,
                    "start_offset": start_offset,
                    "end_offset": end_offset,
                    "chunk_start_offset": 0,
                    "chunk_end_offset": len(text),
                    "heading_path": heading_path,
                    "source_location": source_location,
                }
            ]
    if not isinstance(raw_spans, list) or any(
        not isinstance(span, Mapping) for span in raw_spans
    ):
        raise SnapshotIndexMismatch("stored evidence source spans are malformed")
    try:
        spans = tuple(EvidenceSourceSpan.from_dict(span) for span in raw_spans)
    except (TypeError, ValueError) as error:
        raise SnapshotIndexMismatch(
            "stored evidence source spans are invalid"
        ) from error
    previous_chunk_end = 0
    for span in spans:
        if span.chunk_end_offset > len(text):
            raise SnapshotIndexMismatch("stored evidence source span exceeds its text")
        if span.chunk_start_offset < previous_chunk_end:
            raise SnapshotIndexMismatch(
                "stored evidence source spans overlap or change reading order"
            )
        previous_chunk_end = span.chunk_end_offset
    return {
        "source_location": source_location,
        "source_spans": [span.to_dict() for span in spans],
        "evidence_metadata": metadata,
        "section_ordinal": row["section_ordinal"],
        "start_offset": row["start_offset"],
        "end_offset": row["end_offset"],
    }
