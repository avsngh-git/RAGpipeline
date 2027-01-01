"""PostgreSQL repository for research run lifecycle and results."""

from __future__ import annotations

import json
import math
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Literal, NoReturn, cast
from uuid import UUID

import asyncpg  # type: ignore[import-untyped]

from research_platform.llm.contracts import ChatMessage
from research_platform.llm.types import CallKind
from research_platform.runs.activity import StepTotals
from research_platform.runs.contracts import (
    AnswerOutcome,
    ClaimResult,
    ClaimVerdict,
    DraftClaimOutcome,
    EvidenceCitation,
    FailureCategory,
    PaperSummary,
    ResearchMode,
    ResearchRequest,
    ResearchRunView,
    RunProvenance,
    RunStatus,
    RunSummary,
    RunUsage,
    SupportLabel,
    SynthesisSummary,
    configuration_id,
)
from research_platform.runs.llm_records import (
    LLMCallPayload,
    LLMCallRecord,
    StoredLLMCall,
)


class RunNotFound(LookupError):
    """A requested research run does not exist."""


class InvalidRunTransition(RuntimeError):
    """A run lifecycle operation is invalid for its current status."""


class ConfigurationNotFound(LookupError):
    """No stored effective configuration has the requested ID."""


class ConfigurationMismatch(ValueError):
    """A stored configuration does not hash to its configuration ID."""


@dataclass(frozen=True)
class StoredRun:
    """Persisted request and lifecycle fields for a research run."""

    run_id: UUID
    status: RunStatus
    mode: ResearchMode
    request: ResearchRequest
    snapshot_id: UUID | None
    configuration_id: str | None
    resume_count: int
    active_seconds: float
    created_at: datetime
    started_at: datetime | None
    completed_at: datetime | None
    generation: int | None = None
    pinned_snapshot_id: UUID | None = None
    pinned_generation: int | None = None
    principal: str = "legacy-local"
    ingestion_permitted: bool = True


@dataclass(frozen=True)
class ToolCallRecord:
    """Compact, text-free record of a tool invocation."""

    ordinal: int
    tool_name: str
    arguments: Mapping[str, object]
    status: Literal["succeeded", "failed", "rejected", "cached"]
    result_summary: Mapping[str, object]
    duration_ms: float
    error_category: str | None = None
    recorded_at: datetime | None = field(default=None, compare=False)


@dataclass(frozen=True)
class EvidenceRecord:
    """Passage copied into a run so resumed synthesis uses stable evidence."""

    handle: str
    chunk_id: str
    paper_id: str
    text: str
    metadata: Mapping[str, object]


