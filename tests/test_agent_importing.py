"""Deep research finds, chooses, imports and searches papers without the model asking."""

from __future__ import annotations

import json
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import Any
from uuid import UUID

import pytest
from langgraph.checkpoint.memory import InMemorySaver

from research_platform.agents.answering import WriterSlot
from research_platform.agents.graph_deep import build_deep_graph
from research_platform.discovery.online import DiscoveredPaper
from research_platform.ingestion.openalex import OpenAlexRequestError
from research_platform.llm.scripted import ScriptedLLM, ScriptedReply
from research_platform.llm.types import CallKind, DecodingSettings, ModelIdentity
from research_platform.runs.checkpointing import checkpoint_serializer
from research_platform.runs.contracts import (
    ResearchFilters,
    ResearchMode,
    ResearchRequest,
    RunBudgets,
    RunStatus,
)
from research_platform.runs.memory import InMemoryRunStore
from research_platform.runs.repository import ToolCallRecord
from research_platform.runs.runner import (
    AnswerWriter,
    ResearchRunner,
    RunnerDependencies,
    ServingIdentity,
)
from research_platform.search.contracts import SearchRequest
from research_platform.tools.fakes import (
    FakeCorpus,
    FakeDiscoveryService,
    FakeIngestionPolicy,
    FakePaper,
    FakePassage,
    fake_services,
)
from research_platform.tools.research_tools import ResearchTools
from research_platform.worker.queue import IngestionRequest

_OLD = UUID("aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa")
_NEW = UUID("bbbbbbbb-bbbb-4bbb-8bbb-bbbbbbbbbbbb")
_SYNTHESIS = json.dumps(
    {"statements": [{"facts": [1], "text": "Retrieval improves ranking"}]}
)


def _paper(
    paper_id: str,
    status: Any = "metadata_only",
    *,
    importable: bool = True,
    title: str | None = None,
) -> DiscoveredPaper:
    return DiscoveredPaper(
        paper_id=paper_id,
        openalex_id=paper_id,
        title=title or f"Title {paper_id}",
        publication_year=2024,
        abstract=f"Abstract of {paper_id}",
        similarity=0.9,
        catalog_status=status,
        importable=importable and status == "metadata_only",
    )


def _choose(*numbers: int) -> ScriptedReply:
    return ScriptedReply(
        kind=CallKind.JUDGE, content=json.dumps({"papers": list(numbers)})
    )


def _evaluation(*actions: dict[str, str], sufficient: bool) -> ScriptedReply:
    # In live runs the 2B model often left next_actions out.
    decision = {"sufficient": sufficient} | (
        {"next_actions": list(actions)} if actions else {}
    )
    return ScriptedReply(kind=CallKind.EVALUATE, content=json.dumps(decision))


class _Search:
    """The old snapshot holds W123; the new one also holds the imported W501."""

    def __init__(self) -> None:
        old = FakeCorpus(
            snapshot_id=_OLD,
            papers=(FakePaper("W123", "Retrieval study", 2024),),
            passages=(FakePassage("chunk-1", "W123", "retrieval improves ranking"),),
        )
        new = FakeCorpus(
            snapshot_id=_NEW,
            papers=(*old.papers, FakePaper("W501", "Imported retrieval study", 2024)),
            passages=(
                *old.passages,
                FakePassage("chunk-2", "W501", "imported retrieval result"),
            ),
        )
        self.by_snapshot = {
            _OLD: fake_services(old)[0],
            _NEW: fake_services(new)[0],
        }

    async def execute(self, request: SearchRequest, *, request_id: str) -> Any:
        return await self.by_snapshot[request.snapshot_id].execute(
            request, request_id=request_id
        )


class _Queue:
    """Reports one finished import, with W502 lacking a permitted source."""

    async def get(self, request_id: UUID) -> IngestionRequest:
        from datetime import UTC, datetime

        return IngestionRequest(
            request_id,
            UUID(int=1),
            None,
            "run",
            ("W501", "W502"),
            "partially_succeeded",
            1,
            {
                "generation": 2,
                "snapshot_id": str(_NEW),
                "outcomes": [
                    {"paper_id": "W501", "status": "ingested", "reason": "ingested"},
                    {
                        "paper_id": "W502",
                        "status": "metadata_only",
                        "reason": "no_permitted_source",
                    },
                ],
            },
            created_at=datetime.now(UTC),
        )


