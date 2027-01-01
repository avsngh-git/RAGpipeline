"""Memory of the machine and its GPU, read without starting another process."""

from __future__ import annotations

import sys
from pathlib import Path

from pydantic import BaseModel, ConfigDict, Field


class MemoryUse(BaseModel):
    """Bytes in use out of the bytes there are."""

    model_config = ConfigDict(frozen=True, extra="forbid")
    used_bytes: int = Field(ge=0)
    total_bytes: int = Field(gt=0)


class LoadedModel(BaseModel):
    """A model Ollama holds in memory now."""

    model_config = ConfigDict(frozen=True, extra="forbid")
    name: str
    total_bytes: int = Field(ge=0)
    gpu_bytes: int = Field(ge=0)


def system_memory(meminfo: Path = Path("/proc/meminfo")) -> MemoryUse | None:
    """Memory that programs cannot get, as the kernel estimates it. Linux only.

    Under WSL this is WSL's own memory, which is what the app and its containers share.
    """
    try:
        values = _kilobytes(meminfo)
        total = values["MemTotal"] * 1024
        return MemoryUse(
            used_bytes=max(0, total - values["MemAvailable"] * 1024), total_bytes=total
        )
    except (OSError, ValueError, KeyError, IndexError):
        return None


def app_memory_bytes(status: Path = Path("/proc/self/status")) -> int | None:
    """Memory this process holds now. Linux only."""
    try:
        return _kilobytes(status)["VmRSS"] * 1024
    except (OSError, ValueError, KeyError, IndexError):
        return None


def gpu_memory() -> MemoryUse | None:
    """Memory in use on the GPU by every program, when this process already uses it.

    It asks the driver through PyTorch and never starts nvidia-smi. It does not open the
    GPU itself either, because that alone would take memory from the models.
    """
    torch = sys.modules.get("torch")
    if torch is None:
        return None
    try:
        if not torch.cuda.is_initialized():
            return None
        free, total = torch.cuda.mem_get_info()
        return MemoryUse(used_bytes=max(0, total - free), total_bytes=total)
    except Exception:  # A driver that was reset raises its own error types.
        return None


def _kilobytes(path: Path) -> dict[str, int]:
    """The ``Name:  123 kB`` lines of a file in /proc."""
    return {
        name: int(value.split()[0])
        for name, _, value in (
            line.partition(":")
            for line in path.read_text(encoding="utf-8").splitlines()
        )
        if value.endswith(" kB")
    }