class RunRepository:
    """Asyncpg persistence adapter for all research run records."""

    def __init__(self, pool: asyncpg.Pool) -> None:
        self._pool = pool

    async def create_run(
        self,
        request: ResearchRequest,
        *,
        generation: int | None = None,
        principal: str = "legacy-local",
        ingestion_permitted: bool = True,
    ) -> UUID:
        """Store a queued run, pinned to ``generation`` when one is served."""
        async with self._pool.acquire() as connection:
            run_id = await connection.fetchval(
                """
                INSERT INTO research_runs
                    (question, status, mode, request, snapshot_id, generation, principal,
                     ingestion_permitted)
                VALUES ($1, 'queued', $2, $3::jsonb, $4, $5, $6, $7)
                RETURNING id
                """,
                request.question,
                request.mode.value,
                _request_json(request),
                request.snapshot_id,
                generation,
                principal,
                ingestion_permitted,
            )
        return cast(UUID, run_id)

    async def get_run(self, run_id: UUID) -> StoredRun:
        """Read the persisted request and lifecycle fields."""
        async with self._pool.acquire() as connection:
            row = await connection.fetchrow(
                """
                SELECT id, status, mode, request, snapshot_id, configuration_id,
                       resume_count, active_seconds, created_at, started_at, completed_at,
                       generation, principal, ingestion_permitted,
                       provenance ->> 'snapshot_id' AS pinned_snapshot_id,
                       (provenance ->> 'generation')::integer AS pinned_generation
                FROM research_runs
                WHERE id = $1
                """,
                run_id,
            )
        if row is None:
            raise RunNotFound(f"run {run_id} was not found")
        return _stored_run(row)

    async def list_principal_runs(
        self,
        principal: str,
        *,
        limit: int,
        before: tuple[datetime, UUID] | None = None,
    ) -> tuple[RunSummary, ...]:
        """List one principal's newest runs using a keyset cursor."""
        if not 1 <= limit <= 101:
            raise ValueError("limit must be between 1 and 101")
        async with self._pool.acquire() as connection:
            rows = await connection.fetch(
                """
                SELECT id, status, mode, request->>'question' AS question, answer_outcome,
                       failure_category, created_at, completed_at, active_seconds
                FROM research_runs
                WHERE principal = $1
                  AND ($2::timestamptz IS NULL OR (created_at, id) < ($2::timestamptz, $3::uuid))
                ORDER BY created_at DESC, id DESC
                LIMIT $4
                """,
                principal,
                before[0] if before is not None else None,
                before[1] if before is not None else None,
                limit,
            )
        return tuple(_run_summary(row) for row in rows)

    async def list_runs_since(
        self, principal: str, since: datetime
    ) -> tuple[RunSummary, ...]:
        """One principal's runs created at or after ``since``, newest first."""
        async with self._pool.acquire() as connection:
            rows = await connection.fetch(
                """
                SELECT id, status, mode, request->>'question' AS question, answer_outcome,
                       failure_category, created_at, completed_at, active_seconds
                FROM research_runs
                WHERE principal = $1 AND created_at >= $2
                ORDER BY created_at DESC, id DESC
                """,
                principal,
                since,
            )
        return tuple(_run_summary(row) for row in rows)

    async def step_totals(
        self, principal: str, since: datetime
    ) -> tuple[StepTotals, ...]:
        """Add up the tool and model calls of the runs ``list_runs_since`` returns."""
        async with self._pool.acquire() as connection:
            rows = await connection.fetch(
                """
                WITH runs AS (
                    SELECT id FROM research_runs
                    WHERE principal = $1 AND created_at >= $2
                ), steps AS (
                    SELECT 'model' AS source, kind AS name, status, duration_ms
                    FROM llm_calls JOIN runs ON runs.id = run_id
                    UNION ALL
                    SELECT 'tool', tool_name, status, coalesce(duration_ms, 0)
                    FROM tool_calls JOIN runs ON runs.id = run_id
                )
                SELECT source, name, count(*) AS calls,
                       count(*) FILTER (WHERE status IN ('failed', 'rejected')) AS failed,
                       sum(duration_ms) / 1000 AS total_seconds,
                       percentile_cont(0.5) WITHIN GROUP (ORDER BY duration_ms) / 1000
                           AS median_seconds,
                       max(duration_ms) / 1000 AS slowest_seconds
                FROM steps
                GROUP BY source, name
                """,
                principal,
                since,
            )
        return tuple(StepTotals.model_validate(dict(row)) for row in rows)

    async def list_runs(
        self, statuses: Sequence[RunStatus], *, limit: int = 100
    ) -> tuple[StoredRun, ...]:
        """List newest runs whose current status is included in ``statuses``."""
        if not 1 <= limit <= 1000:
            raise ValueError("limit must be between 1 and 1000")
        status_values = [status.value for status in statuses]
        if any(not isinstance(status, RunStatus) for status in statuses):
            raise ValueError("statuses must contain RunStatus values")
        async with self._pool.acquire() as connection:
            rows = await connection.fetch(
                """
                SELECT id, status, mode, request, snapshot_id, configuration_id,
                       resume_count, active_seconds, created_at, started_at, completed_at,
                       generation, principal, ingestion_permitted,
                       provenance ->> 'snapshot_id' AS pinned_snapshot_id,
                       (provenance ->> 'generation')::integer AS pinned_generation
                FROM research_runs
                WHERE status = ANY($1::text[])
                ORDER BY created_at DESC, id DESC
                LIMIT $2
                """,
                status_values,
                limit,
            )
        return tuple(_stored_run(row) for row in rows)

    async def count_active_runs(self, principal: str) -> int:
        """Count active runs owned by ``principal``."""
        async with self._pool.acquire() as connection:
            count = await connection.fetchval(
                """SELECT count(*) FROM research_runs
                   WHERE principal = $1
                     AND status IN ('queued', 'running', 'waiting_for_ingestion')""",
                principal,
            )
        return cast(int, count)

    async def mark_running(self, run_id: UUID, *, provenance: RunProvenance) -> None:
        """Start or resume a queued/running run and record effective provenance."""
        async with self._pool.acquire() as connection:
            row = await connection.fetchrow(
                """
                UPDATE research_runs
                SET status = 'running',
                    snapshot_id = CASE WHEN status = 'queued' OR snapshot_id IS NULL
                        THEN $2 ELSE snapshot_id END,
                    configuration_id = $3,
                    generation = CASE WHEN status = 'queued' AND $6::integer IS NOT NULL
                        THEN $6 ELSE generation END,
                    provenance = $4::jsonb || CASE
                        WHEN status <> 'queued' AND provenance IS NOT NULL THEN
                            jsonb_build_object(
                                'uningested_candidates', COALESCE(
                                    provenance -> 'uningested_candidates', '[]'::jsonb),
                                'uningested_similarity_threshold',
                                    provenance -> 'uningested_similarity_threshold')
                        ELSE '{}'::jsonb END,
                    trace_id = $5,
                    started_at = COALESCE(started_at, now()), updated_at = now()
                WHERE id = $1
                  AND status IN ('queued', 'running', 'waiting_for_ingestion')
                RETURNING id
                """,
                run_id,
                provenance.snapshot_id,
                provenance.configuration_id,
                _provenance_json(provenance),
                provenance.trace_id,
                provenance.generation,
            )
            if row is None:
                await _raise_transition(connection, run_id, "mark running")

    async def record_resume(self, run_id: UUID) -> int:
        """Increment and return the resume count for a running run."""
        async with self._pool.acquire() as connection:
            count = await connection.fetchval(
                """
                UPDATE research_runs
                SET resume_count = resume_count + 1, updated_at = now()
                WHERE id = $1 AND status IN ('running', 'waiting_for_ingestion')
                RETURNING resume_count
                """,
                run_id,
            )
            if count is None:
                await _raise_transition(connection, run_id, "record resume")
        return cast(int, count)

    async def add_active_seconds(self, run_id: UUID, seconds: float) -> float:
        """Accumulate active execution time and return the new total."""
        _nonnegative_finite(seconds, "seconds")
        async with self._pool.acquire() as connection:
            total = await connection.fetchval(
                """
                UPDATE research_runs
                SET active_seconds = active_seconds + $2, updated_at = now()
                WHERE id = $1 AND status IN ('running', 'waiting_for_ingestion')
                RETURNING active_seconds
                """,
                run_id,
                seconds,
            )
            if total is None:
                await _raise_transition(connection, run_id, "add active time")
        return cast(float, total)

    async def mark_waiting(self, run_id: UUID) -> None:
        """Move a running run to ``waiting_for_ingestion``; idempotent."""
        await self._transition(
            run_id, "waiting_for_ingestion", ("running", "waiting_for_ingestion")
        )

    async def mark_resumed_from_wait(self, run_id: UUID) -> None:
        """Move a waiting run back to ``running``; idempotent."""
        await self._transition(run_id, "running", ("waiting_for_ingestion", "running"))

    async def switch_generation(
        self,
        run_id: UUID,
        *,
        generation: int,
        snapshot_id: UUID,
        record: ToolCallRecord,
    ) -> None:
        """Move a run to a newer published generation and record the switch."""
        async with self._pool.acquire() as connection:
            async with connection.transaction():
                row = await connection.fetchrow(
                    """
                    UPDATE research_runs
                    SET generation = $2, snapshot_id = $3, updated_at = now()
                    WHERE id = $1
                      AND status IN ('running', 'waiting_for_ingestion')
                    RETURNING id
                    """,
                    run_id,
                    generation,
                    snapshot_id,
                )
                if row is None:
                    await _raise_transition(connection, run_id, "switch generation")
                await _insert_tool_call(connection, run_id, record)

    async def _transition(
        self, run_id: UUID, status: str, allowed: Sequence[str]
    ) -> None:
        async with self._pool.acquire() as connection:
            row = await connection.fetchrow(
                """
                UPDATE research_runs SET status = $2, updated_at = now()
                WHERE id = $1 AND status = ANY($3::text[])
                RETURNING id
                """,
                run_id,
                status,
                list(allowed),
            )
            if row is None:
                await _raise_transition(connection, run_id, f"mark {status}")

    async def append_tool_call(self, run_id: UUID, record: ToolCallRecord) -> None:
        """Insert a tool call once, keyed by its run-local ordinal."""
        async with self._pool.acquire() as connection:
            async with connection.transaction():
                await _insert_tool_call(connection, run_id, record)

    async def list_tool_calls(self, run_id: UUID) -> tuple[ToolCallRecord, ...]:
        """Return a run's tool calls in ordinal order."""
        async with self._pool.acquire() as connection:
            rows = await connection.fetch(
                """
                SELECT ordinal, tool_name, arguments, result, status, duration_ms,
                       error_category, created_at
                FROM tool_calls WHERE run_id = $1 ORDER BY ordinal
                """,
                run_id,
            )
        return tuple(
            ToolCallRecord(
                ordinal=row["ordinal"],
                tool_name=row["tool_name"],
                arguments=_json_mapping(row["arguments"]),
                result_summary=_json_mapping(row["result"]),
                status=row["status"],
                duration_ms=row["duration_ms"],
                error_category=row["error_category"],
                recorded_at=row["created_at"],
            )
            for row in rows
        )

    async def append_llm_call(
        self,
        run_id: UUID,
        record: LLMCallRecord,
        payload: LLMCallPayload | None = None,
    ) -> int:
        """Record one model call with the next ordinal and return the ordinal."""
        async with self._pool.acquire() as connection:
            async with connection.transaction():
                exists = await connection.fetchval(
                    "SELECT 1 FROM research_runs WHERE id = $1 FOR UPDATE", run_id
                )
                if exists is None:
                    raise RunNotFound(f"run {run_id} was not found")
                ordinal = await connection.fetchval(
                    "SELECT COALESCE(max(ordinal), 0) + 1 FROM llm_calls WHERE run_id = $1",
                    run_id,
                )
                await connection.execute(
                    """
                    INSERT INTO llm_calls
                        (run_id, ordinal, kind, status, error_type, model_name, think,
                         options, prompt_version, prompt_fingerprint, attempts,
                         prompt_tokens, output_tokens, thinking_chars, duration_ms,
                         trace_id, span_id)
                    VALUES ($1, $2, $3, $4, $5, $6, $7, $8::jsonb, $9, $10, $11, $12,
                            $13, $14, $15, $16, $17)
                    """,
                    run_id,
                    ordinal,
                    record.kind.value,
                    record.status,
                    record.error_type,
                    record.model_name,
                    record.think,
                    json.dumps(dict(record.options), sort_keys=True, default=str),
                    record.prompt_version,
                    record.prompt_fingerprint,
                    record.attempts,
                    record.prompt_tokens,
                    record.output_tokens,
                    record.thinking_chars,
                    record.duration_ms,
                    record.trace_id,
                    record.span_id,
                )
                if payload is not None:
                    await connection.execute(
                        """
                        INSERT INTO llm_call_payloads
                            (run_id, ordinal, messages, output, thinking, error_preview)
                        VALUES ($1, $2, $3::jsonb, $4, $5, $6)
                        """,
                        run_id,
                        ordinal,
                        _messages_json(payload.messages),
                        payload.output,
                        payload.thinking,
                        payload.error_preview,
                    )
        return int(ordinal)

    async def list_llm_calls(
        self, run_id: UUID, *, include_payloads: bool = False
    ) -> tuple[StoredLLMCall, ...]:
        """Return a run's model calls in ordinal order."""
        payload_columns = (
            "p.messages, p.output, p.thinking, p.error_preview, p.run_id AS payload_run"
            if include_payloads
            else "NULL AS messages, NULL AS output, NULL AS thinking, "
            "NULL AS error_preview, NULL AS payload_run"
        )
        async with self._pool.acquire() as connection:
            rows = await connection.fetch(
                f"""
                SELECT c.*, {payload_columns}
                FROM llm_calls c
                LEFT JOIN llm_call_payloads p
                  ON p.run_id = c.run_id AND p.ordinal = c.ordinal
                WHERE c.run_id = $1
                ORDER BY c.ordinal
                """,
                run_id,
            )
        return tuple(_stored_llm_call(row) for row in rows)

    async def save_evidence(
        self, run_id: UUID, records: Sequence[EvidenceRecord]
    ) -> None:
        """Copy evidence into the run, ignoring replayed writes."""
        if not records:
            return
        async with self._pool.acquire() as connection:
            async with connection.transaction():
                await connection.executemany(
                    """
                    INSERT INTO research_run_evidence
                        (run_id, handle, chunk_id, evidence_kind, paper_id, text, metadata)
                    VALUES ($1, $2, $3, $4, $5, $6, $7::jsonb)
                    ON CONFLICT DO NOTHING
                    """,
                    [
                        (
                            run_id,
                            record.handle,
                            record.chunk_id,
                            "abstract"
                            if record.chunk_id.startswith("abstract:")
                            else "chunk",
                            record.paper_id,
                            record.text,
                            _mapping_json(record.metadata),
                        )
                        for record in records
                    ],
                )
                await connection.execute(
                    "UPDATE research_runs SET updated_at = now() WHERE id = $1",
                    run_id,
                )

    async def load_evidence(
        self, run_id: UUID, handles: Sequence[str] | None = None
    ) -> dict[str, EvidenceRecord]:
        """Load all copied evidence or only the requested run-local handles."""
        if handles is not None and not handles:
            return {}
        async with self._pool.acquire() as connection:
            if handles is None:
                rows = await connection.fetch(
                    """
                    SELECT handle, chunk_id, paper_id, text, metadata
                    FROM research_run_evidence
                    WHERE run_id = $1
                    ORDER BY created_at, handle
                    """,
                    run_id,
                )
            else:
                rows = await connection.fetch(
                    """
                    SELECT handle, chunk_id, paper_id, text, metadata
                    FROM research_run_evidence
                    WHERE run_id = $1 AND handle = ANY($2::text[])
                    ORDER BY created_at, handle
                    """,
                    run_id,
                    list(handles),
                )
        return {
            row["handle"]: EvidenceRecord(
                handle=row["handle"],
                chunk_id=row["chunk_id"],
                paper_id=row["paper_id"],
                text=row["text"],
                metadata=_json_mapping(row["metadata"]),
            )
            for row in rows
        }

    async def complete_run(
        self,
        run_id: UUID,
        *,
        answer: str,
        outcome: AnswerOutcome,
        claims: Sequence[ClaimResult],
        usage: RunUsage,
        drafts: Sequence[DraftClaimOutcome] = (),
        synthesis: SynthesisSummary | None = None,
    ) -> None:
        """Atomically replace claims and drafts and finish a running run."""
        async with self._pool.acquire() as connection:
            async with connection.transaction():
                status = await connection.fetchval(
                    "SELECT status FROM research_runs WHERE id = $1 FOR UPDATE",
                    run_id,
                )
                if status is None:
                    raise RunNotFound(f"run {run_id} was not found")
                if status != RunStatus.RUNNING.value:
                    raise InvalidRunTransition(
                        f"cannot complete run {run_id} from status {status}"
                    )
                await _validate_claim_evidence(connection, run_id, claims)
                await connection.execute("DELETE FROM claims WHERE run_id = $1", run_id)
                for ordinal, claim in enumerate(claims, start=1):
                    claim_id = await connection.fetchval(
                        """
                        INSERT INTO claims (run_id, claim_text, ordinal, support, quote)
                        VALUES ($1, $2, $3, $4, $5)
                        RETURNING id
                        """,
                        run_id,
                        claim.text,
                        ordinal,
                        claim.support.value,
                        claim.quote,
                    )
                    await connection.executemany(
                        """
                        INSERT INTO claim_evidence (claim_id, chunk_id, handle, quote)
                        VALUES ($1, $2, $3, $4)
                        """,
                        [
                            (
                                claim_id,
                                citation.chunk_id,
                                citation.handle,
                                citation.quote,
                            )
                            for citation in claim.evidence
                        ],
                    )
                await connection.execute(
                    "DELETE FROM draft_claims WHERE run_id = $1", run_id
                )
                await connection.executemany(
                    """
                    INSERT INTO draft_claims
                        (run_id, ordinal, handle, quote, claim_text, verdict,
                         failed_checks, chunk_id, paper_id)
                    VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9)
                    """,
                    [
                        (
                            run_id,
                            draft.ordinal,
                            draft.handle,
                            draft.quote,
                            draft.text,
                            draft.verdict.value,
                            list(draft.failed_checks),
                            draft.chunk_id,
                            draft.paper_id,
                        )
                        for draft in drafts
                    ],
                )
                await connection.execute(
                    """
                    UPDATE research_runs
                    SET status = 'completed', answer = $2, answer_outcome = $3,
                        usage = $4::jsonb, error_message = NULL,
                        failure_category = NULL, completed_at = now(), updated_at = now(),
                        synthesis = $5::jsonb
                    WHERE id = $1
                    """,
                    run_id,
                    answer,
                    outcome.value,
                    _usage_json(usage),
                    synthesis.model_dump_json() if synthesis is not None else None,
                )

    async def list_draft_claims(self, run_id: UUID) -> tuple[DraftClaimOutcome, ...]:
        """Return a run's drafted claims and their verdicts in ordinal order."""
        async with self._pool.acquire() as connection:
            rows = await connection.fetch(
                """
                SELECT ordinal, handle, quote, claim_text, verdict, failed_checks,
                       chunk_id, paper_id
                FROM draft_claims WHERE run_id = $1 ORDER BY ordinal
                """,
                run_id,
            )
        return tuple(
            DraftClaimOutcome(
                ordinal=row["ordinal"],
                handle=row["handle"],
                quote=row["quote"],
                text=row["claim_text"],
                verdict=ClaimVerdict(row["verdict"]),
                failed_checks=tuple(row["failed_checks"]),
                chunk_id=row["chunk_id"],
                paper_id=row["paper_id"],
            )
            for row in rows
        )

    async def get_synthesis_summary(self, run_id: UUID) -> SynthesisSummary | None:
        """Return the stored synthesis summary of a completed run, if any."""
        async with self._pool.acquire() as connection:
            value = await connection.fetchval(
                "SELECT synthesis FROM research_runs WHERE id = $1", run_id
            )
        if value is None:
            return None
        return SynthesisSummary.model_validate_json(_json_text(value))

    async def fail_run(
        self,
        run_id: UUID,
        *,
        category: FailureCategory,
        message: str,
        usage: RunUsage,
    ) -> None:
        """Fail a queued or running run with a bounded error message."""
        async with self._pool.acquire() as connection:
            row = await connection.fetchrow(
                """
                UPDATE research_runs
                SET status = 'failed', error_message = $2, failure_category = $3,
                    answer_outcome = NULL, usage = $4::jsonb,
                    completed_at = now(), updated_at = now()
                WHERE id = $1
                  AND status IN ('queued', 'running', 'waiting_for_ingestion')
                RETURNING id
                """,
                run_id,
                _truncate_message(message),
                category.value,
                _usage_json(usage),
            )
            if row is None:
                await _raise_transition(connection, run_id, "fail")

    async def save_uningested_candidates(
        self,
        run_id: UUID,
        candidates: Sequence[PaperSummary],
        *,
        minimum_similarity: float,
    ) -> None:
        """Store the quick-run catalog diagnostic without adding evidence or tool calls."""
        if not math.isfinite(minimum_similarity) or not -1 <= minimum_similarity <= 1:
            raise ValueError("minimum_similarity must be finite and between -1 and 1")
        if len(candidates) > 5:
            raise ValueError("at most five uningested candidates may be stored")
        summaries = json.dumps([paper.model_dump(mode="json") for paper in candidates])
        async with self._pool.acquire() as connection:
            row = await connection.fetchrow(
                """
                UPDATE research_runs
                SET provenance = provenance || jsonb_build_object(
                        'uningested_candidates', $2::jsonb,
                        'uningested_similarity_threshold', $3::double precision),
                    updated_at = now()
                WHERE id = $1 AND status = 'running' AND provenance IS NOT NULL
                RETURNING id
                """,
                run_id,
                summaries,
                minimum_similarity,
            )
            if row is None:
                await _raise_transition(
                    connection, run_id, "save uningested candidates"
                )

    async def get_run_view(self, run_id: UUID) -> ResearchRunView:
        """Build the public run response from its authoritative records."""
        async with self._pool.acquire() as connection:
            run_row = await connection.fetchrow(
                """
                SELECT id, question, status, mode, answer, answer_outcome,
                       failure_category, error_message, provenance, usage,
                       created_at, completed_at, generation
                FROM research_runs
                WHERE id = $1
                """,
                run_id,
            )
            if run_row is None:
                raise RunNotFound(f"run {run_id} was not found")
            claim_rows = await connection.fetch(
                """
                SELECT claim.ordinal, claim.claim_text, claim.support, claim.quote,
                       evidence.handle, evidence.chunk_id, evidence.paper_id,
                       evidence.metadata, mapping.quote AS cited_lines
                FROM claims AS claim
                LEFT JOIN claim_evidence AS mapping ON mapping.claim_id = claim.id
                LEFT JOIN research_run_evidence AS evidence
                  ON evidence.run_id = claim.run_id
                 AND evidence.handle = mapping.handle
                 AND evidence.chunk_id = mapping.chunk_id
                WHERE claim.run_id = $1
                ORDER BY claim.ordinal,
                         substring(mapping.handle FROM 2)::integer NULLS LAST
                """,
                run_id,
            )

        claims_by_ordinal: dict[int, dict[str, object]] = {}
        papers: dict[str, PaperSummary] = {}
        for row in claim_rows:
            ordinal = row["ordinal"]
            grouped = claims_by_ordinal.setdefault(
                ordinal,
                {
                    "text": row["claim_text"],
                    "quote": row["quote"],
                    "support": row["support"],
                    "evidence": [],
                },
            )
            if row["handle"] is None:
                continue
            citations = grouped["evidence"]
            assert isinstance(citations, list)
            citation = EvidenceCitation(
                handle=row["handle"],
                chunk_id=row["chunk_id"],
                paper_id=row["paper_id"],
                quote=row["cited_lines"],
            )
            citations.append(citation)
            metadata = _json_mapping(row["metadata"])
            paper_id = row["paper_id"]
            papers.setdefault(
                paper_id,
                PaperSummary(
                    paper_id=paper_id,
                    title=_optional_string(metadata.get("title")),
                    publication_year=_optional_int(metadata.get("publication_year")),
                ),
            )

        claims = tuple(
            ClaimResult(
                claim_id=f"claim-{ordinal}",
                text=str(values["text"]),
                quote=_optional_string(values["quote"]),
                evidence=tuple(values["evidence"]),  # type: ignore[arg-type]
                support=SupportLabel(str(values["support"])),
            )
            for ordinal, values in sorted(claims_by_ordinal.items())
        )
        provenance = _provenance_from_json(run_row["provenance"])
        return ResearchRunView(
            run_id=run_row["id"],
            status=RunStatus(run_row["status"]),
            mode=ResearchMode(run_row["mode"]),
            question=run_row["question"],
            answer=run_row["answer"],
            answer_outcome=(
                AnswerOutcome(run_row["answer_outcome"])
                if run_row["answer_outcome"] is not None
                else None
            ),
            claims=claims,
            papers=tuple(papers.values()),
            uningested_candidates=provenance.uningested_candidates
            if provenance
            else (),
            failure_category=(
                FailureCategory(run_row["failure_category"])
                if run_row["failure_category"] is not None
                else None
            ),
            error_message=run_row["error_message"],
            provenance=provenance,
            generation=run_row["generation"],
            usage=_usage_from_json(run_row["usage"]),
            created_at=run_row["created_at"],
            completed_at=run_row["completed_at"],
        )

    async def save_run_configuration(
        self,
        configuration_id: str,
        configuration: Mapping[str, object],
        *,
        provenance_version: int,
    ) -> None:
        """Store an effective configuration once under its content hash."""
        _check_configuration_id(configuration_id, configuration)
        async with self._pool.acquire() as connection:
            await connection.execute(
                """
                INSERT INTO run_configurations
                    (configuration_id, provenance_version, configuration)
                VALUES ($1, $2, $3::jsonb)
                ON CONFLICT (configuration_id) DO NOTHING
                """,
                configuration_id,
                provenance_version,
                _configuration_json(configuration),
            )
            stored = await connection.fetchval(
                "SELECT configuration FROM run_configurations WHERE configuration_id = $1",
                configuration_id,
            )
        if _configuration_hash(_json_mapping(stored)) != configuration_id:
            raise ConfigurationMismatch(configuration_id)

    async def load_run_configuration(self, configuration_id: str) -> dict[str, object]:
        """Return the stored effective configuration with this ID."""
        async with self._pool.acquire() as connection:
            stored = await connection.fetchval(
                "SELECT configuration FROM run_configurations WHERE configuration_id = $1",
                configuration_id,
            )
        if stored is None:
            raise ConfigurationNotFound(configuration_id)
        return _json_mapping(stored)

    async def prune(self, *, older_than: timedelta) -> tuple[UUID, ...]:
        """Delete old terminal runs and return the removed IDs."""
        if older_than <= timedelta(0):
            raise ValueError("older_than must be positive")
        async with self._pool.acquire() as connection:
            rows = await connection.fetch(
                """
                DELETE FROM research_runs
                WHERE status IN ('completed', 'failed')
                  AND completed_at < now() - $1::interval
                RETURNING id
                """,
                older_than,
            )
        return tuple(row["id"] for row in rows)


