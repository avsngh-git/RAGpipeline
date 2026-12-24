"""Run each ingestion request in its own process, so that its GPU memory is freed.

A process that has used CUDA keeps a few hundred MiB on the GPU until it exits, also after
its models are closed. On a 4 GB GPU the model that writes the answer needs that memory.
"""

from __future__ import annotations

import asyncio
import logging
import multiprocessing
import signal
from collections.abc import Awaitable, Callable, Mapping
from multiprocessing.connection import Connection

from opentelemetry import context, propagate

from research_platform.config import Settings
from research_platform.observability.logging_config import configure_logging
from research_platform.observability.tracing import (
    TracingSettings,
    configure_tracing,
    shutdown_tracing,
)
from research_platform.worker.queue import IngestionRequest, IngestionTerminalStatus

logger = logging.getLogger(__name__)

Result = tuple[IngestionTerminalStatus, Mapping[str, object]]
Work = Callable[[IngestionRequest], Awaitable[Result]]

_EXIT_SECONDS = 30.0


class ChildProcessHandler:
    """An ``IngestionHandler`` that runs ``work``, a module-level function, in a child."""

    def __init__(self, work: Work) -> None:
        self._work = work

    async def handle(self, request: IngestionRequest) -> Result:
        # CUDA does not work in a forked process.
        spawn = multiprocessing.get_context("spawn")
        receiver, sender = spawn.Pipe(duplex=False)
        trace_context: dict[str, str] = {}
        propagate.inject(trace_context)
        process = spawn.Process(
            target=_run, args=(self._work, request, sender, trace_context)
        )
        process.start()
        # Without this copy, receiving ends when the child dies.
        sender.close()
        try:
            result: Result = await asyncio.to_thread(receiver.recv)
            await asyncio.to_thread(process.join, _EXIT_SECONDS)
            return result
        except EOFError:
            raise RuntimeError("the ingestion process ended without a result") from None
        finally:
            # Still running only if this request was cancelled or the exit hangs.
            if process.is_alive():
                process.kill()


def _run(
    work: Work,
    request: IngestionRequest,
    sender: Connection,
    trace_context: Mapping[str, str],
) -> None:
    # Ctrl-C reaches the child too, but the worker finishes its current request.
    signal.signal(signal.SIGINT, signal.SIG_IGN)
    settings = Settings()
    configure_logging(settings.log_level)
    configure_tracing(
        TracingSettings.from_env(settings.environment), service_name="research-worker"
    )
    context.attach(propagate.extract(trace_context))
    result: Result
    try:
        result = asyncio.run(_awaited(work, request))
    except Exception as error:
        logger.exception(
            "ingestion request failed", extra={"ingestion_request_id": str(request.id)}
        )
        result = "failed", {"error_type": type(error).__name__}
    finally:
        shutdown_tracing()
    sender.send(result)


async def _awaited(work: Work, request: IngestionRequest) -> Result:
    return await work(request)
