"""Answer a question in three steps: select source lines, write claims, check them.

A small model marks the lines of each passage that help to answer the question. A
larger model writes short claims from the best lines and names the lines behind each
one. Code then drops claims with numbers, names or scope words that their lines do not
have. Every kept claim carries the exact lines it cites (ADR-0036).
"""

from __future__ import annotations

import re
from collections.abc import Awaitable, Callable, Mapping, Sequence
from contextlib import AbstractAsyncContextManager
from dataclasses import dataclass
from typing import Annotated, TypeVar

from pydantic import BaseModel, ConfigDict, Field

from research_platform.agents.evidence import EvidenceRef, EvidenceRegistry
from research_platform.agents.prompts import (
    render_fact,
    select_messages,
    write_messages,
)
from research_platform.agents.verification import content_overlap, failed_checks
from research_platform.llm.contracts import LLMClient, StructuredCall, StructuredResult
from research_platform.llm.types import CallKind
from research_platform.observability.tracing import (
    ATTR_CLAIMS_DRAFTED,
    ATTR_CLAIMS_KEPT,
    ATTR_CLAIMS_REJECTED,
    ATTR_CLAIMS_UNSUPPORTED,
    ATTR_CLAIMS_VERDICTS,
    SPAN_SYNTHESIZE,
    SPAN_VERIFY,
    get_tracer,
    set_id_attribute,
)
from research_platform.runs.contracts import (
    AnswerOutcome,
    ClaimResult,
    ClaimVerdict,
    DraftClaimOutcome,
    EvidenceCitation,
    RunBudgets,
    SupportLabel,
    SynthesisSummary,
)

NO_EVIDENCE_ANSWER = "No evidence was found for this question."
INSUFFICIENT_ANSWER = (
    "No supported claims could be written from the available evidence."
)
WEAK_EVIDENCE_NOTE = (
    "The best lines found match this question only weakly, so the papers searched may "
    "not cover it."
)
# Measured with the Ettin reranker (ADR-0036); another reranker needs its own value.
_WEAK_LINE_SCORE = 8.5
_MAX_FACTS = 24
# A claim is marked when none of its lines holds this share of its content words. About
# half of the marked claims were weak, against 18% of all claims (ADR-0041).
_MIN_LINE_OVERLAP = 0.545
_MIN_SENTENCE_CHARS = 25
_SELECT_OUTPUT_TOKENS = 200
_WRITE_OUTPUT_TOKENS = 1500
# Table rows hold many digits, so a token there is nearer two characters than four.
_FACT_CHARS_PER_TOKEN = 2

T = TypeVar("T", bound=BaseModel)
RankLines = Callable[[str, Sequence[str]], Awaitable[Sequence[float]]]
WriterSlot = Callable[[], AbstractAsyncContextManager[None]]


class SelectedLines(BaseModel):
    """The numbers of one passage's lines that help to answer the question."""

    model_config = ConfigDict(extra="forbid")

    lines: tuple[int, ...] = Field(max_length=3)


class DraftClaim(BaseModel):
    """One written claim and the numbers of the facts it rests on."""

    model_config = ConfigDict(frozen=True, extra="forbid", str_strip_whitespace=True)

    facts: tuple[int, ...] = Field(min_length=1, max_length=5)
    text: Annotated[str, Field(min_length=1, max_length=500)]


class DraftAnswer(BaseModel):
    """The writer's claims, the most direct answer first."""

    model_config = ConfigDict(extra="forbid")

    statements: tuple[DraftClaim, ...] = Field(max_length=6)


class VerifiedAnswer(BaseModel):
    """Answer with claims mapped to registered evidence."""

    model_config = ConfigDict(frozen=True, extra="forbid", str_strip_whitespace=True)

    answer: str
    outcome: AnswerOutcome
    claims: tuple[ClaimResult, ...]
    rejected_claims: int = Field(ge=0)
    unsupported_claims: int = Field(ge=0)
    model_calls: int = Field(ge=0)
    drafts: tuple[DraftClaimOutcome, ...] = ()
    synthesis: SynthesisSummary | None = None