async def _insert_tool_call(
    connection: asyncpg.Connection, run_id: UUID, record: ToolCallRecord
) -> None:
    if record.ordinal < 0:
        raise ValueError("ordinal must be non-negative")
    if not record.tool_name.strip():
        raise ValueError("tool_name must be non-empty")
    _nonnegative_finite(record.duration_ms, "duration_ms")
    await connection.execute(
        """
        INSERT INTO tool_calls
            (run_id, ordinal, tool_name, arguments, result, status,
             duration_ms, error_category)
        VALUES ($1, $2, $3, $4::jsonb, $5::jsonb, $6, $7, $8)
        ON CONFLICT (run_id, ordinal) DO NOTHING
        """,
        run_id,
        record.ordinal,
        record.tool_name,
        _mapping_json(record.arguments),
        _mapping_json(record.result_summary),
        record.status,
        record.duration_ms,
        record.error_category,
    )
    await connection.execute(
        "UPDATE research_runs SET updated_at = now() WHERE id = $1", run_id
    )


async def _raise_transition(
    connection: asyncpg.Connection, run_id: UUID, operation: str
) -> NoReturn:
    status = await connection.fetchval(
        "SELECT status FROM research_runs WHERE id = $1", run_id
    )
    if status is None:
        raise RunNotFound(f"run {run_id} was not found")
    raise InvalidRunTransition(f"cannot {operation} run {run_id} from status {status}")


