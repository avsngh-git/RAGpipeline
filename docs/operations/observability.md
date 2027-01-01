# Local observability

Related guides: [retention](retention.md), [authentication](authentication.md) and
[evaluation and run diagnosis](evaluation.md).

## Start here: the Activity page

Open **Activity** in the web UI. It needs no setup and no extra container
([ADR-0042](../adr/0042-activity-page.md)). It answers:

- **Is everything working?** The database, search index, search models and language models, memory and GPU
  memory in use, the models Ollama holds, and papers waiting for import. It refreshes every 10 seconds.
- **How did my runs go?** Runs, failures with their reason, and typical times for the last 24 hours, 7 days
  or 30 days.
- **What is slow?** The time each kind of step took in total, typically and at most, and the slowest runs.

Open a run to see **Where the time went** in that run, and under **How this answer was made** each step
with its prompt and output.

Under WSL, memory means WSL's own limit. GPU memory counts every program, and is only shown once the app
uses the GPU. It is often almost full during a run.

The rest of this page is for closer study: an optional Prometheus, and the trace files.

## Start and stop Prometheus

Start the profile from the repository root:

    docker compose -f docker-compose.yml -f docker-compose.observability.yml \
      --profile observability up -d

Stop it and keep its data volume:

    docker compose -f docker-compose.yml -f docker-compose.observability.yml \
      --profile observability stop prometheus

The Prometheus UI is available at <http://127.0.0.1:9090>, on loopback only.

## Trace storage

In the `development` environment, traces are written to `local-reference/traces/*.jsonl`.
`RESEARCH_PLATFORM_TRACE_DIR` sets another folder. `RESEARCH_PLATFORM_TRACE_CONTENT` controls
what they hold:

- none omits trace content;
- ids records identifiers and scores;
- full includes content permitted by the local trace policy.

Errors follow the same levels (changed 2026-10-08):
- **Below full,** a failed span records only an ERROR status, with no description, and
  `error.type` (the exception class).
- **At full,** it also records the message as `research.error.message`.
- **Exception events are never recorded.** OpenTelemetry records them by default, with the
  full message and stack trace. A message can hold prompt, model-output or passage text,
  such as a pydantic error's `input_value`, so before this change that text reached the
  JSONL files at every level.

`get_tracer()` returns a `PrivateTracer` that applies this rule to every span.

## Prometheus queries

Request rate by route:

    sum by (route) (rate(research_http_requests_total[5m]))

p95 active run seconds by mode:

    histogram_quantile(0.95, sum by (le, mode) (rate(research_run_active_seconds_bucket[5m])))

p95 model-call duration by kind:

    histogram_quantile(0.95, sum by (le, kind) (rate(research_llm_call_duration_seconds_bucket[5m])))

Failed or rejected tool calls by tool:

    sum by (tool) (rate(research_tool_calls_total{status=~"failed|rejected"}[5m]))

Ingestion backlog:

    research_ingestion_backlog
