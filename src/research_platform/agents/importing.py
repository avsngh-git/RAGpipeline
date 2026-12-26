"""Code-driven import of relevant papers found online by a deep research run.

The writer model sees the closest papers that can be imported and picks from them.
Code makes that list, asks for the import and searches the imported papers, so a run
never depends on the model proposing those steps.
"""

from __future__ import annotations

import re
from collections.abc import Mapping, Sequence
from typing import Annotated, Any, Final, cast

from pydantic import BaseModel, ConfigDict, Field

from research_platform.agents.actions import (
    DiscoverByKeywordsAction,
    DiscoverPapersAction,
    RequestIngestionAction,
    SearchEvidenceAction,
)
from research_platform.agents.answering import generate_with_writer
from research_platform.agents.nodes import (
    NodeDependencies,
    record_observation,
    run_action_observed,
)
from research_platform.agents.prompts import choose_messages, keyword_messages
from research_platform.agents.state import ResearchState
from research_platform.llm.contracts import LLMInvalidOutput, StructuredCall
from research_platform.llm.types import CallKind
from research_platform.tools.research_tools import CollectedEvidence, ToolObservation

# The model picks up to five papers and the first three are imported: each one takes
# about a minute, and five did not give better answers than fewer (ADR-0035).
_MAX_CHOSEN: Final = 5
_MAX_IMPORTS: Final = 3
_MAX_LISTED: Final = 10
IMPORTED_PASSAGE_LIMIT: Final = 10


class SearchTerms(BaseModel):
    """Terms for a keyword search, the most important first."""

    model_config = ConfigDict(frozen=True, extra="forbid", str_strip_whitespace=True)

    keywords: tuple[Annotated[str, Field(max_length=40)], ...] = Field(
        min_length=1, max_length=4
    )


class ChosenPapers(BaseModel):
    """The numbers of the listed papers whose subject matches the question."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    papers: tuple[int, ...] = Field(max_length=_MAX_CHOSEN)


def _new_papers(
    observation: ToolObservation, seen: Sequence[str]
) -> list[CollectedEvidence]:
    """Importable papers not listed before; OpenAlex can hold one paper twice."""
    papers: dict[str, CollectedEvidence] = {}
    for item in observation.importable:
        if item.paper_id not in seen:
            title = " ".join(re.findall(r"\w+", (item.title or item.paper_id).lower()))
            papers.setdefault(title, item)
    return list(papers.values())[:_MAX_LISTED]


async def discover_by_keywords(
    deps: NodeDependencies, state: ResearchState, first: DiscoverPapersAction
) -> tuple[dict[str, Any], ToolObservation | None]:
    """Search again with keywords from the model, if semantic search failed or
    found nothing.

    The observation is ``None`` when the model gave no usable term.
    """
    try:
        reply = await deps.llm.generate(
            StructuredCall(
                kind=CallKind.PLAN,
                messages=keyword_messages(question=state["question"]),
                output_model=SearchTerms,
                think=False,
                max_output_tokens=128,
                max_repair_attempts=deps.context.budgets.max_model_retries,
                temperature=0.0,
            )
        )
    except LLMInvalidOutput:
        return {}, None
    update = {"model_calls": state["model_calls"] + 1}
    # A bare number says nothing about the subject, but "ListT5" does.
    terms = tuple(term for term in reply.value.keywords if re.search("[A-Za-z]", term))
    if not terms:
        return update, None
    searched, observation = await run_action_observed(
        deps,
        cast(ResearchState, {**state, **update}),
        DiscoverByKeywordsAction(
            terms=terms,
            year_from=first.year_from,
            year_to=first.year_to,
            limit=first.limit,
        ),
    )
    return {**update, **searched}, observation


async def import_relevant_papers(
    deps: NodeDependencies, state: ResearchState, discovered: ToolObservation
) -> tuple[dict[str, Any], str | None]:
    """Let the writer model choose among papers not listed before, and request the import.

    Returns the state update and the ingestion request's ID, or ``None`` when no paper
    was chosen or the membership policy accepted none.
    """
    seen = state.get("listed_paper_ids", [])
    listed = _new_papers(discovered, seen)
    if not listed:
        return {}, None
    limit = min(_MAX_IMPORTS, deps.context.budgets.max_papers_per_wait)
    chosen = (await _choose(deps, state["question"], listed))[:limit]

    update: dict[str, Any] = {
        "model_calls": state["model_calls"] + 1,
        "listed_paper_ids": [*seen, *(abstract.paper_id for abstract in listed)],
    }
    update.update(
        await record_observation(
            deps,
            state,
            ToolObservation(
                ordinal=state["ledger"].records,
                tool="choose_papers",
                arguments={"paper_ids": [abstract.paper_id for abstract in listed]},
                status="succeeded",
                summary={"chosen_paper_ids": chosen},
            ),
        )
    )
    if not chosen:
        return update, None

    requested, observation = await run_action_observed(
        deps,
        cast(ResearchState, {**state, **update}),
        RequestIngestionAction(
            tool="request_ingestion",
            paper_ids=tuple(chosen),
            reason="chosen from its title and abstract",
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


async def _choose(
    deps: NodeDependencies, question: str, listed: Sequence[CollectedEvidence]
) -> list[str]:
    """The chosen papers' IDs in the model's order; an invalid reply chooses none."""
    call = StructuredCall(
        kind=CallKind.JUDGE,
        messages=choose_messages(
            question=question,
            papers=[(abstract.title, abstract.text) for abstract in listed],
        ),
        output_model=ChosenPapers,
        think=False,
        max_output_tokens=64,
        max_repair_attempts=deps.context.budgets.max_model_retries,
        temperature=0.0,
    )
    try:
        reply = await generate_with_writer(
            call, deps.writer or deps.llm, deps.writer_slot
        )
    except LLMInvalidOutput:
        return []
    return [
        listed[number - 1].paper_id
        for number in dict.fromkeys(reply.value.papers)
        if 1 <= number <= len(listed)
    ]
