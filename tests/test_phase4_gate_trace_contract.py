"""Phase 4 gate contract for a scripted research run's traces and logs."""

from __future__ import annotations

import asyncio
import dataclasses
import json
import logging
from pathlib import Path
from uuid import UUID

from opentelemetry.sdk.trace import ReadableSpan

from research_platform.evaluation.phase3_regression import (
    CaseRun,
    RegressionCase,
    load_cases,
    load_corpus,
    run_case_detailed,
)
from research_platform.observability.content import TraceContent
from research_platform.observability.logging_config import JsonFormatter
from research_platform.observability.tracing import (
    ATTR_ANSWER_OUTCOME,
    ATTR_CODE_REVISION,
    ATTR_CONFIGURATION_ID,
    ATTR_LLM_KIND,
    ATTR_LLM_ORDINAL,
    ATTR_LLM_PROMPT_VERSION,
    ATTR_MODE,
    ATTR_RESUME_COUNT,
    ATTR_RETRIEVAL_PROFILE_ID,
    ATTR_RUN_ID,
    ATTR_SNAPSHOT_ID,
    ATTR_STATUS,
    GEN_AI_REQUEST_MODEL,
    LF_INPUT,
    LF_OBSERVATION_TYPE,
    LF_SESSION_ID,
    LF_TRACE_NAME,
    SPAN_RUN,
    capture_spans,
)
from research_platform.runs.contracts import configuration_id
from research_platform.tools.fakes import FakeCorpus
from tests.search_executor_fakes import build_executor, search_request

ROOT = Path(__file__).resolve().parents[1]
CASES_PATH = ROOT / "benchmarks/phase3/regression-cases-v3.json"
QUESTION_MARKER = "zq7731 private question marker"
PASSAGE_TEXT = "retrieval improves ranking with evidence and citations"
SNAPSHOT_ID = UUID("4b11fab3-d4a5-4e7a-a58e-8654accf2c6c")


def _scripted_case() -> tuple[RegressionCase, FakeCorpus]:
    cases = load_cases(CASES_PATH)
    corpus = load_corpus(CASES_PATH)
    case = next(item for item in cases if item.case_id == "route-01-search-path")
    # With the marker question, the scripted searches are not repeats of the first
    # plan's whole-question searches, so all four run.
    case = dataclasses.replace(
        case,
        request=case.request.model_copy(update={"question": QUESTION_MARKER}),
        expect={
            **case.expect,
            "tools": ["search_papers", "search_evidence"] * 2,
            "tool_statuses": {"succeeded": 4, "cached": 0, "rejected": 0},
        },
    )
    return case, corpus


def _run(
    content: TraceContent = TraceContent.IDS,
) -> tuple[CaseRun, tuple[ReadableSpan, ...], tuple[str, ...]]:
    case, corpus = _scripted_case()
    lines: list[str] = []

    class CollectingHandler(logging.Handler):
        def emit(self, record: logging.LogRecord) -> None:
            lines.append(JsonFormatter().format(record))

    handler = CollectingHandler(level=logging.INFO)
    root_logger = logging.getLogger()
    original_level = root_logger.level
    root_logger.setLevel(logging.INFO)
    root_logger.addHandler(handler)
    try:
        with capture_spans(content) as exporter:
            case_run = await_run_case(case, corpus)
            spans = tuple(exporter.get_finished_spans())
    finally:
        root_logger.removeHandler(handler)
        root_logger.setLevel(original_level)
    assert case_run.result.passed, case_run.result.mismatches
    return case_run, spans, tuple(lines)


def await_run_case(case: RegressionCase, corpus: FakeCorpus) -> CaseRun:
    return asyncio.run(run_case_detailed(case, corpus))


def _attributes(span: ReadableSpan) -> dict[str, object]:
    return dict(span.attributes or {})


def test_required_spans_present() -> None:
    _, spans, _ = _run()

    assert {
        "research_run",
        "node.plan",
        "node.execute",
        "node.evaluate",
        "node.answer",
        "tool.search_papers",
        "tool.search_evidence",
        "llm.plan",
        "llm.evaluate",
        "llm.synthesize",
        "synthesize",
        "verify_citations",
        "persist.complete_run",
    } <= {span.name for span in spans}


