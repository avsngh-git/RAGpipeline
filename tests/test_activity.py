"""The activity totals and the live status behind the Activity page."""

from __future__ import annotations

import asyncio
import sys
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from uuid import UUID, uuid4

import httpx
import pytest
from fastapi import FastAPI

from research_platform.api import create_app
from research_platform.api.auth import AuthSettings
from research_platform.auth.keys import InMemoryApiKeyStore, Scope
from research_platform.config import Settings
from research_platform.llm.probe import loaded_ollama_models
from research_platform.observability.machine import (
    LoadedModel,
    MemoryUse,
    app_memory_bytes,
    gpu_memory,
    system_memory,
)
from research_platform.runs.activity import summarize_activity
from research_platform.runs.contracts import (
    AnswerOutcome,
    FailureCategory,
    ResearchMode,
    RunStatus,
    RunSummary,
)
from research_platform.runs.memory import InMemoryRunStore
from research_platform.runs.runner import ServingIdentity
from research_platform.services.capabilities import ResearchAPIServices
from research_platform.services.readiness import ReadinessReport
from tests.browser.scripted_runs import seed_completed_run

_START = datetime(2026, 12, 1, 12, tzinfo=UTC)


def _run(seconds: float = 30, **changes: object) -> RunSummary:
    values: dict[str, object] = {
        "run_id": uuid4(),
        "status": RunStatus.COMPLETED,
        "mode": ResearchMode.QUICK,
        "question": "Synthetic question",
        "answer_outcome": AnswerOutcome.ANSWERED,
        "created_at": _START,
        "completed_at": _START + timedelta(seconds=seconds),
    }
    return RunSummary.model_validate(values | changes)


def _failed(category: FailureCategory) -> RunSummary:
    return _run(status=RunStatus.FAILED, answer_outcome=None, failure_category=category)


def test_totals_separate_failed_cancelled_and_unanswered_runs() -> None:
    failed = _failed(FailureCategory.TIMEOUT)
    slow = _run(400, mode=ResearchMode.DEEP_RESEARCH)
    running = _run(status=RunStatus.RUNNING, answer_outcome=None, completed_at=None)
    view = summarize_activity(
        _START,
        [
            running,
            _run(20),
            _run(40, answer_outcome=AnswerOutcome.INSUFFICIENT_EVIDENCE),
            failed,
            _failed(FailureCategory.CANCELLED_BY_PRINCIPAL),
            slow,
        ],
        [],
    )

    quick, deep = view.modes
    assert (quick.runs, quick.completed, quick.failed) == (5, 2, 1)
    assert (quick.cancelled, quick.without_answer) == (1, 1)
    assert (quick.median_seconds, quick.slowest_seconds) == (30, 40)
    assert deep.mode is ResearchMode.DEEP_RESEARCH and deep.median_seconds == 400
    assert view.failed_runs == (failed,)
    assert view.slowest_runs[0] == slow and len(view.slowest_runs) == 3


def test_memory_is_read_from_proc(tmp_path: Path) -> None:
    meminfo = tmp_path / "meminfo"
    meminfo.write_text(
        "MemTotal: 8000 kB\nMemAvailable:  2000 kB\nHugePages_Total: 0\n"
    )
    status = tmp_path / "status"
    status.write_text("Name:\tpython\nVmRSS:\t  512 kB\n")

    assert system_memory(meminfo) == MemoryUse(
        used_bytes=6000 * 1024, total_bytes=8000 * 1024
    )
    assert app_memory_bytes(status) == 512 * 1024
    assert system_memory(tmp_path / "missing") is None
    assert app_memory_bytes(tmp_path / "missing") is None


@pytest.mark.parametrize("initialized", [True, False])
def test_gpu_memory_never_opens_the_gpu(
    monkeypatch: pytest.MonkeyPatch, initialized: bool
) -> None:
    def mem_get_info() -> tuple[int, int]:
        assert initialized, "this call would take GPU memory"
        return 1000, 4000

    cuda = SimpleNamespace(
        is_initialized=lambda: initialized, mem_get_info=mem_get_info
    )
    monkeypatch.setitem(sys.modules, "torch", SimpleNamespace(cuda=cuda))
    expected = MemoryUse(used_bytes=3000, total_bytes=4000) if initialized else None
    assert gpu_memory() == expected


