# Implementation status

Last updated: 2026-12-02 · Done: **Phase 0 + Phase 1**. In progress: **Phase 2** (first increment: DeepEval judge + RAG metrics, Promptfoo bridge).

Legend: ✅ done and tested · 🟡 partial (limits stated) · ⬜ not started · 🔎 implemented but not yet verified in its real environment

## Test evidence

Evidence from the development container (Python 3.13, PostgreSQL 16, Promptfoo 0.126.0, DeepEval 4.3.7):

| Check | Result |
|---|---|
| `pytest` (SQLite + PostgreSQL + real Promptfoo round trip) | 169 passed, 1 skipped (opt-in live provider test) |
| Line coverage (`pytest --cov=aere`) | 93% (3,246 statements) |
| `ruff check` / `ruff format --check` / `mypy --strict` | clean (57 source files) |
| Judge example (`payments-rag` with mock judge) | completed; 12 judge calls = pre-run estimate |
| GitHub Actions on `main` after PR #1 | all 6 jobs green (lint, tests 3.12/3.13, pip-audit, Docker build + smoke test, demo gate) |

Not verified: a live paid judge or provider (needs a key and your approval), the GitLab example,
and the new `promptfoo-bridge` CI job (runs on the next PR).

## Requirement matrix (by spec section)

| § | Requirement | Status | Notes |
|---|---|---|---|
| 2 | Repository discovery | ✅ | Repo was empty; no PLATE found. Owner chose greenfield ([ADR-0001](docs/adr/0001-greenfield-standalone-platform.md)) |
| 2 | Plan, architecture, ADRs, assumptions | ✅ | [architecture](docs/architecture.md), 6 ADRs, [roadmap](docs/roadmap.md) |
| 3 | Modular, adapter-based architecture | ✅ | Provider, Evaluator, Repository interfaces |
| 3 | Minimal dependency set | ✅ | 8 runtime deps ([ADR-0003](docs/adr/0003-dependency-selection.md)); Promptfoo/DeepEval/Ragas deferred |
| 4 | Single + batch execution, async, parallel | ✅ | `Runner.run`, semaphore concurrency |
| 4 | Timeouts, bounded retries, rate-limit handling | ✅ | per-attempt timeout, exponential backoff + jitter, `Retry-After`, rps limiter |
| 4 | Cancellation, partial failure recovery | ✅ | cancel event; per-case persistence; `--resume`; interrupted runs detected on startup |
| 4 | Reproducible config, unique run IDs, metadata | ✅ | redacted config snapshot, evaluator versions, seed, case IDs, labels |
| 4 | Failure categorisation | ✅ | [ADR-0004](docs/adr/0004-failure-taxonomy.md) |
| 4 | Scheduled execution | 🟡 | via CI schedule (`scheduled-eval.yml`); no in-app scheduler |
| 4 | Progress tracking | ✅ | CLI progress lines; API `completed_cases` |
| 4 | Experiment tracking | 🟡 | run labels (prompt version, git SHA) + run history; no experiment entity yet |
| 5 | Mock, OpenAI-compatible, custom HTTP adapters | ✅ | Ollama through `/v1` is 🔎: protocol tested over a local socket, never against a real Ollama ([VERIFICATION.md](docs/VERIFICATION.md), `scripts/verify-ollama.sh`) |
| 5 | Anthropic, Gemini native adapters | ⬜ | Phase 2+ (OpenAI-compatible gateways work today) |
| 5 | RAG, MCP, agent adapters | ⬜ | Phases 2–3 (HTTP adapter covers simple RAG endpoints) |
| 5 | Token accounting, latency, error normalisation, capabilities | ✅ | |
| 5 | Live provider configurable | 🔎 | adapter tested with mocked HTTP; `tests/test_live.py` is opt-in and was not run |
| 6 | JSON/JSONL/YAML/CSV import, validation, duplicates, export | ✅ | |
| 6 | Immutable versions, provenance, review status | ✅ | [ADR-0005](docs/adr/0005-dataset-versioning.md) |
| 6 | Expected facts, forbidden, schemas, tools, multi-turn, severity | ✅ | |
| 6 | Manual case editing | ✅ | API `PUT/DELETE /v1/datasets/{name}/cases/{id}` (new version per edit) |
| 6 | Synthetic generation with human approval | 🟡 | approval workflow fields + warnings exist; generator not built |
| 6 | Expected citations, workflow outcomes | ⬜ | Phases 2–3 |
| 7 | Deterministic evaluators + registry + docs | ✅ | 9 evaluators, pass/fail fixtures each, [metrics.md](docs/metrics.md) |
| 7 | Model-assisted evaluators | ✅ | `llm_rubric`, `faithfulness`, `answer_relevancy` via DeepEval behind AERE's judge ([ADR-0007](docs/adr/0007-deepeval-and-promptfoo.md)) |
| 7 | Semantic similarity, human-reviewed evaluators | ⬜ | next Phase 2 increment |
| 7 | RAG metrics | 🟡 | generation side (faithfulness, relevancy) done; retrieval precision/recall@k and citation grounding ⬜ |
| 7 | Operational metrics (latency percentiles, error/retry rates, tokens, cost) | ✅ | stability across repeats ⬜ |
| 7 | Evaluator-quality metrics (agreement, FP/FN) | ⬜ | Phase 2, needs labelled data |
| 8 | LLM-as-a-judge | 🟡 | rubrics, structured output, untrusted wrapping, repeats + disagreement flag, judge fingerprint, cost guard ✅; pairwise/position swap, human escalation queue, calibration set ⬜ |
| 9 | MCP testing | ⬜ | Phase 3 |
| 10 | Agent evaluation | 🟡 | tool-call required/forbidden/order checks only |
| — | Classification evaluation (`label_match`, precision/recall/F1, confusion matrix, gate metrics) | ✅ | mock-tested; first use: [failure-triage example](examples/failure-triage/README.md). Not in regression comparisons yet |
| 11 | Security evaluation | 🟡 | demo cases for injection, leakage, unauthorised access; no adversarial suite or findings model yet |
| 12 | Generated-code sandbox | ⬜ | Phase 4; no code is executed today |
| 13 | Performance/resilience testing | 🟡 | mock fault injection (latency, errors, 429s); no load profiles |
| 14 | Baselines, comparison, per-case changes, invalid-comparison guard | ✅ | |
| 14 | Uncertainty reporting | 🟡 | Wilson intervals + small-sample warnings; no repeated-run analysis |
| 15 | Gates as code, thresholds, regression rules, exit codes | ✅ | [quality-gates.md](docs/quality-gates.md) |
| 15 | JUnit XML, JSON, Markdown reports | ✅ | |
| 15 | GitHub Actions | ✅ | green on `main`; `promptfoo-bridge` job added in this increment |
| 15 | GitLab CI | 🔎 | example only (`ci/gitlab-ci.example.yml`), not executed |
| 16 | Dashboard | ⬜ | deferred by owner decision; API is the contract |
| 17 | REST API + OpenAPI | ✅ | 18 paths, [api.md](docs/api.md), [openapi.json](docs/openapi.json) |
| 17 | CLI | ✅ | [cli.md](docs/cli.md) |
| 18 | Structured logging with run/case IDs | ✅ | JSON logs, redacted |
| 18 | Metrics/tracing export (OpenTelemetry) | ⬜ | Phase 5 |
| 18 | Audit records | ✅ | dataset versions, baseline approvals, cancellations |
| 18 | Configurable raw output retention | ✅ | `AERE_STORE_RAW_OUTPUTS=false` |
| 19 | Authn/authz | 🟡 | API keys with roles ([ADR-0006](docs/adr/0006-auth-and-outbound-network.md)); no OIDC, no per-dataset ACL |
| 19 | SSRF, path traversal, injection, secret handling | ✅ | allowlist, no server paths via API, ORM only, redaction; tests cover each |
| 19 | Dependency scanning | ✅ | `pip-audit` green; now includes the DeepEval extra |
| 19 | Data retention/deletion docs | 🟡 | retention switch documented; no deletion API |
| 20 | Reference payments application | 🟡 | synthetic dataset + good/regressed mock scripts; the real app (RAG + MCP tools) is Phase 6 |
| 21 | Unit, API, integration, DB, contract, adapter, security, E2E, concurrency, cancellation, recovery tests | ✅ | MCP protocol tests ⬜ |
| — | Docker / Compose | ✅ | image built and smoke-tested in CI (non-root uid 10001); compose not run |
| 14 | Prompt regression across variants | ✅ | Promptfoo bridge: one AERE run per prompt variant ([docs/promptfoo.md](docs/promptfoo.md)) |

