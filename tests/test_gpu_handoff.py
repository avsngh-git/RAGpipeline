"""The search models leave the GPU for the writer and come back afterwards."""

from __future__ import annotations

import pytest

from research_platform.ingestion.model_device import move_model
from research_platform.search.gpu_handoff import GpuHandoff


class _Models:
    def __init__(self, *, full_for: int = 0) -> None:
        self.events: list[str] = []
        self.full_for = full_for

    async def move(self, device: str) -> None:
        if device == "cuda" and self.full_for > 0:
            self.full_for -= 1
            self.events.append("full")
            raise RuntimeError("CUDA out of memory")
        self.events.append(device)

    async def unload(self) -> None:
        self.events.append("unload")


def _handoff(models: _Models) -> GpuHandoff:
    return GpuHandoff(
        (models.move,),
        before=models.unload,
        attempts=3,
        retry_seconds=0,
        free_cache=lambda: None,
    )


@pytest.mark.anyio
async def test_gpu_is_lent_and_taken_back_after_an_error() -> None:
    models = _Models()

    with pytest.raises(ValueError, match="writer failed"):
        async with _handoff(models).lend():
            models.events.append("write")
            raise ValueError("writer failed")

    assert models.events == ["cpu", "unload", "write", "cuda"]


@pytest.mark.anyio
async def test_taking_back_waits_for_the_writer_to_unload() -> None:
    models = _Models(full_for=2)

    async with _handoff(models).lend():
        pass

    assert models.events == ["cpu", "unload", "full", "cpu", "full", "cpu", "cuda"]


@pytest.mark.anyio
async def test_a_full_gpu_leaves_the_search_models_working_on_the_cpu() -> None:
    models = _Models(full_for=99)

    async with _handoff(models).lend():
        pass

    assert models.events[-1] == "cpu"


def test_only_weights_are_cast_and_always_on_the_cpu() -> None:
    events: list[object] = []

    class Tensor:
        def to(self, dtype: str) -> Tensor:
            events.append(("cast", dtype))
            return self

    class Parameter:
        data = Tensor()

    class Model:
        def to(self, device: str) -> None:
            events.append(("move", device))

        def parameters(self) -> list[Parameter]:
            return [Parameter()]

    move_model(Model(), "cpu", "float32")
    move_model(Model(), "cuda", "float16")

    assert events == [
        ("move", "cpu"),
        ("cast", "float32"),
        ("cast", "float16"),
        ("move", "cuda"),
    ]