@dataclass(frozen=True)
class Fact:
    """One selected source line with the passage it came from."""

    ref: EvidenceRef
    caption: str
    line: str

    @property
    def source(self) -> str:
        """Everything a claim citing this line may take words and numbers from."""
        return (
            f"({self.ref.title or ''}, {self.ref.publication_year or ''}) "
            f"{self.caption} {self.line}"
        )


async def generate_with_writer(
    call: StructuredCall[T], writer: LLMClient, writer_slot: WriterSlot | None
) -> StructuredResult[T]:
    """Run one call on the larger model, holding its slot on the GPU if there is one."""
    if writer_slot is None:
        return await writer.generate(call)
    async with writer_slot():
        return await writer.generate(call)


async def answer_question(
    llm: LLMClient,
    *,
    question: str,
    registry: EvidenceRegistry,
    texts: Mapping[str, str],
    budgets: RunBudgets,
    thinking: frozenset[CallKind],
    writer: LLMClient | None = None,
    writer_slot: WriterSlot | None = None,
    rank_lines: RankLines | None = None,
) -> VerifiedAnswer:
    """Select lines with ``llm``, write claims with ``writer`` and check them in code.

    ``writer`` defaults to ``llm``. ``writer_slot`` is held while the writer runs, so
    that it can have the GPU to itself. ``rank_lines`` scores the selected lines against
    the question; without it they keep the order of the evidence.
    """
    with get_tracer().start_as_current_span(SPAN_SYNTHESIZE) as span:
        refs = [ref for ref in registry.refs if texts.get(ref.chunk_id, "").strip()]
        if not refs:
            return _insufficient(NO_EVIDENCE_ANSWER, model_calls=0)
        facts, calls = await _select_facts(llm, question, refs, texts, budgets)
        shown, best_score = await _best_facts(question, facts, rank_lines, budgets)
        summary = SynthesisSummary(
            model_declared_insufficient=not facts,
            relevant_handles=_handles(facts),
            packed_handles=tuple(ref.handle for ref in refs),
            drafted=0,
            attempts=1,
            best_line_score=best_score,
            weak_evidence=best_score is not None and best_score < _WEAK_LINE_SCORE,
        )
        if not shown:
            return _insufficient(
                INSUFFICIENT_ANSWER, model_calls=calls, synthesis=summary
            )
        think = CallKind.SYNTHESIZE in thinking
        call = StructuredCall(
            kind=CallKind.SYNTHESIZE,
            messages=write_messages(
                question=question,
                facts=[
                    render_fact(fact.ref, fact.caption, fact.line) for fact in shown
                ],
            ),
            output_model=DraftAnswer,
            think=think,
            max_output_tokens=None if think else _WRITE_OUTPUT_TOKENS,
            max_repair_attempts=budgets.max_model_retries,
        )
        reply = await generate_with_writer(call, writer or llm, writer_slot)
        drafts = reply.value.statements
        span.set_attribute(ATTR_CLAIMS_DRAFTED, len(drafts))
        return _verify(
            drafts,
            shown,
            model_calls=calls + 1,
            synthesis=summary.model_copy(update={"drafted": len(drafts)}),
        )


async def _select_facts(
    llm: LLMClient,
    question: str,
    refs: Sequence[EvidenceRef],
    texts: Mapping[str, str],
    budgets: RunBudgets,
) -> tuple[list[Fact], int]:
    """Ask, passage by passage, which lines answer the question or a part of it."""
    facts: dict[tuple[str | None, str], Fact] = {}
    calls = 0
    for ref in refs:
        text = texts[ref.chunk_id]
        lines = source_lines(text)
        if not lines:
            continue
        caption = table_caption(text)
        reply = await llm.generate(
            StructuredCall(
                kind=CallKind.SELECT,
                messages=select_messages(
                    question=question, title=ref.title, caption=caption, lines=lines
                ),
                output_model=SelectedLines,
                think=False,
                max_output_tokens=_SELECT_OUTPUT_TOKENS,
                max_repair_attempts=budgets.max_model_retries,
                temperature=0.0,
            )
        )
        calls += 1
        for number in reply.value.lines:
            if 1 <= number <= len(lines):
                line = lines[number - 1]
                facts.setdefault((ref.title, line), Fact(ref, caption, line))
    return list(facts.values()), calls