async def _validate_claim_evidence(
    connection: asyncpg.Connection, run_id: UUID, claims: Sequence[ClaimResult]
) -> None:
    requested: dict[str, tuple[str, str]] = {}
    for claim in claims:
        for citation in claim.evidence:
            identity = (citation.chunk_id, citation.paper_id)
            previous = requested.setdefault(citation.handle, identity)
            if previous != identity:
                raise ValueError(
                    "one evidence handle cannot identify multiple passages"
                )
    if not requested:
        return
    rows = await connection.fetch(
        """
        SELECT handle, chunk_id, paper_id
        FROM research_run_evidence
        WHERE run_id = $1 AND handle = ANY($2::text[])
        """,
        run_id,
        list(requested),
    )
    stored = {row["handle"]: (row["chunk_id"], row["paper_id"]) for row in rows}
    if stored != requested:
        raise ValueError("claim evidence must match evidence stored for this run")


def _run_summary(row: asyncpg.Record) -> RunSummary:
    return RunSummary(
        run_id=row["id"],
        status=RunStatus(row["status"]),
        mode=ResearchMode(row["mode"]),
        question=row["question"],
        answer_outcome=(
            AnswerOutcome(row["answer_outcome"])
            if row["answer_outcome"] is not None
            else None
        ),
        failure_category=(
            FailureCategory(row["failure_category"])
            if row["failure_category"] is not None
            else None
        ),
        created_at=row["created_at"],
        completed_at=row["completed_at"],
        active_seconds=row["active_seconds"],
    )


