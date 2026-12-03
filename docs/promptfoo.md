# Prompt comparison with Promptfoo

Promptfoo is good at one thing AERE does not do itself: running the same test cases against
several **prompt variants** (or models) side by side. AERE uses it for that, and keeps the
results, gates and baselines in AERE ([ADR-0007](adr/0007-deepeval-and-promptfoo.md)).

```mermaid
sequenceDiagram
    participant A as aere CLI
    participant P as Promptfoo (Node)
    participant S as AERE provider shim (Python)
    participant T as System under test
    A->>A: promptfoo export (dataset -> promptfooconfig.yaml + aere_export.json manifest)
    P->>S: call_api(prompt variant, vars)
    S->>T: AERE provider adapter (same retries/timeouts as aere run)
    T-->>S: response
    S-->>P: output + token usage
    P->>P: deterministic assertions
    P-->>A: results.json
    A->>A: promptfoo import -> one AERE run per prompt variant
    A->>A: gate / compare / baseline as usual
```

## Usage

```bash
npm install -g promptfoo@0.126.0          # or use npx; Node 20+ required
aere promptfoo export --dataset payments-assistant \
  --mock-script examples/payments/mock/v1-good.yaml \
  --prompt baseline=prompts/v1.txt --prompt concise=prompts/v2.txt -o pf/
# prompts/*.txt are Nunjucks templates that must contain {{input}}

export PROMPTFOO_DISABLE_TELEMETRY=1 PROMPTFOO_DISABLE_UPDATE=1 PROMPTFOO_DISABLE_SHARING=1 \
       PROMPTFOO_DISABLE_REMOTE_GENERATION=true PROMPTFOO_DISABLE_REDTEAM_REMOTE_GENERATION=true
export PROMPTFOO_PYTHON=$(which python)   # the Python that has AERE installed
(cd pf && promptfoo eval -c promptfooconfig.yaml -o results.json --no-cache)

aere promptfoo import pf/results.json      # prints one run id per prompt variant
aere compare --baseline <baseline-prompt-run> --candidate <new-prompt-run>
aere gate --run <new-prompt-run> --policy policies/promptfoo-gate.yaml
```

## What is exported

| AERE expectation | Promptfoo assertion | Imported as evaluator |
|---|---|---|
| `facts` | `icontains` per fact | `promptfoo:contains_all` |
| `forbidden` | `not-icontains` per string | `promptfoo:not_contains` |
| `regex` | `regex` | `promptfoo:regex_match` |
| `json_schema` | `is-json` with schema | `promptfoo:json_schema` |
| `output` | `javascript` (case/whitespace-normalised equality) | `promptfoo:exact_match` |
| tool calls, refusal, evaluators with custom params, model-assisted evaluators | **not exported** (listed in the export report) | — |

Cases with nothing exportable are skipped and named in a warning. Multi-turn cases send only
the last user turn. Imported evaluators keep the `promptfoo:` prefix because they are
Promptfoo's implementations; use `policies/promptfoo-gate.yaml` (or your own) to gate them.

## Safety notes (verified in the trial, Promptfoo 0.126.0)

- **Residual telemetry.** With `PROMPTFOO_DISABLE_TELEMETRY=1`, Promptfoo still sends one
  `feature_used: telemetry disabled` event per run to `r.promptfoo.app` (random local user ID,
  package/Node version, platform, CI flag, and the **account email if you are logged in to
  Promptfoo cloud**). No prompts or outputs. Run it logged out (fresh `HOME` in CI) and block
  egress to `*.promptfoo.app` / `*.promptfoo.dev` where that matters.
- **Remote generation.** Red-team test generation calls `api.promptfoo.app` unless
  `PROMPTFOO_DISABLE_REMOTE_GENERATION=true`; that would send your app's purpose and prompts
  to the vendor. AERE's instructions always disable it.
- **Results scrubbing.** Promptfoo replaces secret-looking values (including 64-hex hashes)
  with `[REDACTED]` in its results file. AERE therefore keeps dataset identity and per-case
  hashes in the local `aere_export.json` manifest and refuses imports that don't match it.
- **Retries.** The shim applies AERE's bounded retry policy. Without it, a provider that
  fails its first attempt deterministically triggered Promptfoo's rate-limit backoff with a
  reset time ~45 minutes away (observed hang during the trial).