async def _best_facts(
    question: str,
    facts: list[Fact],
    rank_lines: RankLines | None,
    budgets: RunBudgets,
) -> tuple[list[Fact], float | None]:
    """The best-ranked facts within the writer's limits, and the highest score."""
    best_score = None
    if facts and rank_lines is not None:
        scores = await rank_lines(
            question,
            [
                f"{fact.ref.title or ''} {fact.caption[:300]} {fact.line[:900]}"
                for fact in facts
            ],
        )
        order = sorted(range(len(facts)), key=lambda index: -scores[index])
        facts = [facts[index] for index in order]
        best_score = max(scores)
    room = budgets.max_synthesis_tokens * _FACT_CHARS_PER_TOKEN
    shown: list[Fact] = []
    for fact in facts[:_MAX_FACTS]:
        room -= len(render_fact(fact.ref, fact.caption, fact.line))
        if room < 0:
            break
        shown.append(fact)
    return shown, best_score


def _verify(
    drafts: Sequence[DraftClaim],
    shown: Sequence[Fact],
    *,
    model_calls: int,
    synthesis: SynthesisSummary,
) -> VerifiedAnswer:
    """Keep the claims that cite shown facts and stay within them."""
    claims: list[ClaimResult] = []
    outcomes: list[DraftClaimOutcome] = []
    with get_tracer().start_as_current_span(SPAN_VERIFY) as span:
        for ordinal, draft in enumerate(drafts, start=1):
            cited = [
                shown[number - 1]
                for number in dict.fromkeys(draft.facts)
                if 1 <= number <= len(shown)
            ]
            text = clean_claim(draft.text)
            failed = (
                failed_checks(text, " ".join(fact.source for fact in cited))
                if cited
                else ()
            )
            if not cited:
                verdict = ClaimVerdict.UNKNOWN_HANDLE
            elif failed or not text:
                verdict = ClaimVerdict.FAILED_CHECKS
            else:
                verdict = ClaimVerdict.KEPT
            evidence = _citations(cited)
            single = evidence[0] if len(evidence) == 1 else None
            outcomes.append(
                DraftClaimOutcome(
                    ordinal=ordinal,
                    handle=", ".join(citation.handle for citation in evidence),
                    quote="\n".join(citation.quote or "" for citation in evidence),
                    text=text or draft.text,
                    verdict=verdict,
                    failed_checks=failed,
                    chunk_id=single.chunk_id if single else None,
                    paper_id=single.paper_id if single else None,
                )
            )
            if verdict is ClaimVerdict.KEPT:
                claims.append(
                    ClaimResult(
                        claim_id=f"claim-{len(claims) + 1}",
                        text=text,
                        quote=None,
                        evidence=evidence,
                        support=_support(text, cited),
                    )
                )
        verdicts = [outcome.verdict for outcome in outcomes]
        rejected = verdicts.count(ClaimVerdict.UNKNOWN_HANDLE)
        unsupported = verdicts.count(ClaimVerdict.FAILED_CHECKS)
        span.set_attribute(ATTR_CLAIMS_KEPT, len(claims))
        span.set_attribute(ATTR_CLAIMS_REJECTED, rejected)
        span.set_attribute(ATTR_CLAIMS_UNSUPPORTED, unsupported)
        set_id_attribute(
            span, ATTR_CLAIMS_VERDICTS, [verdict.value for verdict in verdicts]
        )
    if not claims:
        outcome = AnswerOutcome.INSUFFICIENT_EVIDENCE
    elif rejected or unsupported or synthesis.weak_evidence:
        outcome = AnswerOutcome.PARTIALLY_SUPPORTED
    else:
        outcome = AnswerOutcome.ANSWERED
    answer = _render(claims)
    if claims and synthesis.weak_evidence:
        answer = f"{WEAK_EVIDENCE_NOTE} {answer}"
    return VerifiedAnswer(
        answer=answer,
        outcome=outcome,
        claims=tuple(claims),
        rejected_claims=rejected,
        unsupported_claims=unsupported,
        model_calls=model_calls,
        drafts=tuple(outcomes),
        synthesis=synthesis,
    )