async def _run(
    discovered: tuple[DiscoveredPaper, ...],
    choice: ScriptedReply | tuple[ScriptedReply, ...] | None,
    writer: tuple[ScriptedLLM, WriterSlot] | None = None,
    semantic_error: Exception | None = None,
    semantic_empty: bool = False,
    **budgets: int,
) -> tuple[list[ToolCallRecord], ScriptedLLM, FakeIngestionPolicy]:
    store = InMemoryRunStore()
    run_id = await store.create_run(
        ResearchRequest(
            question="retrieval",
            mode=ResearchMode.DEEP_RESEARCH,
            filters=ResearchFilters.model_validate({}),
        ),
        generation=1,
    )
    llm = ScriptedLLM(
        (
            ScriptedReply(
                kind=CallKind.PLAN,
                tool_calls=(
                    {
                        "function": {
                            "name": "search_papers",
                            "arguments": {"query": "retrieval"},
                        }
                    },
                ),
            ),
            *(() if writer else (_evaluation(sufficient=False),)),
            *(choice if isinstance(choice, tuple) else (choice,) if choice else ()),
            *(() if writer else (_evaluation(sufficient=True),)),
            ScriptedReply(kind=CallKind.SYNTHESIZE, content=_SYNTHESIS),
            ScriptedReply(kind=CallKind.SYNTHESIZE, content=_SYNTHESIS),
            ScriptedReply(kind=CallKind.SYNTHESIZE, content=_SYNTHESIS),
        ),
        identity=ModelIdentity(
            name="scripted", runtime="scripted", context_tokens=8192
        ),
    )
    policy = FakeIngestionPolicy(
        {f"W50{index}": (False, 2024, "en") for index in range(1, 9)}
    )
    _, papers, citations, related = fake_services(
        FakeCorpus(snapshot_id=_OLD, papers=(), passages=())
    )
    runner = ResearchRunner(
        RunnerDependencies(
            repository=store,
            tools=ResearchTools(
                search=_Search(),
                papers=papers,
                citations=citations,
                related=related,
                discovery=FakeDiscoveryService(
                    discovered,
                    semantic_error=semantic_error,
                    semantic_empty=semantic_empty,
                ),
                ingestion=policy,
            ),
            llm=llm,
            checkpointer=InMemorySaver(serde=checkpoint_serializer()),
            serving=ServingIdentity(_OLD, "sha256:" + "a" * 64, generation=1),
            thinking=frozenset(),
            code_revision="test-revision",
            graphs={ResearchMode.DEEP_RESEARCH: build_deep_graph},
            budgets=RunBudgets.model_validate(budgets),
            ingestion=_Queue(),
            writer=(
                AnswerWriter(
                    writer[0],
                    DecodingSettings(seed=1, context_tokens=8192, timeout_seconds=60),
                    writer[1],
                )
                if writer
                else None
            ),
        )
    )
    assert await runner.run(run_id) is RunStatus.COMPLETED
    return store.tool_calls(run_id), llm, policy


def _summary(calls: list[ToolCallRecord], tool: str) -> dict[str, Any]:
    (call,) = (item for item in calls if item.tool_name == tool)
    return dict(call.result_summary)


@pytest.mark.anyio
async def test_relevant_papers_are_imported_and_searched() -> None:
    calls, llm, policy = await _run(
        (_paper("W500", "ingested"), _paper("W501"), _paper("W502"), _paper("W503")),
        _choose(1, 2),
    )

    # W500 is already in the library, so it is not listed.
    (choice,) = (call for call in calls if call.tool_name == "choose_papers")
    assert choice.arguments["paper_ids"] == ["W501", "W502", "W503"]
    assert choice.result_summary["chosen_paper_ids"] == ["W501", "W502"]
    prompt = next(c for c in llm.calls if c.kind is CallKind.JUDGE).messages[-1].content
    assert "[1] Title W501\nAbstract of W501\n\n[2] Title W502" in prompt
    assert [call["paper_ids"] for call in policy.calls] == [("W501", "W502")]
    assert [call.tool_name for call in calls] == [
        "search_papers",
        "search_evidence",
        "discover_papers",
        "choose_papers",
        "request_ingestion",
        "ingestion_wait",
        "search_evidence",
    ]
    assert calls[-1].arguments["paper_ids"] == ["W501"]
    assert [row["paper_id"] for row in calls[-1].result_summary["chunks"]] == ["W501"]


@pytest.mark.anyio
async def test_only_papers_that_can_be_imported_are_listed_and_each_once() -> None:
    calls, _, policy = await _run(
        (
            _paper("W504", importable=False),
            _paper("W501", title="Same Title"),
            _paper("W502", title="Same title."),
            _paper("W503"),
        ),
        _choose(1, 2),
    )

    (choice,) = (call for call in calls if call.tool_name == "choose_papers")
    assert choice.arguments["paper_ids"] == ["W501", "W503"]
    assert [call["paper_ids"] for call in policy.calls] == [("W501", "W503")]