def _stored_run(row: asyncpg.Record) -> StoredRun:
    request = _request_from_json(row["request"])
    return StoredRun(
        run_id=row["id"],
        status=RunStatus(row["status"]),
        mode=ResearchMode(row["mode"]),
        request=request,
        snapshot_id=row["snapshot_id"],
        configuration_id=row["configuration_id"],
        resume_count=row["resume_count"],
        active_seconds=row["active_seconds"],
        created_at=row["created_at"],
        started_at=row["started_at"],
        completed_at=row["completed_at"],
        generation=row["generation"],
        principal=row["principal"],
        ingestion_permitted=row["ingestion_permitted"],
        pinned_snapshot_id=(
            UUID(row["pinned_snapshot_id"]) if row["pinned_snapshot_id"] else None
        ),
        pinned_generation=row["pinned_generation"],
    )


def _request_json(request: ResearchRequest) -> str:
    return request.model_dump_json()


def _request_from_json(value: object) -> ResearchRequest:
    return ResearchRequest.model_validate_json(_json_text(value))


def _usage_json(usage: RunUsage) -> str:
    return usage.model_dump_json()


def _usage_from_json(value: object) -> RunUsage:
    return RunUsage.model_validate_json(_json_text(value))


def _provenance_json(provenance: RunProvenance) -> str:
    return provenance.model_dump_json()