## Assumptions

- AERE is standalone; integration into a host platform goes through the REST API and the auth dependency.
- Timeouts and non-auth 4xx count as application failures (ADR-0004); teams may disagree.
- The demo's example gate thresholds are illustrative only.

## Known limitations and technical debt

- Runs execute inside the API process; a restart interrupts them (resumable). No horizontal scaling.
- Static API keys; no rotation, expiry or tenant isolation.
- Each dataset edit stores a full copy.
- The `refusal` evaluator is an English phrase heuristic.
- `contains_all` cannot see negation ("do not use X" contains "X").
- Hostname allowlist does not stop DNS rebinding; use an egress firewall in production.
- Judge scores are unvalidated until the human calibration set exists; gate on them only with `level: warn`.
- Promptfoo sends one residual "telemetry disabled" event per run even when opted out (docs/promptfoo.md).
- DeepEval writes a `.deepeval/` folder in the working directory.
- No independent security review has been done. Do not call this enterprise-grade.

## Blockers / decisions needed from the owner

1. **Live judge model**: which provider/model to use as judge (ideally a different model family from the
   system under test), with an API key as a GitHub secret and a spending limit.
2. **Calibration labels**: someone has to label ~50–100 responses by hand; that work cannot be generated.
3. **Dashboard technology** (deferred).

Resolved: licence (MIT), Phase 2 tools (DeepEval + Promptfoo, ADR-0007).

## Next increments

See [docs/roadmap.md](docs/roadmap.md). Recommended order: human review queue + calibration set
(turns judge scores from opinions into measured instruments), then retrieval metrics, then the
Phase 3 MCP harness.
