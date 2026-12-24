"""API contract tests."""

import asyncio
import json
import logging
import os
import subprocess
import sys

import httpx
import pytest
from fastapi import FastAPI

from research_platform.api import create_app
from research_platform.api.errors import AppError
from research_platform.observability.logging_config import JsonFormatter
from research_platform.observability.request_context import get_request_id
from research_platform.services.readiness import ReadinessReport


class StubReadinessChecker:
    def __init__(self, report: ReadinessReport) -> None:
        self._report = report

    async def check(self) -> ReadinessReport:
        return self._report


async def _request(
    app: FastAPI,
    path: str,
    headers: dict[str, str] | None = None,
) -> httpx.Response:
    transport = httpx.ASGITransport(app=app, raise_app_exceptions=False)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        return await client.get(path, headers=headers)


def test_health_returns_liveness_response() -> None:
    response = asyncio.run(_request(create_app(), "/health"))

    assert response.status_code == 200
    assert response.json() == {"status": "ok"}


def test_health_generates_request_id() -> None:
    response = asyncio.run(_request(create_app(), "/health"))

    assert response.headers["x-request-id"]


def test_request_id_is_preserved_and_available_to_handlers() -> None:
    app = create_app()

    @app.get("/request-id")
    async def request_id() -> dict[str, str | None]:
        return {"request_id": get_request_id()}

    response = asyncio.run(
        _request(app, "/request-id", headers={"X-Request-ID": "request-123"})
    )

    assert response.headers["x-request-id"] == "request-123"
    assert response.json() == {"request_id": "request-123"}


def test_expected_error_has_safe_structured_response() -> None:
    app = create_app()

    @app.get("/expected-error")
    async def expected_error() -> None:
        raise AppError("invalid_request", "The request is invalid.", status_code=422)

    response = asyncio.run(
        _request(app, "/expected-error", headers={"X-Request-ID": "request-456"})
    )

    assert response.status_code == 422
    assert response.json() == {
        "error": {
            "code": "invalid_request",
            "message": "The request is invalid.",
            "request_id": "request-456",
        }
    }


def test_unexpected_error_does_not_leak_internal_details(caplog) -> None:
    caplog.set_level(logging.ERROR)
    app = create_app()
    secret = "synthetic-api-key-should-not-be-logged"

    @app.get("/unexpected-error")
    async def unexpected_error() -> None:
        raise RuntimeError(secret)

    response = asyncio.run(_request(app, "/unexpected-error"))
    request_id = response.headers["x-request-id"]

    assert response.status_code == 500
    assert response.json()["error"]["code"] == "internal_error"
    assert response.json()["error"]["request_id"] == request_id
    assert response.headers["x-request-id"] == request_id
    assert secret not in response.text

    error_records = [
        record
        for record in caplog.records
        if record.name in {"research_platform.errors", "research_platform.http"}
        and record.exc_info is not None
    ]
    assert {record.getMessage() for record in error_records} == {
        "request_failed",
        "unhandled_exception",
    }
    assert all(
        getattr(record, "request_id", None) == request_id for record in error_records
    )

    formatted = [JsonFormatter().format(record) for record in error_records]
    assert all(secret not in line for line in formatted)
    payloads = [json.loads(line) for line in formatted]
    assert all(payload["request_id"] == request_id for payload in payloads)
    diagnostics = [payload["exception"] for payload in payloads]
    assert all(
        item["type"] == "RuntimeError" and item["frames"] for item in diagnostics
    )


def test_ready_returns_ok_when_dependencies_are_available() -> None:
    checker = StubReadinessChecker(
        ReadinessReport(dependencies={"postgres": True, "qdrant": True})
    )

    response = asyncio.run(_request(create_app(dependency_checker=checker), "/ready"))

    assert response.status_code == 200
    assert response.json() == {
        "status": "ready",
        "dependencies": {"postgres": "ok", "qdrant": "ok"},
    }


def test_ready_returns_service_unavailable_when_dependency_is_down() -> None:
    checker = StubReadinessChecker(
        ReadinessReport(dependencies={"postgres": False, "qdrant": True})
    )

    response = asyncio.run(_request(create_app(dependency_checker=checker), "/ready"))

    assert response.status_code == 503
    assert response.json() == {
        "status": "not_ready",
        "dependencies": {"postgres": "unavailable", "qdrant": "ok"},
    }


def test_search_metrics_are_logged_without_query_or_candidate_payloads() -> None:
    record = logging.LogRecord(
        name="research_platform.search",
        level=logging.INFO,
        pathname=__file__,
        lineno=1,
        msg="search_completed",
        args=(),
        exc_info=None,
    )
    record.request_id = "request-safe-001"
    record.snapshot_id = "snapshot-safe"
    record.retrieval_profile_id = "profile-safe"
    record.requested_mode = "reranked"
    record.effective_mode = "hybrid"
    record.candidate_counts = {"fused": 50, "reranker_failure_type": "Timeout"}
    record.total_duration_ms = 123.4
    record.query = "must-not-be-logged"
    record.candidate_ids = ["must-not-be-logged"]

    formatted = JsonFormatter().format(record)
    payload = json.loads(formatted)

    assert payload["snapshot_id"] == "snapshot-safe"
    assert payload["candidate_counts"]["fused"] == 50
    assert payload["total_duration_ms"] == 123.4
    assert "query" not in payload
    assert "candidate_ids" not in payload
    assert "must-not-be-logged" not in formatted


