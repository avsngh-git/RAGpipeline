"""Structured JSON logging configuration."""

import json
import logging
import re
import traceback
from datetime import datetime, timezone
from typing import Any

from opentelemetry import trace

from .request_context import get_request_id, get_run_id

# httpx logs the address of every request, and some hold the OpenAlex key.
_API_KEY = re.compile(r"(api_key=)[^&\s\"']+")


class JsonFormatter(logging.Formatter):
    """Format selected safe log fields as one JSON object per line."""

    def format(self, record: logging.LogRecord) -> str:
        payload: dict[str, Any] = {
            "timestamp": datetime.now(timezone.utc).isoformat(),
            "level": record.levelname,
            "logger": record.name,
            "message": _API_KEY.sub(r"\1[removed]", record.getMessage()),
        }

        request_id = get_request_id() or getattr(record, "request_id", None)
        if request_id is not None:
            payload["request_id"] = request_id

        run_id = getattr(record, "run_id", None) or get_run_id()
        if run_id is not None:
            payload["run_id"] = str(run_id)

        span_context = trace.get_current_span().get_span_context()
        if span_context.is_valid:
            payload["trace_id"] = format(span_context.trace_id, "032x")
            payload["span_id"] = format(span_context.span_id, "016x")

        safe_fields = (
            "http_method",
            "path",
            "status_code",
            "duration_ms",
            "snapshot_id",
            "retrieval_profile_id",
            "effective_configuration_id",
            "requested_mode",
            "effective_mode",
            "operation",
            "eligible_count",
            "candidate_counts",
            "returned_count",
            "retrieval_duration_ms",
            "total_duration_ms",
            "fallback",
            "failure_category",
            "failure_stage",
            "failure_type",
            "dedup_omission_count",
            "truncated",
            "omitted_count",
            "event",
            "mode",
            "status",
            "duration_seconds",
            "active_seconds",
            "tool_calls",
            "model_calls",
            "plan_rounds",
            "resumes",
            "rejected_claims",
            "unsupported_claims",
            "kind",
            "format",
            "attempts",
            "prompt_tokens",
            "output_tokens",
            "think",
            "error_type",
            "error_category",
            "tool",
            "ordinal",
            "configuration_id",
            "generation",
            "paper_id",
            "reason",
            "worker_id",
            "ingestion_request_id",
            "principal",
            "route_class",
            "retry_after_seconds",
        )
        for field_name in safe_fields:
            if hasattr(record, field_name):
                payload[field_name] = getattr(record, field_name)

        if record.exc_info is not None:
            exception_type, _, exception_traceback = record.exc_info
            payload["exception"] = {
                "type": exception_type.__name__ if exception_type else "Exception",
                "frames": [
                    {
                        "file": frame.filename.rsplit("/", maxsplit=1)[-1],
                        "line": frame.lineno,
                        "function": frame.name,
                    }
                    for frame in traceback.extract_tb(exception_traceback, limit=12)
                ],
            }

        return json.dumps(payload, sort_keys=True)


def configure_logging(log_level: str = "INFO") -> None:
    """Configure one reusable JSON handler on the process root logger."""

    root_logger = logging.getLogger()
    root_logger.setLevel(log_level.upper())

    handler = next(
        (
            candidate
            for candidate in root_logger.handlers
            if candidate.get_name() == "research_platform_json"
        ),
        None,
    )
    if handler is None:
        handler = logging.StreamHandler()
        handler.set_name("research_platform_json")
        root_logger.addHandler(handler)

    handler.setFormatter(JsonFormatter())