def _provenance_from_json(value: object) -> RunProvenance | None:
    if value is None:
        return None
    return RunProvenance.model_validate_json(_json_text(value))


def _mapping_json(value: Mapping[str, object]) -> str:
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"))


def _json_text(value: object) -> str:
    if isinstance(value, str):
        return value
    return json.dumps(value, ensure_ascii=False)


def _json_mapping(value: object) -> dict[str, object]:
    if isinstance(value, str):
        value = json.loads(value)
    if not isinstance(value, Mapping):
        raise ValueError("stored JSON value must be an object")
    return dict(value)


def _messages_json(messages: Sequence[ChatMessage]) -> str:
    return json.dumps(
        [{"role": message.role, "content": message.content} for message in messages],
        ensure_ascii=False,
    )


def _messages_from_json(value: object) -> tuple[ChatMessage, ...]:
    if isinstance(value, str):
        value = json.loads(value)
    if not isinstance(value, list):
        raise ValueError("stored messages must be a list")
    messages: list[ChatMessage] = []
    for item in value:
        if not isinstance(item, Mapping):
            raise ValueError("stored message must be an object")
        role = item.get("role")
        content = item.get("content")
        if role not in ("system", "user", "assistant") or not isinstance(content, str):
            raise ValueError("stored message has an invalid role or content")
        messages.append(ChatMessage(role, content))
    return tuple(messages)


