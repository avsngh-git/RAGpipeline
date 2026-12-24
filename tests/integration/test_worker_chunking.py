"""Which chunking the worker uses for papers that a run imports."""

from __future__ import annotations

import asyncio
import json
import os
from typing import Any
from uuid import UUID

import asyncpg  # type: ignore[import-untyped]
import pytest

from research_platform.ingestion.evidence import ChunkingConfig
from research_platform.worker.handlers import published_chunking_configuration

_DATABASE_URL = os.environ.get("RESEARCH_PLATFORM_TEST_DATABASE_URL")
pytestmark = [
    pytest.mark.integration,
    pytest.mark.skipif(
        not _DATABASE_URL,
        reason="requires the dedicated disposable PostgreSQL service",
    ),
]

_CORPUS = ChunkingConfig(480, 64, 6)
_FIRST, _SECOND, _COLLECTION = UUID(int=1), UUID(int=2), UUID(int=3)
# Temporary tables hide the real ones, so no other table needs rows.
_TABLES = """
CREATE TEMP TABLE index_generation_pointers
    (collection_id UUID, configuration_id TEXT, published_generation INT);
CREATE TEMP TABLE index_generations
    (collection_id UUID, configuration_id TEXT, generation INT, snapshot_id UUID);
CREATE TEMP TABLE snapshot_variant_lineage
    (snapshot_id UUID, parent_snapshot_id UUID);
CREATE TEMP TABLE ingestion_jobs (configuration JSONB);
CREATE TEMP TABLE snapshot_item_chunks (snapshot_id UUID, chunk_id TEXT);
CREATE TEMP TABLE chunks (id TEXT, metadata JSONB);
"""


def _configuration(*first_snapshot_ids: str | None, recorded: Any = None) -> object:
    """Read the configuration after one import, whose chunk carries another ID."""

    async def run() -> object:
        async with asyncpg.create_pool(_DATABASE_URL, min_size=1, max_size=1) as pool:
            await pool.execute(_TABLES)
            await pool.execute(
                "INSERT INTO index_generation_pointers VALUES ($1, 'c', 2)", _COLLECTION
            )
            await pool.execute(
                "INSERT INTO index_generations VALUES ($1, 'c', 2, $2)",
                _COLLECTION,
                _SECOND,
            )
            await pool.execute(
                "INSERT INTO snapshot_variant_lineage VALUES ($1, $2)", _SECOND, _FIRST
            )
            if recorded is not None:
                job = {"snapshot_id": str(_FIRST), "chunking_configuration": recorded}
                await pool.execute(
                    "INSERT INTO ingestion_jobs VALUES ($1::jsonb)", json.dumps(job)
                )
            members = [
                *((_FIRST, value) for value in first_snapshot_ids),
                *((_SECOND, value) for value in first_snapshot_ids),
                (_SECOND, "sha256:imported"),
            ]
            for number, (snapshot, value) in enumerate(members):
                metadata = {} if value is None else {"chunking_configuration_id": value}
                await pool.execute(
                    "INSERT INTO snapshot_item_chunks VALUES ($1, $2)",
                    snapshot,
                    str(number),
                )
                await pool.execute(
                    "INSERT INTO chunks VALUES ($1, $2::jsonb)",
                    str(number),
                    json.dumps(metadata),
                )
            return await published_chunking_configuration(pool, _COLLECTION, "c")

    return asyncio.run(run())


def test_the_recorded_configuration_is_used() -> None:
    recorded = ChunkingConfig(200, 20, 4).to_dict()

    assert _configuration(_CORPUS.config_id, recorded=recorded) == recorded


def test_the_demo_corpus_is_recognised_again_after_an_import() -> None:
    # Table and figure chunks have no ID.
    assert _configuration(_CORPUS.config_id, None) == _CORPUS.to_dict()


@pytest.mark.parametrize(
    "ids", [(), (None,), ("sha256:other",), (_CORPUS.config_id, "sha256:other")]
)
def test_any_other_corpus_without_a_record_is_refused(ids: tuple[Any, ...]) -> None:
    with pytest.raises(ValueError, match="does not record exactly one"):
        _configuration(*ids)
