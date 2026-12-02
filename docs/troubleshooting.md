# Troubleshooting

| Symptom | Cause | Fix |
|---|---|---|
| `error: invalid YAML: mapping values are not allowed here` | Unquoted `:` or `{` inside a YAML string | Quote the value with `'...'` |
| `dataset is invalid: unknown evaluator 'x'` | Typo or evaluator not registered | `aere evaluators` lists valid names |
| `host 'x' is not in AERE_ALLOWED_HOSTS` | SSRF protection | Add the exact host: `export AERE_ALLOWED_HOSTS=api.openai.com,my-host` |
| `environment variable X is not set` | `api_key_env` names a variable that is empty | Export it in the shell / CI secret |
| `max_estimated_cost_usd is set but model ... has no price` | Cost guard cannot estimate | Add the model to a pricing file (`--pricing`) |
| Gate returns **ERROR (3)** | Infrastructure errors, run not completed, missing metric data, or bad baseline | Read the `[ERROR]` lines; check `aere status RUN` and `errors_by_category` |
| Every case is `error / infrastructure` with `auth` | Wrong or missing API key, or wrong base URL | Check the key and `--base-url`; nothing about model quality is implied |
| Run stuck in `running` after a crash | Process died mid-run | API marks it `interrupted` on startup; CLI: `aere run --resume RUN_ID` |
| `dataset content differs ... pass allow_dataset_change` | Baseline used an older dataset version | Re-baseline, or set `regression.allow_dataset_change: true` to compare only unchanged cases |
| `evaluator versions differ` | AERE upgrade changed an evaluator | Re-run the baseline with the new version; scores are not comparable |
| API refuses to start: `no API keys configured` | Secure default | Set `AERE_API_KEYS` (see below) or `AERE_AUTH_DISABLED=true` locally |
| SQLite `database is locked` | Many writers on one SQLite file | Use PostgreSQL for the API or parallel CI jobs |

## Create an API key

```bash
KEY=$(python -c "import secrets;print(secrets.token_urlsafe(32))")
echo "$KEY" | aere api-key-hash         # prints the sha256
export AERE_API_KEYS="ci-bot:runner:<sha256>,alice:admin:<sha256>"
```

## Regenerate openapi.json

```bash
AERE_AUTH_DISABLED=true python -c "import json; from aere.api.app import create_app; print(json.dumps(create_app().openapi(), indent=2))" > docs/openapi.json
```

## Run the Postgres tests locally

```bash
export AERE_TEST_POSTGRES_URL=postgresql://user:pass@localhost:5432/aere_test
pytest   # storage-touching tests run once on SQLite and once on Postgres (isolated schemas)
```
