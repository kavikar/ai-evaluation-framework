# ADR-0003: Minimal dependency set for Phase 1

- Status: Accepted
- Date: 2026-12-02

## Decision

| Need | Choice | Rejected / deferred | Why |
|---|---|---|---|
| Schemas | Pydantic v2 | dataclasses | Validation + JSON schema + FastAPI integration |
| API | FastAPI | Flask | Typed routes, OpenAPI generated from models |
| HTTP client | httpx | requests, aiohttp | Sync+async, `MockTransport` for tests without extra libs |
| DB | SQLAlchemy 2 + Alembic | raw SQL, SQLModel | One code path for SQLite and Postgres; real migrations |
| Postgres driver | psycopg 3 | asyncpg | Sync driver fits ADR-0002 (`to_thread`) |
| YAML | PyYAML (`safe_load` only) | ruamel | Smaller, sufficient |
| JSON Schema | jsonschema | fastjsonschema | Reference implementation, good errors |
| CLI | argparse (stdlib) | Typer/Click | Zero dependency; subcommands are simple |
| Tests | pytest + anyio plugin | pytest-asyncio | anyio already ships with FastAPI |
| Lint/types | ruff, mypy | flake8, black | One fast tool + type checking |

**Deferred to Phase 2**, with an evaluation then: Promptfoo, DeepEval, Ragas.
They overlap heavily (all offer LLM-judge metrics; Ragas and DeepEval both offer
faithfulness/context metrics). Phase 1 is deterministic only, so none is needed
yet. Plan: wrap at most one of them behind the `Evaluator` interface rather than
let it own the run loop, so results stay in AERE's schema and gates.

**Deferred to Phase 5**: OpenTelemetry. Phase 1 uses structured JSON logging
with run and case IDs, which maps directly onto OTel attributes later.

## Consequences

Runtime dependencies stay at ~8 direct packages. Adding a framework later is an
adapter, not a rewrite.