def _stored_llm_call(row: asyncpg.Record) -> StoredLLMCall:
    record = LLMCallRecord(
        kind=CallKind(row["kind"]),
        status=row["status"],
        model_name=row["model_name"],
        think=row["think"],
        attempts=row["attempts"],
        duration_ms=row["duration_ms"],
        options=_json_mapping(row["options"]),
        prompt_version=row["prompt_version"],
        prompt_fingerprint=row["prompt_fingerprint"],
        prompt_tokens=row["prompt_tokens"],
        output_tokens=row["output_tokens"],
        thinking_chars=row["thinking_chars"],
        error_type=row["error_type"],
        trace_id=row["trace_id"],
        span_id=row["span_id"],
    )
    payload = (
        LLMCallPayload(
            messages=_messages_from_json(row["messages"]),
            output=row["output"],
            thinking=row["thinking"],
            error_preview=row["error_preview"],
        )
        if row["payload_run"] is not None
        else None
    )
    return StoredLLMCall(
        ordinal=row["ordinal"],
        record=record,
        payload=payload,
        recorded_at=row["created_at"],
    )


def _configuration_hash(configuration: Mapping[str, object]) -> str:
    return configuration_id(configuration)


def _check_configuration_id(expected: str, configuration: Mapping[str, object]) -> None:
    if _configuration_hash(configuration) != expected:
        raise ValueError("configuration_id does not match the configuration")


def _configuration_json(configuration: Mapping[str, object]) -> str:
    return json.dumps(configuration, sort_keys=True, default=str)


def _truncate_message(message: str) -> str:
    return message[:500]


def _nonnegative_finite(value: float, name: str) -> None:
    if not math.isfinite(value) or value < 0:
        raise ValueError(f"{name} must be finite and non-negative")


def _optional_string(value: object) -> str | None:
    return value if isinstance(value, str) else None


def _optional_int(value: object) -> int | None:
    return value if isinstance(value, int) and not isinstance(value, bool) else None
