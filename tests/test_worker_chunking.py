"""Which chunking the worker uses for papers that a run imports."""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator, Mapping, Sequence
from contextlib import asynccontextmanager
from typing import Any, cast
from uuid import UUID

import pytest

from research_platform.ingestion.evidence import ChunkingConfig
from research_platform.worker.handlers import published_chunking_configuration

_CORPUS = ChunkingConfig(480, 64, 6)


class _Connection:
    def __init__(
        self, recorded: Sequence[object], chunk_ids: Sequence[str | None]
    ) -> None:
        self._recorded = recorded
        self._chunk_ids = chunk_ids

    async def fetchval(self, _query: str, *_args: object) -> UUID:
        return UUID(int=1)

    async def fetch(self, query: str, *_args: object) -> list[dict[str, object]]:
        if "ingestion_jobs" in query:
            return [{"chunking": value} for value in self._recorded]
        return [{"id": value} for value in self._chunk_ids]


def _configuration(
    recorded: Sequence[object], chunk_ids: Sequence[str | None]
) -> Mapping[str, object]:
    class _Pool:
        @asynccontextmanager
        async def acquire(self) -> AsyncIterator[_Connection]:
            yield _Connection(recorded, chunk_ids)

    return asyncio.run(
        published_chunking_configuration(cast(Any, _Pool()), UUID(int=2), "sha256:x")
    )


def test_the_recorded_configuration_is_used() -> None:
    recorded = ChunkingConfig(200, 20, 4).to_dict()

    assert _configuration([recorded], [_CORPUS.config_id]) == recorded


def test_a_demo_corpus_without_ingestion_jobs_is_recognised_by_its_chunks() -> None:
    # Table and figure chunks have no ID.
    assert _configuration([], [_CORPUS.config_id, None]) == _CORPUS.to_dict()


@pytest.mark.parametrize("ids", [[], ["sha256:other"], [_CORPUS.config_id, "sha256:b"]])
def test_any_other_corpus_without_a_record_is_refused(ids: list[str]) -> None:
    with pytest.raises(ValueError, match="does not record exactly one"):
        _configuration([], ids)
