"""Deep research finds, judges, imports and searches papers without the model asking."""

from __future__ import annotations

import json
from typing import Any
from uuid import UUID

import pytest
from langgraph.checkpoint.memory import InMemorySaver

from research_platform.agents.graph_deep import build_deep_graph
from research_platform.discovery.online import DiscoveredPaper
from research_platform.llm.scripted import ScriptedLLM, ScriptedReply
from research_platform.llm.types import CallKind, ModelIdentity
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
    {
        "relevant_handles": ["E1"],
        "insufficient_evidence": False,
        "claims": [
            {
                "handle": "E1",
                "quote": "retrieval improves ranking",
                "text": "Retrieval improves ranking",
            }
        ],
        "answer": "Retrieval improves ranking.",
    }
)


def _paper(paper_id: str, status: Any = "metadata_only") -> DiscoveredPaper:
    return DiscoveredPaper(
        paper_id=paper_id,
        openalex_id=paper_id,
        title=f"Title {paper_id}",
        publication_year=2024,
        abstract=f"Abstract of {paper_id}",
        similarity=0.9,
        catalog_status=status,
    )


def _judge(relevant: bool) -> ScriptedReply:
    return ScriptedReply(
        kind=CallKind.JUDGE,
        content=json.dumps({"reason": "synthetic", "relevant": relevant}),
    )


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
    judgments: tuple[ScriptedReply, ...],
    planned: tuple[str, str] = ("search_papers", "retrieval"),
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
                            "name": planned[0],
                            "arguments": {"query": planned[1]},
                        }
                    },
                ),
            ),
            *judgments,
            ScriptedReply(
                kind=CallKind.EVALUATE,
                content=json.dumps(
                    {"sufficient": True, "missing": "", "next_actions": []}
                ),
            ),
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
                discovery=FakeDiscoveryService(discovered),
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
        (_judge(True), _judge(True), _judge(False)),
    )

    # W500 is already in the library, so it is not judged.
    decisions = _summary(calls, "judge_abstracts")["decisions"]
    assert [(row["paper_id"], row["decision"]) for row in decisions] == [
        ("W501", "relevant"),
        ("W502", "relevant"),
        ("W503", "not_relevant"),
    ]
    assert [call["paper_ids"] for call in policy.calls] == [("W501", "W502")]
    assert [call.tool_name for call in calls] == [
        "search_papers",
        "search_evidence",
        "discover_papers",
        "judge_abstracts",
        "request_ingestion",
        "ingestion_wait",
        "search_evidence",
    ]
    assert calls[-1].arguments["paper_ids"] == ["W501"]
    assert [row["paper_id"] for row in calls[-1].result_summary["chunks"]] == ["W501"]


@pytest.mark.anyio
async def test_imported_passages_lead_the_prompt_even_when_evidence_is_full() -> None:
    _, llm, _ = await _run((_paper("W501"),), (_judge(True),), max_evidence_passages=1)

    prompt = (
        next(call for call in llm.calls if call.kind is CallKind.SYNTHESIZE)
        .messages[-1]
        .content
    )
    evidence = prompt[prompt.rindex("\nEVIDENCE\n") :]
    assert "imported retrieval result" in evidence
    assert evidence.index("imported retrieval result") < evidence.index(
        "retrieval improves ranking"
    )


@pytest.mark.anyio
async def test_nothing_is_requested_when_no_abstract_is_relevant() -> None:
    calls, _, policy = await _run(
        (_paper("W501"), _paper("W502")), (_judge(False), _judge(False))
    )

    assert policy.calls == []
    assert [call.tool_name for call in calls][-1] == "judge_abstracts"


@pytest.mark.anyio
async def test_judging_stops_at_the_import_limit() -> None:
    calls, _, policy = await _run(
        tuple(_paper(f"W50{index}") for index in range(1, 6)),
        (_judge(True), _judge(True)),
        max_papers_per_wait=2,
    )

    assert len(_summary(calls, "judge_abstracts")["decisions"]) == 2
    assert [call["paper_ids"] for call in policy.calls] == [("W501", "W502")]


@pytest.mark.anyio
async def test_a_paper_found_twice_is_judged_once() -> None:
    calls, llm, _ = await _run(
        (_paper("W501"),),
        (_judge(False),),
        planned=("discover_papers", "another query"),
    )

    assert [c.tool_name for c in calls].count("discover_papers") == 2
    assert [c.kind for c in llm.calls].count(CallKind.JUDGE) == 1