def _support(text: str, cited: Sequence[Fact]) -> SupportLabel:
    """``partial`` for a claim that no single cited line covers, so readers check it."""
    overlap = max(content_overlap(text, fact.line) for fact in cited)
    return (
        SupportLabel.SUPPORTED if overlap >= _MIN_LINE_OVERLAP else SupportLabel.PARTIAL
    )


def _citations(facts: Sequence[Fact]) -> tuple[EvidenceCitation, ...]:
    """One citation per passage, holding the cited lines and a table's caption."""
    by_handle: dict[str, list[Fact]] = {}
    for fact in facts:
        by_handle.setdefault(fact.ref.handle, []).append(fact)
    return tuple(
        EvidenceCitation(
            handle=handle,
            chunk_id=group[0].ref.chunk_id,
            paper_id=group[0].ref.paper_id,
            quote="\n".join(
                part
                for part in (group[0].caption, *(fact.line for fact in group))
                if part
            ),
        )
        for handle, group in by_handle.items()
    )


def _handles(facts: Sequence[Fact]) -> tuple[str, ...]:
    return tuple(dict.fromkeys(fact.ref.handle for fact in facts))


def _render(claims: Sequence[ClaimResult]) -> str:
    """The kept claims in order, each with its evidence handles."""
    if not claims:
        return INSUFFICIENT_ANSWER
    return " ".join(
        f"{claim.text} [{', '.join(citation.handle for citation in claim.evidence)}]"
        for claim in claims
    )


def _insufficient(
    answer: str, *, model_calls: int, synthesis: SynthesisSummary | None = None
) -> VerifiedAnswer:
    return VerifiedAnswer(
        answer=answer,
        outcome=AnswerOutcome.INSUFFICIENT_EVIDENCE,
        claims=(),
        rejected_claims=0,
        unsupported_claims=0,
        model_calls=model_calls,
        synthesis=synthesis,
    )


# A sentence ends at ., ! or ? before a capital, unless the period ends an abbreviation.
_SENTENCE_END = re.compile(
    r"(?<=[.!?])(?<!al\.)(?<!e\.g\.)(?<!i\.e\.)(?<!Fig\.)(?<!vs\.)(?<!Eq\.)"
    r"\s+(?=[A-Z(\[\"“])"
)
_CAPTION = re.compile(r"Caption:.*")


def source_lines(text: str) -> list[str]:
    """The units a claim can cite: a table's rows with values, or prose sentences."""
    rows = [line.strip() for line in text.splitlines() if line.startswith("Row:")]
    if rows:
        return [row for row in rows if ";" in row]
    sentences = _SENTENCE_END.split(re.sub(r"\s+", " ", text).strip())
    return [line for line in sentences if len(line) >= _MIN_SENTENCE_CHARS]


def table_caption(text: str) -> str:
    match = _CAPTION.search(text)
    return match[0].strip() if match else ""


_NUMBERS = r"\[?\d+\]?(?:\s*(?:,|and)\s*\[?\d+\]?)*"
_LEADING_FACT = re.compile(
    rf"^\s*[Ff]acts?\s*{_NUMBERS}\s+"
    r"(?:states?|shows?|reports?|says?|indicates?|finds?|notes?)\s+(?:that\s+)?"
)
_FACT_MARKER = re.compile(
    rf"\s*\([Ff]acts?\s*{_NUMBERS}\)|\s*\(?\[\d+(?:,\s*\d+)*\]\)?"
)


def clean_claim(text: str) -> str:
    """Remove fact numbers the writer put in the text; readers never see that list."""
    text = _FACT_MARKER.sub("", _LEADING_FACT.sub("", text))
    text = re.sub(r"\s+", " ", text).strip()
    return text[:1].upper() + text[1:]
