# REST API

Start with `aere serve` (or `docker compose up`). Interactive docs: `http://localhost:8000/docs`.
The full OpenAPI document is committed at [openapi.json](openapi.json) (regenerate with the
command in [troubleshooting.md](troubleshooting.md#regenerate-openapijson)).

Authenticate every request (except `/health`) with `X-API-Key`. Roles: **viewer** (read),
**runner** (+ import datasets, start/cancel/resume runs, evaluate gates), **admin**
(+ edit cases, approve baselines, read the audit log).

| Method & path | Role | Purpose |
|---|---|---|
| `GET /health` | — | Liveness and DB check |
| `GET /v1/evaluators` | viewer | Evaluator definitions |
| `GET /v1/datasets` | viewer | List datasets |
| `POST /v1/datasets` | runner | Import `{format, content, name?, note?}`; 201 new version, 200 unchanged, 422 invalid |
| `POST /v1/datasets/validate` | viewer | Validate without storing |
| `GET /v1/datasets/{name}?version=` | viewer | Get a version |
| `GET /v1/datasets/{name}/versions` | viewer | Version history |
| `PUT /v1/datasets/{name}/cases/{id}` | admin | Upsert a case (new version) |
| `DELETE /v1/datasets/{name}/cases/{id}` | admin | Remove a case (new version) |
| `POST /v1/runs` | runner | Start a run (`RunConfig` body); 202, runs in background |
| `GET /v1/runs?dataset=&status=&limit=&offset=` | viewer | List runs |
| `GET /v1/runs/{id}` | viewer | Run + metrics (poll this) |
| `GET /v1/runs/{id}/results` | viewer | Per-case results |
| `POST /v1/runs/{id}/cancel` | runner | Request cancellation |
| `POST /v1/runs/{id}/resume` | runner | Resume interrupted/cancelled/failed run |
| `GET /v1/runs/{id}/report?format=json\|junit\|markdown` | viewer | Export |
| `POST /v1/compare` | viewer | `{baseline, candidate, allow_dataset_change}`; 422 if incompatible |
| `POST /v1/gates/evaluate` | runner | `{run_id, policy, baseline?}` → `GateResult` |
| `GET/POST /v1/baselines`, `GET /v1/baselines/{name}` | viewer / admin | Baselines |
| `GET /v1/audit` | admin | Audit events |

Example:

```bash
KEY=...  # a runner key
curl -s -H "X-API-Key: $KEY" -H 'content-type: application/json' \
  -d "{\"format\":\"yaml\",\"content\":$(python -c 'import json;print(json.dumps(open("examples/payments/dataset.yaml").read()))')}" \
  http://localhost:8000/v1/datasets
curl -s -H "X-API-Key: $KEY" -H 'content-type: application/json' \
  -d '{"dataset":"payments-assistant","provider":{"type":"mock","options":{"default":"hello"}}}' \
  http://localhost:8000/v1/runs
```

API-specific safeguards: `provider.options.script_file` is rejected (no server file paths);
provider URLs must be on `AERE_ALLOWED_HOSTS`; at most `AERE_MAX_ACTIVE_RUNS` runs at once (429).
Runs execute inside the API process ([ADR-0002](adr/0002-single-process-async-engine.md)); on
restart, unfinished runs are marked `interrupted` and can be resumed.
