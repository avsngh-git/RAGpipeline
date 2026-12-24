"""Code-driven import of relevant papers found online by a deep research run.

The model judges one abstract at a time. Code chooses which papers are judged, asks
for the import and searches the imported papers, so a run never depends on the model
proposing those steps.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import Any, Final, cast

from pydantic import BaseModel, ConfigDict, Field

from research_platform.agents.actions import (
    RequestIngestionAction,
    SearchEvidenceAction,
)
from research_platform.agents.nodes import (
    NodeDependencies,
    record_observation,
    run_action_observed,
)
from research_platform.agents.prompts import judge_messages
from research_platform.agents.state import ResearchState
from research_platform.llm.contracts import LLMInvalidOutput, StructuredCall
from research_platform.llm.types import CallKind
from research_platform.tools.research_tools import CollectedEvidence, ToolObservation

# RequestIngestionAction accepts at most five papers.
_MAX_IMPORTS: Final = 5
IMPORTED_PASSAGE_LIMIT: Final = 10


class AbstractJudgment(BaseModel):
    """Whether one paper's full text is likely to help answer the question."""

    model_config = ConfigDict(frozen=True, extra="forbid", str_strip_whitespace=True)

    reason: str = Field(max_length=400)
    relevant: bool


def importable_abstracts(observation: ToolObservation) -> tuple[CollectedEvidence, ...]:
    """Abstracts of discovered papers that are not in the library, best match first."""
    metadata_only = {
        paper["paper_id"]
        for paper in observation.summary.get("papers", [])
        if paper["catalog_status"] == "metadata_only"
    }
    return tuple(
        item for item in observation.evidence if item.paper_id in metadata_only
    )


async def import_relevant_papers(
    deps: NodeDependencies, state: ResearchState, discovered: ToolObservation
) -> tuple[dict[str, Any], str | None]:
    """Judge discovered papers not judged before and request the import of the relevant ones.

    Returns the state update and the ingestion request's ID, or ``None`` when no paper
    was relevant or the membership policy accepted none.
    """
    limit = min(_MAX_IMPORTS, deps.context.budgets.max_papers_per_wait)
    relevant: list[str] = []
    judgments: list[dict[str, str]] = []
    judged = state.get("judged_paper_ids", [])
    for abstract in importable_abstracts(discovered):
        if abstract.paper_id in judged:
            continue
        if len(relevant) == limit:
            break
        judgment = await _judge(deps, state["question"], abstract)
        if judgment.relevant:
            relevant.append(abstract.paper_id)
        judgments.append(
            {
                "paper_id": abstract.paper_id,
                "decision": "relevant" if judgment.relevant else "not_relevant",
                "reason": judgment.reason,
            }
        )
    if not judgments:
        return {}, None

    update: dict[str, Any] = {
        "model_calls": state["model_calls"] + len(judgments),
        "judged_paper_ids": [*judged, *(row["paper_id"] for row in judgments)],
    }
    update.update(
        await record_observation(
            deps,
            state,
            ToolObservation(
                ordinal=state["ledger"].records,
                tool="judge_abstracts",
                arguments={"paper_ids": [row["paper_id"] for row in judgments]},
                status="succeeded",
                summary={"decisions": judgments},
            ),
        )
    )
    if not relevant:
        return update, None

    requested, observation = await run_action_observed(
        deps,
        cast(ResearchState, {**state, **update}),
        RequestIngestionAction(
            tool="request_ingestion",
            paper_ids=tuple(relevant),
            reason="abstract judged relevant to the question",
        ),
    )
    request_id = observation.summary.get("request_id")
    return {**update, **requested}, request_id if isinstance(request_id, str) else None


async def search_imported_papers(
    deps: NodeDependencies, state: ResearchState, outcomes: Sequence[Mapping[str, Any]]
) -> dict[str, Any]:
    """Search the papers a run just imported and put their passages first."""
    paper_ids = tuple(
        outcome["paper_id"] for outcome in outcomes if outcome["status"] == "ingested"
    )
    if not paper_ids:
        return {}
    update, _ = await run_action_observed(
        deps,
        state,
        SearchEvidenceAction(
            tool="search_evidence",
            query=state["question"][:500],
            paper_ids=paper_ids,
            year_from=None,
            year_to=None,
            limit=IMPORTED_PASSAGE_LIMIT,
        ),
        evidence_first=True,
    )
    return update


async def _judge(
    deps: NodeDependencies, question: str, abstract: CollectedEvidence
) -> AbstractJudgment:
    try:
        result = await deps.llm.generate(
            StructuredCall(
                kind=CallKind.JUDGE,
                messages=judge_messages(
                    question=question, title=abstract.title, abstract=abstract.text
                ),
                output_model=AbstractJudgment,
                think=False,
                max_output_tokens=256,
                max_repair_attempts=deps.context.budgets.max_model_retries,
            )
        )
    except LLMInvalidOutput:
        return AbstractJudgment(
            reason="the model gave no valid judgment", relevant=False
        )
    return result.value
