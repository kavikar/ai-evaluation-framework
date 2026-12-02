# ADR-0002: Single-process asyncio execution engine

- Status: Accepted
- Date: 2026-12-02

## Context

Evaluation work is I/O-bound (waiting on model APIs). We need concurrency,
timeouts, retries, cancellation and progress tracking. Options:

1. asyncio in one process.
2. Thread pool.
3. Task queue (Celery/RQ/Arq) with workers and a broker (Redis).

## Decision

Use asyncio in one process. Concurrency is a bounded `asyncio.Semaphore`.
Timeouts use `asyncio.wait_for`/`asyncio.timeout` per attempt. Cancellation is
task cancellation plus a persisted `cancelled` status. Database writes are short
and run through `asyncio.to_thread` so the loop is not blocked.

## Consequences

- No broker to run or explain; local and CI use is one command.
- An API process restart loses in-flight runs. Mitigation: per-case
  persistence and `--resume`; runs left `running` are marked `interrupted` on
  startup.
- Horizontal scaling across machines is not supported. The `Runner` takes a
  provider and a repository by interface, so a queue-backed executor can be added
  later without changing evaluators or providers.
- CPU-heavy evaluators (future embeddings, code sandbox) must run in a thread or
  subprocess, not on the event loop.
