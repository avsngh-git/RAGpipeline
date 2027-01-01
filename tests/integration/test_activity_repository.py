"""PostgreSQL adds up runs exactly as the in-memory store does."""

from __future__ import annotations

import asyncio
import os
from datetime import UTC, datetime, timedelta
from urllib.parse import urlparse
from uuid import UUID

import asyncpg
import pytest

from research_platform.llm.types import CallKind
from research_platform.persistence.migrations import apply_migrations
from research_platform.runs.activity import StepTotals
from research_platform.runs.contracts import ResearchMode, ResearchRequest
from research_platform.runs.llm_records import LLMCallRecord
from research_platform.runs.memory import InMemoryRunStore
from research_platform.runs.repository import RunRepository, ToolCallRecord
from research_platform.runs.store import RunStore
from research_platform.worker.queue import IngestionQueue

TEST_DATABASE_URL = os.environ.get("RESEARCH_PLATFORM_TEST_DATABASE_URL")

pytestmark = [
    pytest.mark.integration,
    pytest.mark.skipif(
        not TEST_DATABASE_URL,
        reason="requires the dedicated disposable PostgreSQL service",
    ),
]
_OWNER = "activity-test-alice"


async def _seed(store: RunStore, principal: str) -> UUID:
    run_id = await store.create_run(
        ResearchRequest(question="Synthetic question", mode=ResearchMode.QUICK),
        principal=principal,
    )
    for ordinal, (status, duration) in enumerate(
        (("succeeded", 100.0), ("rejected", 0.0), ("succeeded", 500.0)), start=1
    ):
        await store.append_tool_call(
            run_id,
            ToolCallRecord(
                ordinal=ordinal,
                tool_name="search_papers",
                arguments={},
                status=status,  # type: ignore[arg-type]
                result_summary={},
                duration_ms=duration,
            ),
        )
    for duration in (1000.0, 2000.0, 4000.0, 5000.0):
        await store.append_llm_call(
            run_id,
            LLMCallRecord(
                kind=CallKind.SELECT,
                status="succeeded",
                model_name="synthetic",
                think=False,
                attempts=1,
                duration_ms=duration,
            ),
        )
    return run_id


def _ordered(steps: tuple[StepTotals, ...]) -> list[StepTotals]:
    return sorted(steps, key=lambda step: (step.source, step.name))


def test_postgres_and_memory_add_up_the_same() -> None:
    assert TEST_DATABASE_URL is not None
    assert urlparse(TEST_DATABASE_URL).path.removeprefix("/") == "research_test", (
        "integration tests require the isolated research_test database"
    )

    async def exercise() -> None:
        await apply_migrations(TEST_DATABASE_URL)
        pool = await asyncpg.create_pool(TEST_DATABASE_URL, min_size=1, max_size=2)
        repository = RunRepository(pool)
        memory = InMemoryRunStore()
        since = datetime.now(UTC) - timedelta(hours=1)
        run_ids: list[UUID] = []
        try:
            for principal in (_OWNER, _OWNER, "activity-test-bob"):
                run_ids.append(await _seed(repository, principal))
                await _seed(memory, principal)

            steps = _ordered(await repository.step_totals(_OWNER, since))
            assert steps == _ordered(await memory.step_totals(_OWNER, since))
            assert [(step.name, step.calls, step.failed) for step in steps] == [
                ("select", 8, 0),
                ("search_papers", 6, 2),
            ]
            assert steps[0].median_seconds == 3.0

            runs = await repository.list_runs_since(_OWNER, since)
            assert [run.run_id for run in runs] == [run_ids[1], run_ids[0]]
            later = datetime.now(UTC) + timedelta(hours=1)
            assert await repository.list_runs_since(_OWNER, later) == ()
            assert await repository.step_totals(_OWNER, later) == ()

            queue = IngestionQueue(pool)
            assert sum(await queue.backlog()) == await queue.pending_count()
        finally:
            async with pool.acquire() as connection:
                await connection.execute(
                    "DELETE FROM research_runs WHERE id = ANY($1::uuid[])", run_ids
                )
            await pool.close()

    asyncio.run(exercise())
