# Threat model (Phase 1 scope)

Method: STRIDE over the components that exist in Phase 1. Later phases (code
sandbox, MCP, agents) add their own sections when built.

## Assets

- Provider API keys (environment variables on the AERE host).
- Evaluation datasets (may contain sensitive prompts in real deployments).
- Stored responses (may contain model output that echoes sensitive input).
- Gate results and baselines (they decide releases; tampering = bad release).

## Trust boundaries

```mermaid
flowchart LR
    caller[API caller] -- "B1: API key" --> api
    cli[CLI user\n(trusted: local shell)] --> core
    api --> core[AERE core]
    core -- "B2: outbound HTTP" --> sut[Provider / SUT]
    sut -- "B3: untrusted response" --> core
    core --> db[(DB)]
    files[Dataset files] -- "B4: untrusted content" --> core
```

## Threats and controls

| # | Threat (STRIDE) | Where | Control in Phase 1 | Residual risk |
|---|---|---|---|---|
| T1 | Spoofing: unauthenticated API use | B1 | API keys required by default; SHA-256 + constant-time compare | Static keys; no rotation, no expiry |
| T2 | Elevation: viewer approves baseline | B1 | Role check per route; tests cover each role | Coarse roles, no per-dataset ACL |
| T3 | SSRF via provider `base_url` | B2 | Host allowlist, scheme check, no redirects | DNS rebinding to an allowed hostname; mitigate with egress firewall |
| T4 | Credential leak in stored config/logs | DB, logs | Secrets referenced by env var name; `redact()` on snapshots and errors; tests assert no key in DB | Secrets inside user-written prompts are not detected |
| T5 | Credential sent to wrong host | B2 | API key only attached by the provider that owns it; allowlist | A user who controls config and allowlist can still exfiltrate their own key |
| T6 | Malicious dataset (YAML) | B4 | `yaml.safe_load` only; size limit on API upload; Pydantic validation | Very large CSV via CLI is trusted local input |
| T7 | Path traversal | B4 | API accepts dataset content, never server paths; report output paths only from CLI | — |
| T8 | Untrusted model output | B3 | Output is stored and compared as data; never executed, never `eval`'d, never rendered as HTML by AERE; JUnit XML is escaped by the XML library | Future dashboard must escape output |
| T9 | Tampering with results to pass a gate | DB | Runs are append-only from the API; baselines need admin; audit events | DB admins can edit rows; no signing |
| T10 | DoS / cost abuse via huge runs | B1, B2 | Max concurrency cap, max cases per run, `max_estimated_cost_usd` guard checked before execution | Cost estimate depends on a pricing table that may be stale |
| T11 | Repudiation | all | Audit events with actor for imports, edits, approvals, cancels | Actor for CLI is self-declared |
| T12 | Injection (SQL) | DB | SQLAlchemy parameterized queries only | — |

| T13 | Prompt injection against the judge (response tells the judge to give a high score) | judge | Untrusted-data wrapping with neutralised delimiters; fixed rubric steps; repeats + disagreement flag; judge from another model family | Not eliminated. Must be measured with injection cases in a labelled calibration set (not built yet) |
| T14 | Third-party telemetry from evaluation tools | DeepEval, Promptfoo | Opt-out env vars set by AERE / documented; DeepEval verified silent with opt-out | Promptfoo still sends one "telemetry disabled" event per run (see docs/promptfoo.md); block egress where required |
| T15 | Test content sent to a vendor by red-team generation | Promptfoo | `PROMPTFOO_DISABLE_REMOTE_GENERATION=true` in all AERE instructions and CI | A user running Promptfoo by hand without it |
| T16 | Judge spend | judge | Judge calls included in pre-run estimate and `--max-cost`; judge must be configured explicitly | Estimate uses observed call counts per metric; DeepEval changes can alter them |

| T17 | Evaluation data sent to a judge vendor (e.g. Google for Gemini) | judge | Judges are opt-in per run; host allowlist; secrets redacted from errors; calibration set is synthetic | Prompts, answers and documents in a live judge call leave your environment; use synthetic or approved data and check the vendor's data-use terms |
| T18 | Calibration labels tampered with or unreviewed to make a judge look good | calibration | Only approved labels count; labeler recorded per item; calibration runs audited (`judge.calibrated`) | Labels live in a YAML file; protect it with code review |

## Out of scope for Phase 1

- Executing generated code (Phase 4; needs a sandbox, not the host).
- Adversarial prompt suites against live systems (Phase 4; only against
  systems you are authorized to test).
- Multi-tenant isolation.

## Security claims

Phase 1 has not had an independent security review. Do not describe it as
enterprise-grade.
