"""Lend the GPU that the search models use to the model that writes answers.

On a 4 GB GPU the writer does not fit beside the embedder and the reranker (ADR-0036).
"""

from __future__ import annotations

import asyncio
import importlib
import logging
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager
from typing import Literal

logger = logging.getLogger(__name__)

Move = Callable[[Literal["cpu", "cuda"]], Awaitable[None]]


class GpuHandoff:
    """Runs one borrower at a time while the search models work on the CPU."""

    def __init__(
        self,
        moves: tuple[Move, ...],
        *,
        before: Callable[[], Awaitable[None]],
        attempts: int = 10,
        retry_seconds: float = 1.0,
        free_cache: Callable[[], None] | None = None,
    ) -> None:
        self._moves = moves
        self._before = before
        self._attempts = attempts
        self._retry_seconds = retry_seconds
        self._free_cache = free_cache or _free_cuda_cache
        self._lock = asyncio.Lock()

    @asynccontextmanager
    async def lend(self) -> AsyncIterator[None]:
        """Free the GPU, let the borrower run, then take the GPU back.

        Searches keep working on the CPU meanwhile, only slower.
        """
        async with self._lock:
            try:
                for move in self._moves:
                    await move("cpu")
                self._free_cache()
                await self._before()
                yield
            finally:
                await self._take_back()

    async def _take_back(self) -> None:
        # The borrower's memory is freed shortly after its last reply.
        for _ in range(self._attempts):
            try:
                for move in self._moves:
                    await move("cuda")
                return
            except RuntimeError:
                # Out of memory. Leave no model spread over two devices for a search.
                for move in self._moves:
                    await move("cpu")
                self._free_cache()
                await asyncio.sleep(self._retry_seconds)
        logger.warning("search models stay on the CPU because the GPU is full")


def _free_cuda_cache() -> None:
    importlib.import_module("torch").cuda.empty_cache()
