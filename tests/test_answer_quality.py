from __future__ import annotations

import json
import sys
from datetime import UTC, datetime
from uuid import uuid4

import pytest

from research_platform.evaluation.answer_quality import (
    ClaimLabel,
    GateError,
    JudgeError,
    claim_records,
    command_judge,
    gate,
    judge_prompt,
    label_claims,
    label_counts,
    render_gate,
)
from research_platform.evaluation.experiments import (
    ExperimentRecord,
    ExperimentStatus,
)
from research_platform.runs.contracts import (
    ClaimResult,
    EvidenceCitation,
    SupportLabel,
)

CLAIMS = [
    {"text": "A beats B.", "sources": [{"paper": "P", "lines": "A 0.9; B 0.8"}]},
    {"text": "A is better than B.", "sources": [{"paper": "P", "lines": "A 0.9"}]},
]


def _label(claim: int, support: str = "supported", value: str = "useful") -> ClaimLabel:
    return ClaimLabel(claim=claim, support=support, value=value)


def _reply(*labels: ClaimLabel) -> str:
    return json.dumps({"labels": [label.model_dump(mode="json") for label in labels]})


def _record(**changes: object) -> ExperimentRecord:
    metrics = {
        "quick.completed": 10,
        "quick.useful_points": 20,
        "quick.weak_claims": 3,
        "quick.filler_claims": 10,
        "quick.uncovered_claims": 10,
        "unjudged": 0,
    }
    metrics.update(changes.pop("metrics", {}))  # type: ignore[call-overload]
    values: dict[str, object] = {
        "experiment_id": uuid4(),
        "suite": "agent-dev",
        "status": ExperimentStatus.COMPLETED,
        "dataset_name": "synthetic",
        "dataset_version": "v1",
        "dataset_sha256": "a" * 64,
        "code_revision": "revision",
        "versions": {"judge": "judge", "judge_prompt": "v1"},
        "metrics": metrics,
        "items_path": "items.jsonl",
        "started_at": datetime.now(UTC),
    }
    return ExperimentRecord.model_validate(values | changes)


def test_claim_records_hold_the_paper_title_and_cited_lines() -> None:
    claim = ClaimResult(
        claim_id="claim-1",
        text="A beats B.",
        evidence=(
            EvidenceCitation(handle="E1", chunk_id="c", paper_id="W1", quote="A 0.9"),
            EvidenceCitation(handle="E2", chunk_id="d", paper_id="W2", quote="B 0.8"),
        ),
        support=SupportLabel.SUPPORTED,
    )

    assert claim_records([claim], {"W1": "Paper one", "W2": None}) == [
        {
            "text": "A beats B.",
            "sources": [
                {"paper": "Paper one", "lines": "A 0.9"},
                {"paper": "W2", "lines": "B 0.8"},
            ],
        }
    ]


@pytest.mark.anyio
async def test_labels_are_read_from_a_fenced_reply() -> None:
    async def judge(prompt: str) -> str:
        assert prompt == judge_prompt("Is A better?", CLAIMS)
        return f"```json\n{_reply(_label(1), _label(2, value='repeat'))}\n```"

    labels = await label_claims(judge, "Is A better?", CLAIMS)

    assert [label.value.value for label in labels] == ["useful", "repeat"]


@pytest.mark.anyio
@pytest.mark.parametrize(
    "bad", ["no json", _reply(_label(1)), _reply(_label(2), _label(1)), '{"labels": 3}']
)
async def test_an_incomplete_reply_is_retried_once(bad: str) -> None:
    replies = [bad, _reply(_label(1), _label(2)), bad, bad]

    async def judge(_: str) -> str:
        return replies.pop(0)

    assert len(await label_claims(judge, "q", CLAIMS)) == 2
    with pytest.raises(JudgeError):
        await label_claims(judge, "q", CLAIMS)


@pytest.mark.anyio
async def test_no_claims_need_no_judge() -> None:
    async def judge(_: str) -> str:
        raise AssertionError("the judge must not run")

    assert await label_claims(judge, "q", []) == ()


@pytest.mark.anyio
async def test_command_judge_passes_the_prompt_on_standard_input() -> None:
    script = "import sys; print(sys.stdin.read().upper())"
    judge = command_judge(f"{sys.executable} -c '{script}'")

    assert (await judge("prompt $HOME")).strip() == "PROMPT $HOME"


@pytest.mark.anyio
@pytest.mark.parametrize(
    "command", [f"{sys.executable} -c 'raise SystemExit(3)'", "no-such-command-zq77"]
)
async def test_a_failing_command_is_a_judge_error(command: str) -> None:
    with pytest.raises(JudgeError):
        await command_judge(command)("prompt")


def test_every_claim_is_counted_once() -> None:
    labels = [
        _label(1),
        _label(2, value="repeat"),
        _label(3, value="not_useful"),
        _label(4, support="partly"),
        _label(5, support="unsupported", value="not_useful"),
    ]

    assert label_counts(labels, covered=True) == {
        "useful_points": 1,
        "weak_claims": 2,
        "filler_claims": 2,
        "uncovered_claims": 0,
    }
    assert label_counts(labels, covered=False) == {
        "useful_points": 0,
        "weak_claims": 2,
        "filler_claims": 0,
        "uncovered_claims": 5,
    }


def test_gate_passes_equal_answers() -> None:
    checks = gate(_record(), _record())

    assert len(checks) == 5
    assert all(check.passed for check in checks)
    assert render_gate(checks).endswith("Gate PASSED\n")


@pytest.mark.parametrize(
    ("metric", "allowed", "refused"),
    [
        ("quick.completed", 10, 9),
        ("quick.useful_points", 17, 16),
        ("quick.weak_claims", 9, 10),
        ("quick.filler_claims", 12, 13),
        ("quick.uncovered_claims", 11, 12),
    ],
)
def test_gate_limits(metric: str, allowed: int, refused: int) -> None:
    assert all(
        check.passed for check in gate(_record(), _record(metrics={metric: allowed}))
    )
    checks = gate(_record(), _record(metrics={metric: refused}))
    assert [check.metric for check in checks if not check.passed] == [metric]
    assert "Gate FAILED" in render_gate(checks)


@pytest.mark.parametrize(
    "changes",
    [
        {"status": ExperimentStatus.RUNNING},
        {"versions": {}},
        {"versions": {"judge": "other", "judge_prompt": "v1"}},
        {"metrics": {"unjudged": 1}},
        {"metrics": {"deep_research.useful_points": 1}},
        {"dataset_sha256": "b" * 64},
        {"suite": "retrieval-dev"},
    ],
)
def test_gate_refuses_experiments_that_do_not_compare(
    changes: dict[str, object],
) -> None:
    with pytest.raises(GateError):
        gate(_record(), _record(**changes))
