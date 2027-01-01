---
status: proposed
date: 2027-01-01
---

# Show observability inside the app

Changes [ADR-0034](0034-phase6-product-ui.md), which left system metrics out of the UI, and follows
[ADR-0040](0040-remove-langfuse-and-reproduce.md), which removed Langfuse.

## Context

- Langfuse never fitted. It ran six containers next to PostgreSQL, Qdrant, the app and two language models,
  which share 8 GiB in WSL. Its own guide asks for a
  [machine with 16 GiB](https://langfuse.com/self-hosting/deployment/docker-compose).
- PostgreSQL already stores every run with each tool call and model call: what it was, how long it took,
  whether it failed and, in development, its text. What was missing was a way to see this across runs.
- The owner asked on 2027-01-01 for observability that is easy to use within this memory.

## Decision

- Add an **Activity** page to the web UI. It shows what works now, memory and GPU use, loaded models and
  waiting imports, then the runs of the last day, week or month: how many, how long, what failed and which
  steps took the time.
- Add **Where the time went** to the run page: one line for each step, placed in time.
- Read it all from the run records, through `GET /v1/activity` and `GET /v1/status`. Add no service,
  dependency, table or background job, and nothing that someone must switch on.
- Read GPU memory through PyTorch, and only when the app already uses the GPU. Never start `nvidia-smi`.

## Alternatives set aside

- **Arize Phoenix:** lighter than Langfuse, and it can run as one container. But it would still hold
  memory all the time, and would store a second copy of what the run records have.
- **Prometheus with Grafana:** two more services, made for many servers. Prometheus stays optional.

## Consequences

- It works for runs made before this change too, because their records exist.
- Memory use is only shown for this moment. No history of it is kept.
- The page shows a key's own runs, like the Runs page. Searches made outside a run are not in it.
