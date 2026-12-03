# CLI reference

Global options work before or after the subcommand: `--db URL`, `--pricing FILE`,
`--actor NAME`, `--json`, `--log-level LEVEL`.

| Command | Purpose |
|---|---|
| `aere dataset import FILE [--name N] [--note TEXT]` | Validate and store a new dataset version |
| `aere dataset validate FILE\|NAME [--version V]` | Validate without importing (exit 2 on errors) |
| `aere dataset list` / `versions NAME` | List datasets / versions |
| `aere dataset export NAME [--version V] [--format yaml\|json\|jsonl] [-o FILE]` | Export |
| `aere run --dataset NAME [options]` | Execute a run (alias `--suite`) |
| `aere run --resume RUN_ID` | Finish an interrupted or cancelled run |
| `aere runs [--dataset NAME]` / `aere status RUN_ID` | Inspect runs |
| `aere compare --baseline RUN\|baseline:NAME --candidate RUN` | Per-metric and per-case changes |
| `aere gate --run RUN --policy FILE [--baseline REF] [--junit F] [--json-out F] [--markdown F] [--github-summary]` | Evaluate a quality gate |
| `aere report --run RUN --format json\|junit\|markdown [-o FILE]` | Export a report |
| `aere baseline approve --name N --run RUN` / `show N` / `list` | Manage approved baselines |
| `aere promptfoo export --dataset N [provider options] [--prompt LABEL=FILE]... -o DIR` | Write a Promptfoo config + manifest ([promptfoo.md](promptfoo.md)) |
| `aere promptfoo import RESULTS.json [--manifest F] [--dataset N]` | Import Promptfoo results as one AERE run per prompt variant |
| `aere judge calibrate --set FILE --candidate JUDGE.yaml... [--policy F] [--include-draft] [--max-cost USD] [-o F] [--markdown F]` | Score candidate judges against human labels; exit 0 = a judge is recommended, 1 = none eligible ([judge-selection.md](judge-selection.md)) |
| `aere judge review-labels --set FILE [--reviewer NAME] [--stats]` | Approve, flip or reject draft calibration labels interactively |
| `aere evaluators` | Evaluator definitions and limitations |
| `aere serve [--host H] [--port P]` | Start the REST API |
| `aere api-key-hash` | Read a key on stdin, print the SHA-256 for `AERE_API_KEYS` |
| `aere db-upgrade` | Apply migrations (also done automatically) |

### `aere run` options

`--judge-config FILE` (YAML `JudgeConfig`, required for model-assisted evaluators; see
`examples/payments/judge-*.yaml` and `examples/judges/`), `--provider mock|openai_compatible|http|gemini`, `--provider-config FILE` (YAML `ProviderConfig`),
`--model`, `--base-url`, `--api-key-env VAR`, `--mock-script FILE`, `--evaluator NAME`
(repeatable), `--tag T` (repeatable filter), `--label k=v` (metadata such as prompt version
or git SHA), `--seed N`, `--concurrency N`, `--timeout SECONDS`, `--max-attempts N`,
`--rps N`, `--max-cost USD`, `--set-baseline NAME`, `-q`.

Example provider config for a local Ollama model (no key, no cost):

```yaml
type: openai_compatible
base_url: http://localhost:11434/v1
model: llama3.2
temperature: 0
```

## Exit codes

| Code | Meaning |
|---|---|
| 0 | Success; gate **PASS** |
| 1 | Gate **FAIL**: quality below policy |
| 2 | Usage or configuration error (bad arguments, invalid dataset, unknown run, cost limit) |
| 3 | Gate **ERROR**: the evaluation cannot be trusted (infrastructure errors, incomplete run, missing data, incompatible baseline). Also returned by `aere run` when the run itself failed. |
| 130 | Interrupted with Ctrl-C; resume with `aere run --resume RUN_ID` |

`aere run` does not judge quality: a run with failing cases exits 0. Use `aere gate` for verdicts.

## Environment variables

| Variable | Default | Purpose |
|---|---|---|
| `AERE_DATABASE_URL` | `sqlite:///.aere/aere.db` | SQLite or `postgresql://...` |
| `AERE_ALLOWED_HOSTS` | `api.openai.com,generativelanguage.googleapis.com,localhost,127.0.0.1` | Outbound provider host allowlist |
| `AERE_PRICING_FILE` | none | Model prices for cost estimates (see `examples/pricing.example.yaml`) |
| `AERE_STORE_RAW_OUTPUTS` | `true` | Set `false` to keep scores but drop response text |
| `AERE_API_KEYS` | none | `name:role:sha256` list for the API |
| `AERE_AUTH_DISABLED` | `false` | Local development only |
| `AERE_MAX_ACTIVE_RUNS` | `4` | Concurrent runs per API process |
| `AERE_LOG_LEVEL` / `AERE_LOG_FORMAT` | `WARNING` / `json` | Logging |
| `AERE_ACTOR` | `cli:<user>` | Name recorded in audit events |
