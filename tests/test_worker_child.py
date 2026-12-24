"""The ingestion worker runs each request in a process of its own."""

from __future__ import annotations

import asyncio
import multiprocessing
import os
import time
from collections.abc import Mapping
from pathlib import Path
from uuid import uuid4

import pytest

from research_platform.worker.child import ChildProcessHandler
from research_platform.worker.queue import IngestionRequest, IngestionTerminalStatus

Result = tuple[IngestionTerminalStatus, Mapping[str, object]]


# The child imports these functions by name, so they are at module level.
async def _report_process(request: IngestionRequest) -> Result:
    return "succeeded", {"pid": os.getpid(), "papers": list(request.paper_ids)}


async def _raise(request: IngestionRequest) -> Result:
    raise LookupError(request.id)


async def _die(request: IngestionRequest) -> Result:
    os._exit(1)


async def _write_pid_and_hang(request: IngestionRequest) -> Result:
    Path(request.paper_ids[0]).write_text(str(os.getpid()))
    await asyncio.sleep(60)
    return "succeeded", {}


def _request(*paper_ids: str) -> IngestionRequest:
    return IngestionRequest(
        id=uuid4(),
        collection_id=uuid4(),
        run_id=uuid4(),
        requested_by="run",
        paper_ids=paper_ids,
        status="claimed",
        attempts=1,
        result={},
    )


def _alive(pid: int) -> bool:
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    return True


def test_the_process_has_ended_when_the_result_arrives() -> None:
    status, result = asyncio.run(
        ChildProcessHandler(_report_process).handle(_request("W1", "W2"))
    )

    assert status == "succeeded"
    assert result["papers"] == ["W1", "W2"]
    pid = result["pid"]
    assert isinstance(pid, int) and pid != os.getpid()
    assert not _alive(pid)


def test_an_error_in_the_child_fails_the_request() -> None:
    result = asyncio.run(ChildProcessHandler(_raise).handle(_request("W1")))

    assert result == ("failed", {"error_type": "LookupError"})


def test_a_child_that_dies_is_an_error() -> None:
    with pytest.raises(RuntimeError, match="ended without a result"):
        asyncio.run(ChildProcessHandler(_die).handle(_request("W1")))


def test_cancelling_the_request_stops_the_child(tmp_path: Path) -> None:
    pid_file = tmp_path / "pid"

    async def exercise() -> int:
        handler = ChildProcessHandler(_write_pid_and_hang)
        task = asyncio.create_task(handler.handle(_request(str(pid_file))))
        while not (pid_file.exists() and pid_file.read_text()):
            assert not task.done()
            await asyncio.sleep(0.05)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        return int(pid_file.read_text())

    pid = asyncio.run(asyncio.wait_for(exercise(), 30))
    # The operating system reports a killed child until multiprocessing collects it.
    deadline = time.monotonic() + 5
    while _alive(pid) and time.monotonic() < deadline:
        multiprocessing.active_children()
        time.sleep(0.05)
    assert not _alive(pid)