def test_single_connected_tree() -> None:
    _, spans, _ = _run()
    trace_ids = {span.context.trace_id for span in spans}
    roots = [span for span in spans if span.parent is None]
    span_ids = {span.context.span_id for span in spans}

    assert len(trace_ids) == 1
    assert len(roots) == 1
    assert roots[0].name == "research_run"
    assert all(span.parent is None or span.parent.span_id in span_ids for span in spans)


def test_root_attributes_complete() -> None:
    case_run, spans, _ = _run()
    root = next(span for span in spans if span.name == SPAN_RUN)
    attributes = _attributes(root)

    assert {
        ATTR_RUN_ID,
        ATTR_MODE,
        ATTR_STATUS,
        ATTR_CONFIGURATION_ID,
        ATTR_SNAPSHOT_ID,
        ATTR_RETRIEVAL_PROFILE_ID,
        ATTR_CODE_REVISION,
        ATTR_RESUME_COUNT,
        ATTR_ANSWER_OUTCOME,
        LF_TRACE_NAME,
        LF_SESSION_ID,
    } <= attributes.keys()
    assert attributes[ATTR_RUN_ID] == str(case_run.run_id)


def test_generation_spans_complete() -> None:
    _, spans, _ = _run()
    generation_spans = [span for span in spans if span.name.startswith("llm.")]

    assert generation_spans
    for span in generation_spans:
        attributes = _attributes(span)
        assert attributes[LF_OBSERVATION_TYPE] == "generation"
        assert {
            GEN_AI_REQUEST_MODEL,
            ATTR_LLM_KIND,
            ATTR_LLM_ORDINAL,
            ATTR_LLM_PROMPT_VERSION,
        } <= attributes.keys()


def test_no_text_in_ids_mode() -> None:
    _, spans, _ = _run(TraceContent.IDS)

    for span in spans:
        for value in _attributes(span).values():
            assert "zq7731" not in str(value)
            assert PASSAGE_TEXT not in str(value)


def test_full_mode_captures_prompt_text() -> None:
    _, spans, _ = _run(TraceContent.FULL)
    synthesize = next(span for span in spans if span.name == "llm.synthesize")

    assert PASSAGE_TEXT in str(_attributes(synthesize)[LF_INPUT])


def test_logs_have_run_and_trace_fields() -> None:
    _, spans, lines = _run()
    root = next(span for span in spans if span.name == SPAN_RUN)
    finished = [line for line in lines if '"message": "research_run_finished"' in line]

    assert len(finished) == 1
    payload = json.loads(finished[0])
    assert {
        "run_id",
        "trace_id",
        "mode",
        "status",
        "duration_seconds",
        "tool_calls",
        "model_calls",
    } <= payload.keys()
    assert payload["trace_id"] == format(root.context.trace_id, "032x")


def test_no_text_in_logs() -> None:
    _, _, lines = _run()

    assert all("zq7731" not in line and PASSAGE_TEXT not in line for line in lines)


def test_run_records_match_trace() -> None:
    case_run, spans, _ = _run()
    root = next(span for span in spans if span.name == SPAN_RUN)

    async def inspect_records() -> None:
        calls = await case_run.store.list_llm_calls(case_run.run_id)
        view = await case_run.store.get_run_view(case_run.run_id)
        assert view.provenance is not None
        assert len(calls) == sum(span.name.startswith("llm.") for span in spans)
        assert view.provenance.trace_id == format(root.context.trace_id, "032x")
        loaded = await case_run.store.load_run_configuration(
            view.provenance.configuration_id
        )
        assert configuration_id(loaded) == view.provenance.configuration_id

    asyncio.run(inspect_records())


def test_search_stage_tree() -> None:
    search_stack = build_executor()
    request = search_request(search_stack.profile)
    try:
        with capture_spans() as exporter:
            asyncio.run(
                search_stack.executor.execute(request, request_id="trace-gate-search")
            )
        spans = exporter.get_finished_spans()
    finally:
        search_stack.reranker.close()

    search = next(span for span in spans if span.name == "search")
    children = {
        span.name
        for span in spans
        if span.parent is not None and span.parent.span_id == search.context.span_id
    }
    assert {
        "search.eligibility",
        "search.rerank",
        "search.hydrate",
        "search.select",
    } <= children