def test_ready_reports_phase2_runtime_unavailable(monkeypatch) -> None:
    from research_platform.config import Settings
    from research_platform.search.application import SearchDependencyUnavailable

    async def unavailable(_settings: Settings) -> object:
        raise SearchDependencyUnavailable("synthetic unavailable runtime")

    monkeypatch.setattr(
        "research_platform.search.application.create_phase2_runtime", unavailable
    )
    checker = StubReadinessChecker(
        ReadinessReport(dependencies={"postgres": True, "qdrant": True})
    )
    app = create_app(
        settings=Settings(environment="development"), dependency_checker=checker
    )

    async def request_during_lifespan() -> httpx.Response:
        async with app.router.lifespan_context(app):
            return await _request(app, "/ready")

    response = asyncio.run(request_during_lifespan())

    assert response.status_code == 503
    assert response.json() == {
        "status": "not_ready",
        "dependencies": {
            "postgres": "ok",
            "qdrant": "ok",
            "phase2_search": "unavailable",
        },
    }


def test_loaded_models_are_kept_out_of_garbage_collection(monkeypatch) -> None:
    from types import SimpleNamespace

    from research_platform.api import app as app_module
    from research_platform.config import Settings

    async def close() -> None:
        pass

    async def start(_settings: Settings) -> object:
        return SimpleNamespace(api_services=None, close=close)

    events: list[str] = []
    collector = SimpleNamespace(
        collect=lambda: events.append("collect"), freeze=lambda: events.append("freeze")
    )
    monkeypatch.setattr(app_module, "_start_search_runtime", start)
    monkeypatch.setattr(app_module, "gc", collector)
    app = create_app(settings=Settings(environment="development"))

    async def run() -> None:
        async with app.router.lifespan_context(app):
            assert events == ["collect", "freeze"]

    asyncio.run(run())


def test_search_start_is_repeated_in_a_new_process_while_models_cannot_load(
    monkeypatch, caplog
) -> None:
    from research_platform.api import app as app_module
    from research_platform.config import Settings
    from research_platform.ingestion.embeddings import EmbeddingModelError
    from research_platform.search.application import SearchDependencyUnavailable

    outcome: list[object] = []

    async def create(_settings: Settings) -> object:
        if isinstance(outcome[0], Exception):
            raise outcome[0]
        return outcome[0]

    def restart(attempt: int) -> None:
        raise SystemExit(attempt)

    def start(attempt: int | None = None) -> object:
        if attempt is not None:
            monkeypatch.setenv(app_module._SEARCH_START_VARIABLE, str(attempt))
        return asyncio.run(app_module._start_search_runtime(settings))

    monkeypatch.setattr(
        "research_platform.search.application.create_phase2_runtime", create
    )
    monkeypatch.setattr(app_module, "_SEARCH_START_WAIT_SECONDS", 0)
    monkeypatch.setattr(app_module, "_restart_process", restart)
    settings = Settings(environment="development")

    lost = EmbeddingModelError("could not be loaded")
    lost.__cause__ = RuntimeError("CUDA error: device lost")
    outcome[:] = [lost]
    with pytest.raises(SystemExit) as restarted:
        start()
    assert restarted.value.code == 2
    assert caplog.records[-1].reason == "CUDA error: device lost"
    with pytest.raises(SystemExit) as restarted:
        start(2)
    assert restarted.value.code == 3
    with pytest.raises(EmbeddingModelError):
        start(3)

    outcome[:] = ["runtime"]
    assert start(2) == "runtime"
    assert app_module._SEARCH_START_VARIABLE not in os.environ

    outcome[:] = [SearchDependencyUnavailable("wrong snapshot")]
    with pytest.raises(SearchDependencyUnavailable):
        start()


def test_restart_replaces_the_process_and_closes_its_handles(tmp_path) -> None:
    program = tmp_path / "program.py"
    program.write_text(
        "import os, sys\n"
        "from research_platform.api import app\n"
        "attempt = os.environ.get(app._SEARCH_START_VARIABLE)\n"
        "print(os.getpid(), attempt, sys.argv[1:], os.path.exists('/proc/self/fd/50'))\n"
        "if attempt is None:\n"
        "    os.dup2(0, 50, inheritable=True)\n"
        "    app._restart_process(2)\n"
    )
    output = subprocess.run(
        [sys.executable, str(program), "--port", "8000"],
        capture_output=True,
        text=True,
        check=True,
        timeout=60,
    ).stdout.splitlines()

    first, second = (line.split(" ", maxsplit=1) for line in output)
    assert first[0] == second[0]
    assert first[1] == "None ['--port', '8000'] False"
    assert second[1] == "2 ['--port', '8000'] False"
