"""Move a loaded PyTorch model between the GPU and the CPU without changing its results."""

from __future__ import annotations

from typing import Any, Literal


def move_model(model: Any, device: Literal["cpu", "cuda"], dtype: Any) -> None:
    """Move a model and give its weights ``dtype``, casting on the CPU side.

    Only the weights are cast. ``model.to(dtype=...)`` would also round buffers, such as
    rotary position frequencies, that stay in full precision in a half-precision model.
    """
    if device == "cpu":
        model.to(device)
    for parameter in model.parameters():
        parameter.data = parameter.data.to(dtype)
    if device != "cpu":
        model.to(device)