def test_loaded_models_come_from_ollama_or_are_unknown() -> None:
    async def read(response: httpx.Response) -> tuple[LoadedModel, ...] | None:
        transport = httpx.MockTransport(lambda _request: response)
        async with httpx.AsyncClient(transport=transport, base_url="http://x") as http:
            return await loaded_ollama_models(http)

    model = {"name": "qwen", "size": 30, "size_vram": 20, "digest": "x"}
    assert asyncio.run(read(httpx.Response(200, json={"models": [model]}))) == (
        LoadedModel(name="qwen", total_bytes=30, gpu_bytes=20),
    )
    assert asyncio.run(read(httpx.Response(500))) is None
    assert asyncio.run(read(httpx.Response(200, json=[]))) is None


class _Readiness:
    async def check(self) -> ReadinessReport:
        return ReadinessReport(dependencies={"postgres": True, "qdrant": False})


async def _app(**services: object) -> tuple[FastAPI, InMemoryRunStore, dict[str, str]]:
    store = InMemoryRunStore()
    keys = InMemoryApiKeyStore()
    values = {name: (await keys.create(name, (Scope.READ,)))[1] for name in ("a", "b")}
    app = create_app(
        settings=Settings(
            environment="test",
            database_url="postgresql://test:test@localhost:5432/research_test",
            qdrant_url="http://localhost:26333",
        ),
        dependency_checker=_Readiness(),
        research_services=ResearchAPIServices(
            store=store,
            executor=SimpleNamespace(),  # type: ignore[arg-type]
            serving=ServingIdentity(UUID(int=1), "profile-v1"),
            **services,  # type: ignore[arg-type]
        ),
        auth_settings=AuthSettings(mode="api_key", bind_host="127.0.0.1"),
        api_key_store=keys,
    )
    return app, store, values


async def _get(app: FastAPI, path: str, key: str | None) -> httpx.Response:
    headers = {"Authorization": f"Bearer {key}"} if key else {}
    transport = httpx.ASGITransport(app=app, raise_app_exceptions=False)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        return await client.get(path, headers=headers)


def test_activity_adds_up_only_the_callers_recent_runs() -> None:
    async def exercise() -> None:
        app, store, keys = await _app()
        run_id = await seed_completed_run(store, "a")
        old = await seed_completed_run(store, "a")
        store._runs[old] = replace(
            store._runs[old], created_at=datetime.now(UTC) - timedelta(days=8)
        )

        mine = (await _get(app, "/v1/activity", keys["a"])).json()
        assert [mode["runs"] for mode in mine["modes"]] == [1]
        assert [run["run_id"] for run in mine["slowest_runs"]] == [str(run_id)]
        steps = {(step["source"], step["name"]): step for step in mine["steps"]}
        assert steps["model", "select"]["calls"] == 2
        assert steps["model", "select"]["total_seconds"] == pytest.approx(0.012)
        assert steps["tool", "search_papers"]["median_seconds"] == pytest.approx(0.004)

        month = (await _get(app, "/v1/activity?days=30", keys["a"])).json()
        assert month["modes"][0]["runs"] == 2
        other = (await _get(app, "/v1/activity", keys["b"])).json()
        assert other["modes"] == other["steps"] == other["slowest_runs"] == []

        assert (await _get(app, "/v1/activity?days=91", keys["a"])).status_code == 422
        for path in ("/v1/activity", "/v1/status"):
            assert (await _get(app, path, None)).status_code == 401

    asyncio.run(exercise())


def test_status_keeps_the_other_readings_when_one_fails() -> None:
    async def broken() -> bool:
        raise RuntimeError("private detail")

    async def backlog() -> tuple[int, int]:
        return 2, 0

    async def exercise() -> None:
        app, _, keys = await _app(llm_available=broken, import_backlog=backlog)
        response = await _get(app, "/v1/status", keys["a"])
        assert response.status_code == 200
        assert "private detail" not in response.text
        status = response.json()
        assert (status["database"], status["search_index"]) == (True, False)
        assert status["language_models"] is False
        assert status["loaded_models"] is None
        assert (status["imports_waiting"], status["imports_running"]) == (2, 0)

    asyncio.run(exercise())
