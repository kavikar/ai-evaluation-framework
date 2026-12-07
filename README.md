# AERE — AI Evaluation & Reliability Engine

AERE runs **versioned test datasets** against an AI system (an LLM API, a RAG endpoint, an
agent, any HTTP AI app), scores every response with **documented evaluators**, stores the
results, and turns them into **release decisions**: quality gates with stable exit codes,
baseline regression reports, and JUnit/JSON/Markdown output for CI.

> **Status: Phase 1 done, Phase 2 in progress.** The evaluation core, CLI, REST API, storage
> and CI gates are implemented and tested. Phase 2 adds LLM-as-a-judge and RAG metrics
> (DeepEval, behind AERE's judge) and prompt comparison (Promptfoo bridge). The human review
> queue and calibration set, MCP and agent testing, the code sandbox, OpenTelemetry and the
> dashboard are **not built yet**. See [IMPLEMENTATION_STATUS.md](IMPLEMENTATION_STATUS.md).

```mermaid
flowchart LR
    D[Dataset file] -->|import + validate| V[(Versioned dataset)]
    V --> R[Runner: concurrency, timeouts, retries, cancel, resume]
    P[Provider: mock / OpenAI-compatible / HTTP] <--> R
    R --> E[Evaluators] --> S[(Results DB)]
    S --> G{Quality gate}
    B[(Approved baseline)] --> G
    G -->|0 PASS / 1 FAIL / 3 ERROR| CI[CI job]
    S --> Rep[JUnit / JSON / Markdown]
```

## Quick start (no API keys, about 2 minutes)

```bash
python -m venv .venv && . .venv/bin/activate
pip install -e ".[dev]"

aere dataset import examples/payments/dataset.yaml
aere run --dataset payments-assistant --mock-script examples/payments/mock/v1-good.yaml --set-baseline main
RUN=$(aere run --dataset payments-assistant --mock-script examples/payments/mock/v2-regressed.yaml -q --json \
      | python -c 'import json,sys;print(json.load(sys.stdin)["run"]["id"])')
aere gate --run "$RUN" --policy policies/regression-gate.yaml --baseline baseline:main   # FAIL, exit 1
```

The demo data describes a **fictional** payments API and uses a deterministic mock provider.
It demonstrates the pipeline, not the quality of any real model. Full tour:
[docs/demo-walkthrough.md](docs/demo-walkthrough.md).

Judge example (scripted mock judge, no keys):
`aere dataset import examples/payments/rag-judge-dataset.yaml && aere run --dataset payments-rag
--mock-script examples/payments/mock/rag-answers.yaml --judge-config examples/payments/judge-mock.yaml`
(needs `pip install -e ".[deepeval]"`, included in `.[dev]`).

Run the tests: `pytest` (add `AERE_TEST_POSTGRES_URL=postgresql://...` to also run storage
tests on PostgreSQL). Run the API: `AERE_AUTH_DISABLED=true aere serve` then open
`http://127.0.0.1:8000/docs`, or `docker compose up --build` (see the comment in
`docker-compose.yml` for keys).

## What it does today

| Area | Capability |
|---|---|
| Datasets | JSON/JSONL/YAML/CSV import, schema + semantic validation, immutable content-hashed versions, duplicate detection, provenance and review status, export |
| Providers | Deterministic mock (scripted responses, latency, fault injection), OpenAI-compatible (OpenAI, Ollama, vLLM…; Ollama not yet verified live, see [VERIFICATION.md](docs/VERIFICATION.md)), generic HTTP adapter with request templates |
| Execution | Async, bounded concurrency, per-attempt timeouts, bounded retries with backoff and `Retry-After`, requests-per-second limit, pre-run cost guard, cancellation, resume after crash |
| Evaluators | Deterministic: `exact_match`, `contains_all`, `not_contains`, `regex_match`, `json_valid`, `json_schema`, `tool_calls`, `refusal`, `non_empty`, `label_match` (classification). Model-assisted (optional `aere[deepeval]`): `llm_rubric`, `faithfulness`, `answer_relevancy`. Each documented with definition and limitations ([docs/metrics.md](docs/metrics.md)) |
| Judge | Any AERE provider as judge, untrusted-data wrapping, versioned rubrics, repeats with median and disagreement flag, judge fingerprint guards comparisons |
| Prompt comparison | `aere promptfoo export/import`: run prompt variants in Promptfoo, gate and compare them in AERE ([docs/promptfoo.md](docs/promptfoo.md)) |
| Results | Failure taxonomy (quality / application / infrastructure / evaluator), latency p50/p95/p99, tokens, estimated cost, per-evaluator and per-tag rates |
| Classification | Precision, recall, F1 per label, macro F1, confusion matrix, invalid-output and overconfidence rates, all usable as gate thresholds. Example: [failure triage](examples/failure-triage/README.md) |
| Decisions | Policy-as-code gates, approved baselines, strict compatibility checks for comparisons, Wilson intervals |
| Interfaces | `aere` CLI with stable exit codes, FastAPI REST API with API-key roles and OpenAPI, GitHub Actions workflows, GitLab CI example |
| Safety | Outbound host allowlist (SSRF), secret redaction in storage and logs, no server paths over the API, audit log |

## Documentation

- [Architecture](docs/architecture.md) and [decision records](docs/adr/)
- [Threat model](docs/threat-model.md)
- [Methodology and metric definitions](docs/metrics.md)
- [Prompt comparison with Promptfoo](docs/promptfoo.md)
- [Dataset format](docs/datasets.md) · [CLI](docs/cli.md) · [REST API](docs/api.md) · [Quality gates](docs/quality-gates.md)
- [Troubleshooting](docs/troubleshooting.md) · [Roadmap](docs/roadmap.md) · [Verification audit](docs/VERIFICATION.md)
- Example: [failure triage](examples/failure-triage/README.md): can a model tell a product defect from a blocked or flaky test?

## Design choices worth knowing

- **Errors are not failures.** A timeout or a dead network is reported separately from a
  wrong answer, and makes the gate return ERROR (exit 3), not FAIL.
- **Comparisons refuse to guess.** Different dataset content or evaluator versions make a
  comparison invalid unless you opt in to comparing only unchanged cases.
- **Judges are opinions.** Model-assisted scores are labelled as such, need an explicit judge,
  and runs scored by different judges cannot be compared.
- **No built-in prices.** Cost is tokens × a pricing file you supply, so it is never silently stale.
- **Single process.** Runs execute as asyncio tasks; no queue or workers yet ([ADR-0002](docs/adr/0002-single-process-async-engine.md)).
