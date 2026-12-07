# Verification audit

Audit date: 2026-12-07. Scope: what AERE claims, and which kind of evidence backs each claim.
Environment: cloud container, Python 3.13, SQLite. No GPU, no Ollama, no provider keys.

Evidence levels used below:

- **live**: ran against a real external system (a real model server or API).
- **socket**: ran against a local fake server over a real TCP socket.
- **mock**: ran with httpx `MockTransport` or the deterministic mock provider.
- **none**: no automated test.

## Results of this audit's run

| Check | Result |
|---|---|
| `pytest` (SQLite) | 185 passed, 9 skipped (7 need PostgreSQL, 1 needs the Promptfoo binary, 1 is the opt-in live test) |
| `ruff check`, `ruff format --check`, `mypy --strict src` | clean |
| `scripts/verify-ollama.sh` | **not run**: Ollama is not installed here, and this session could not download it. The script stops with exit 2 and a clear message, which was checked. |

## Providers

| Claim | Evidence | Level | Gap |
|---|---|---|---|
| Mock provider: scripted responses, errors, latency, jitter, first-attempt failures | `tests/test_providers.py` | mock | none |
| OpenAI-compatible: payload, auth header, parsing, tool calls, error mapping, redaction | `tests/test_providers.py` | mock | none at the protocol level |
| OpenAI-compatible over a real socket: path, no auth header without a key, token usage, latency, runner timeout cancelling an in-flight request | `tests/test_openai_compat_socket.py` (new) | socket | still a fake server |
| "Ollama works through `/v1`" (IMPLEMENTATION_STATUS §5) | `tests/test_live.py` exists but is opt-in and has never been run | **none** | run `scripts/verify-ollama.sh` on a machine with Ollama |
| Ollama honours `seed` and `temperature: 0` (reproducibility) | none | **none** | the live script records the model; repeat runs to check stability |
| Structured output (`response_format: json_schema`) on Ollama | none | **none** | only judge calls send a schema; unverified on Ollama |
| Generic HTTP adapter: templates, paths, no redirects | `tests/test_providers.py` | mock | none |
| Gemini adapter | on unmerged branch `ccr-a6e708c3-n1w7yr`, not in `main` | n/a | merge decision pending |

## Execution reliability

| Claim | Evidence | Level |
|---|---|---|
| Timeout then retry succeeds; exhausted timeout is an application error | `test_engine.py::test_timeout_*` | mock |
| `Retry-After` honoured; non-retryable errors not retried | `test_engine.py::test_retry_after_*` | mock |
| Rate-limit exhaustion is an infrastructure error | `test_engine.py::test_rate_limit_exhausted_is_infrastructure` | mock |
| Requests-per-second limit spaces calls | `test_engine.py::test_requests_per_second_spaces_calls` | mock |
| Cancel, resume, crash recovery, interrupted-on-startup | `test_engine.py` (4 tests) | mock |
| Cost guard blocks before any call | `test_engine.py::test_cost_guard_blocks_before_any_call` | mock |
| Secrets never stored | `test_engine.py::test_secrets_never_reach_the_database` | mock |

These are well covered. Their weak point is that every timing test uses the mock provider's
simulated latency. The new socket test adds one real cancelled request.

## Metrics and gates

| Claim | Evidence | Level |
|---|---|---|
| Run metrics, percentiles, Wilson intervals, comparisons | `test_metrics_gates.py` | unit |
| Classification metrics: precision, recall, F1, macro F1, confusion matrix, invalid outputs, overconfidence | `tests/test_classification.py` (new): hand-computed expected values | unit |
| Classification gate thresholds | `tests/test_classification.py`, `tests/test_failure_triage_example.py` (new) | unit + mock end to end |
| Regression rules on classification metrics | **none**: `regression.max_decrease` only covers the run metrics in `COMPARED_METRICS` | gap |

## Not verified at all

- Any real model's quality on any dataset in this repository.
- PostgreSQL in this audit (the 7 tests were skipped here; CI runs them).
- The GitLab CI example and the Docker Compose file.

## Next steps, in order

1. Run `scripts/verify-ollama.sh` on the owner's machine and record the output here.
2. Add classification metrics to `COMPARED_METRICS` so a baseline can block a drop in macro F1.
3. Repeat the Ollama run 3 times with the same seed and record whether labels change.
