"""Health and loaded models of the local Ollama server."""

from __future__ import annotations

import time
from collections.abc import Callable
from typing import Any

import httpx

from research_platform.observability.machine import LoadedModel


async def loaded_ollama_models(
    http: httpx.AsyncClient, *, timeout_seconds: float = 2.0
) -> tuple[LoadedModel, ...] | None:
    """The models in memory, or None when Ollama does not say. It loads nothing."""
    try:
        response = await http.get("/api/ps", timeout=timeout_seconds)
        response.raise_for_status()
        return tuple(
            LoadedModel(
                name=item["name"],
                total_bytes=item["size"],
                gpu_bytes=item.get("size_vram", 0),
            )
            for item in response.json()["models"]
        )
    except (httpx.HTTPError, ValueError, TypeError, KeyError, AttributeError):
        return None


class OllamaProbe:
    """Cached check that Ollama answers and has every configured model."""

    def __init__(
        self,
        http: httpx.AsyncClient,
        *,
        models: tuple[str, ...],
        ttl_seconds: float = 15.0,
        timeout_seconds: float = 2.0,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self._http = http
        self._models = {
            model if ":" in model else f"{model}:latest" for model in models
        }
        self._ttl_seconds = ttl_seconds
        self._timeout_seconds = timeout_seconds
        self._clock = clock
        self._cached_at: float | None = None
        self._cached_result = False

    async def __call__(self) -> bool:
        now = self._clock()
        if self._cached_at is not None and now - self._cached_at < self._ttl_seconds:
            return self._cached_result
        try:
            response = await self._http.get("/api/tags", timeout=self._timeout_seconds)
            payload: Any = response.json()
            models = payload.get("models") if isinstance(payload, dict) else None
            installed = {
                item.get(key)
                for item in (models if isinstance(models, list) else ())
                if isinstance(item, dict)
                for key in ("name", "model")
            }
            available = response.status_code == 200 and self._models <= installed
        except (httpx.HTTPError, ValueError, TypeError):
            available = False
        self._cached_at = now
        self._cached_result = available
        return available