@pytest.mark.anyio
async def test_at_most_three_papers_are_imported() -> None:
    calls, _, policy = await _run(
        tuple(_paper(f"W50{index}") for index in range(1, 6)), _choose(1, 2, 3, 4, 5)
    )

    assert [call["paper_ids"] for call in policy.calls] == [("W501", "W502", "W503")]
    assert _summary(calls, "choose_papers")["chosen_paper_ids"] == [
        "W501",
        "W502",
        "W503",
    ]


@pytest.mark.anyio
async def test_imported_passages_lead_the_prompt_even_when_evidence_is_full() -> None:
    _, llm, _ = await _run((_paper("W501"),), _choose(1), max_evidence_passages=1)

    prompt = (
        next(call for call in llm.calls if call.kind is CallKind.SYNTHESIZE)
        .messages[-1]
        .content
    )
    assert "imported retrieval result" in prompt
    assert prompt.index("imported retrieval result") < prompt.index(
        "retrieval improves ranking"
    )


@pytest.mark.anyio
async def test_nothing_is_requested_when_no_paper_is_chosen() -> None:
    calls, _, policy = await _run((_paper("W501"), _paper("W502")), _choose())

    assert policy.calls == []
    assert [call.tool_name for call in calls][-1] == "choose_papers"


@pytest.mark.anyio
async def test_choice_ignores_unknown_and_repeated_numbers_and_keeps_the_limit() -> (
    None
):
    _, _, policy = await _run(
        tuple(_paper(f"W50{index}") for index in range(1, 6)),
        _choose(9, 3, 3, 1, 2),
        max_papers_per_wait=2,
    )

    assert [call["paper_ids"] for call in policy.calls] == [("W503", "W501")]


@pytest.mark.anyio
async def test_a_paper_found_twice_is_listed_once() -> None:
    again = {"tool": "discover_papers", "query": "another query"}
    calls, llm, _ = await _run(
        (_paper("W501"),),
        (_choose(), _evaluation(again, sufficient=False)),
        max_plan_rounds=4,
    )

    assert [c.tool_name for c in calls].count("discover_papers") == 2
    assert [c.kind for c in llm.calls].count(CallKind.JUDGE) == 1


@pytest.mark.anyio
async def test_the_writer_judges_and_chooses_in_its_gpu_slot() -> None:
    held: list[str] = []

    @asynccontextmanager
    async def slot() -> AsyncIterator[None]:
        held.append("enter")
        yield
        held.append("leave")

    writer = ScriptedLLM(
        (
            _evaluation(sufficient=False),
            _choose(),
            _evaluation(sufficient=True),
            ScriptedReply(kind=CallKind.SYNTHESIZE, content=_SYNTHESIS),
        ),
        identity=ModelIdentity(name="writer", runtime="scripted", context_tokens=8192),
    )
    _, llm, _ = await _run((_paper("W501"),), None, writer=(writer, slot))

    assert [call.kind for call in writer.calls] == [
        CallKind.EVALUATE,
        CallKind.JUDGE,
        CallKind.EVALUATE,
        CallKind.SYNTHESIZE,
    ]
    assert not {CallKind.EVALUATE, CallKind.JUDGE} & {call.kind for call in llm.calls}
    assert held == ["enter", "leave"] * 4


@pytest.mark.parametrize(
    ("error", "status"),
    [
        (OpenAlexRequestError("OpenAlex returned HTTP 429"), "failed"),
        (None, "succeeded"),
    ],
)
@pytest.mark.anyio
async def test_keywords_follow_a_semantic_search_that_failed_or_found_nothing(
    error: Exception | None, status: str
) -> None:
    terms = {"keywords": ["ListT5 reranking", "2024", "zero-shot"]}
    calls, llm, policy = await _run(
        (_paper("W501"),),
        (ScriptedReply(kind=CallKind.PLAN, content=json.dumps(terms)), _choose(1)),
        semantic_error=error,
        semantic_empty=error is None,
    )

    searches = [
        (call.tool_name, call.status) for call in calls if "discover" in call.tool_name
    ]
    assert searches == [
        ("discover_papers", status),
        ("discover_by_keywords", "succeeded"),
    ]
    (retry,) = (call for call in calls if call.tool_name == "discover_by_keywords")
    assert list(retry.arguments["terms"]) == ["ListT5 reranking", "zero-shot"]
    assert [call["paper_ids"] for call in policy.calls] == [("W501",)]
