# AERE architecture

AERE (AI Evaluation & Reliability Engine) runs versioned test datasets against an
AI system, scores every response with registered evaluators, stores the results,
and turns them into release decisions (quality gates) and regression reports.

This document describes the **current** design (Phase 0 + Phase 1). Later phases
add to it; see [roadmap.md](roadmap.md).

## 1. Context

```mermaid
flowchart LR
    dev[Engineer / CI job] -->|aere CLI| core
    svc[Other services / future UI] -->|REST + API key| api[FastAPI app]
    api --> core
    subgraph core[AERE core library]
        ds[Dataset manager] --> eng[Execution engine]
        eng --> prov[Provider adapters]
        eng --> evals[Evaluator registry]
        eng --> store[(Repository)]
        store --> metrics[Metrics aggregation]
        metrics --> gate[Quality gate]
        metrics --> cmp[Baseline comparison]
        metrics --> rep[Reports: JSON / JUnit / Markdown]
    end
    prov -->|HTTP| sut[System under test:\nLLM API, RAG app, agent]
    prov -.->|no network| mock[Deterministic mock]
    store --> db[(SQLite or PostgreSQL)]
```

Key point: the **CLI and the API are thin shells** over one core library. All
logic lives in `src/aere/` modules that do not import FastAPI or argparse. This
keeps behaviour identical between local use, CI and the service.

## 2. Run lifecycle

```mermaid
sequenceDiagram
    participant U as CLI / API
    participant R as Runner
    participant P as Provider
    participant E as Evaluators
    participant DB as Repository
    U->>DB: resolve dataset version (immutable, content-hashed)
    U->>R: RunConfig (provider, evaluators, concurrency, timeout, retries, seed)
    R->>DB: create run (status=running, config snapshot, secrets redacted)
    loop each case, up to N in parallel
        R->>P: generate(request)  [timeout per attempt]
        alt retryable error (timeout, 429, 5xx, network)
            R->>P: retry with backoff (bounded)
        end
        P-->>R: response or normalized ProviderError
        R->>E: evaluate(case, response)
        E-->>R: per-evaluator results
        R->>DB: persist case result immediately
    end
    R->>DB: finalize run (completed / cancelled / failed) + metrics
    U->>DB: gate / compare / report
```

Per-case persistence gives **partial failure recovery**: if the process dies,
`aere run --resume <run-id>` executes only the cases with no stored result.

## 3. Failure classification

Every case ends in exactly one status. Non-passing cases carry a category, so a
broken network is never reported as a model quality regression.

```mermaid
flowchart TD
    A[Case executed] --> B{Provider call ok?}
    B -- no --> C{Error kind}
    C -- network / DNS / auth / rate limit exhausted / config --> INF[error: infrastructure]
    C -- timeout / HTTP 5xx / malformed response --> APP[error: application]
    B -- yes --> D{All evaluators ran?}
    D -- an evaluator raised --> EV[error: evaluator]
    D -- yes --> F{All passed?}
    F -- yes --> P[passed]
    F -- no --> Q[failed: quality]
```

Rationale and edge cases: [ADR-0004](adr/0004-failure-taxonomy.md).

## 4. Module map

| Module | Responsibility | Depends on |
|---|---|---|
| `aere.domain` | Pydantic models: cases, datasets, run config, results | pydantic |
| `aere.datasets` | Parse JSON/JSONL/YAML/CSV, validate, detect duplicates, content hash | domain |
| `aere.providers` | `Provider` interface + mock, OpenAI-compatible, custom HTTP | domain, httpx |
| `aere.evaluators` | `Evaluator` interface, registry, deterministic evaluators | domain, jsonschema |
| `aere.engine` | Async runner: concurrency, timeouts, retries, rate limit, cancel, resume | providers, evaluators, storage |
| `aere.storage` | SQLAlchemy tables, repository, Alembic migrations | sqlalchemy |
| `aere.metrics` | Aggregation, latency percentiles, cost estimation | domain |
| `aere.gates` | Policy-as-code (YAML) evaluation, exit codes | metrics, compare |
| `aere.compare` | Baseline vs candidate, compatibility checks | metrics |
| `aere.reporting` | JSON, JUnit XML, Markdown | metrics |
| `aere.api` | FastAPI routes, API-key auth, OpenAPI | all above |
| `aere.cli` | `aere` command | all above |
| `aere.security` | Secret redaction, outbound host allowlist | — |

## 5. Data model

```mermaid
erDiagram
    DATASET ||--o{ DATASET_VERSION : has
    DATASET_VERSION ||--o{ TEST_CASE : contains
    DATASET_VERSION ||--o{ RUN : "evaluated by"
    RUN ||--o{ CASE_RESULT : produces
    CASE_RESULT ||--o{ EVALUATOR_RESULT : "scored by"
    RUN ||--o| BASELINE : "approved as"
    AUDIT_EVENT }o--|| DATASET : "records change to"
```

- `dataset_versions.content_hash` is a SHA-256 over the canonical JSON of all
  cases. A version is never modified after creation. Editing a case creates a
  new version (copy-on-write).
- `runs.config_snapshot` stores the full, redacted `RunConfig`, the evaluator
  names and versions, the AERE version and the seed. This is what makes a run
  explainable and repeatable.
- `case_results` store the response text, token counts, latency, attempts,
  status, failure category and the normalized error. Raw response retention can
  be turned off (`AERE_STORE_RAW_OUTPUTS=false`).
- `audit_events` record dataset imports and edits, baseline approvals and run
  cancellations, with the actor.

Schema source of truth: `src/aere/storage/tables.py`; migrations under
`src/aere/storage/migrations/`.

## 6. Deployment shape (Phase 1)

One Python package, one process. The API runs evaluation in background asyncio
tasks inside the same process. There is no queue, no worker fleet and no
Kubernetes. This is a deliberate choice ([ADR-0002](adr/0002-single-process-async-engine.md));
the `Runner` is the seam where a queue-backed executor can be added later.

## 7. What is intentionally not here yet

Semantic and LLM-judge evaluators, RAG metrics, MCP testing, agent workflows,
the code sandbox, OpenTelemetry export and the dashboard are later phases.
The interfaces they plug into (`Provider`, `Evaluator`, `Repository`) exist now.
See [IMPLEMENTATION_STATUS.md](../IMPLEMENTATION_STATUS.md).
