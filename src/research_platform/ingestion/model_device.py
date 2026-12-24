"""Move a loaded PyTorch model between the GPU and the CPU, and reload a broken one."""

from __future__ import annotations

import importlib
import logging
from collections.abc import Callable
from typing import Any, Literal, TypeVar

Device = Literal["cpu", "cuda"]
Result = TypeVar("Result")

logger = logging.getLogger(__name__)


def move_model(model: Any, device: Device, dtype: Any) -> None:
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


def run_with_reload(
    use: Callable[[], Result],
    reload: Callable[[Device], None],
    *,
    operation: str,
    devices: tuple[Device, ...] = ("cuda", "cpu"),
) -> Result:
    """Run ``use``; when it fails, reload the model on each device in turn and repeat.

    An error on the GPU can leave a loaded model failing on every later call. The CPU
    is the last resort because it still works when the GPU does not.
    """
    try:
        return use()
    except Exception as error:
        log_model_failure(operation, error)
        if not devices:
            raise
    # Outside the handler, so that the error no longer keeps the old model alive.
    for device in devices[:-1]:
        try:
            reload(device)
            return use()
        except Exception as error:
            log_model_failure(f"{operation}_after_reload_on_{device}", error)
    reload(devices[-1])
    return use()


def log_model_failure(operation: str, error: Exception) -> None:
    """Log why a local model failed; callers only see a general error."""
    cause = error.__cause__ or error
    logger.warning(
        "local_model_failed",
        exc_info=cause,
        extra={
            "operation": operation,
            "error_type": type(cause).__name__,
            "reason": str(cause)[:300],
        },
    )


def release_model(model: Any) -> None:
    """Give a dropped model's memory back at once, on a broken GPU too.

    Emptying the weights needs no garbage collection, which can take seconds when part
    of the process is in swap and stops every other thread meanwhile.
    """
    try:
        torch = importlib.import_module("torch")
        for tensors in (model.parameters(), model.buffers()):
            for tensor in tensors:
                tensor.data = torch.empty(0, dtype=tensor.dtype)
        torch.cuda.empty_cache()
    except Exception as error:
        log_model_failure("release_model", error)
