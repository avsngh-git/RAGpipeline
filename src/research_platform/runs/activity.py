"""What one principal's runs did over a period, added up from the run records."""

from __future__ import annotations

from collections.abc import Sequence
from datetime import datetime
from statistics import median
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

from research_platform.runs.contracts import (
    AnswerOutcome,
    FailureCategory,
    ResearchMode,
    RunStatus,
    RunSummary,
)

_LISTED_RUNS = 5


class StepTotals(BaseModel):
    """One kind of step, added up over every run of the period."""

    model_config = ConfigDict(frozen=True, extra="forbid")
    source: Literal["model", "tool"]
    name: str
    calls: int = Field(ge=1)
    failed: int = Field(ge=0)
    total_seconds: float = Field(ge=0)
    median_seconds: float = Field(ge=0)
    slowest_seconds: float = Field(ge=0)


class ModeTotals(BaseModel):
    """The runs of one mode. Times are from the question to the answer."""

    model_config = ConfigDict(frozen=True, extra="forbid")
    mode: ResearchMode
    runs: int = Field(ge=1)
    completed: int = Field(ge=0)
    failed: int = Field(ge=0)
    cancelled: int = Field(ge=0)
    without_answer: int = Field(ge=0)
    median_seconds: float | None = None
    slowest_seconds: float | None = None


class ActivityView(BaseModel):
    """A principal's runs since a moment, for the Activity page."""

    model_config = ConfigDict(frozen=True, extra="forbid")
    since: datetime
    modes: tuple[ModeTotals, ...]
    steps: tuple[StepTotals, ...]
    failed_runs: tuple[RunSummary, ...]
    slowest_runs: tuple[RunSummary, ...]


def summarize_activity(
    since: datetime, runs: Sequence[RunSummary], steps: Sequence[StepTotals]
) -> ActivityView:
    """Add up runs (newest first); steps are already added up by the store."""
    failed = [run for run in runs if _failed(run)]
    finished = [run for run in runs if run.status is RunStatus.COMPLETED]
    return ActivityView(
        since=since,
        modes=tuple(
            _mode_totals(mode, selected)
            for mode in ResearchMode
            if (selected := [run for run in runs if run.mode is mode])
        ),
        steps=tuple(
            sorted(
                steps, key=lambda step: (-step.total_seconds, step.source, step.name)
            )
        ),
        failed_runs=tuple(failed[:_LISTED_RUNS]),
        slowest_runs=tuple(
            sorted(finished, key=_elapsed_seconds, reverse=True)[:_LISTED_RUNS]
        ),
    )


def _mode_totals(mode: ResearchMode, runs: Sequence[RunSummary]) -> ModeTotals:
    completed = [run for run in runs if run.status is RunStatus.COMPLETED]
    times = [_elapsed_seconds(run) for run in completed]
    return ModeTotals(
        mode=mode,
        runs=len(runs),
        completed=len(completed),
        failed=sum(_failed(run) for run in runs),
        cancelled=sum(
            run.failure_category is FailureCategory.CANCELLED_BY_PRINCIPAL
            for run in runs
        ),
        without_answer=sum(
            run.answer_outcome is AnswerOutcome.INSUFFICIENT_EVIDENCE for run in runs
        ),
        median_seconds=median(times) if times else None,
        slowest_seconds=max(times) if times else None,
    )


def _failed(run: RunSummary) -> bool:
    """A run its owner cancelled did not fail."""
    return (
        run.status is RunStatus.FAILED
        and run.failure_category is not FailureCategory.CANCELLED_BY_PRINCIPAL
    )


def _elapsed_seconds(run: RunSummary) -> float:
    if run.completed_at is None:
        return run.active_seconds
    return max(0.0, (run.completed_at - run.created_at).total_seconds())
