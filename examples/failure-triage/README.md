# Failure-triage evaluation

Can a model tell a real product defect from a blocked, flaky, infrastructure, environment or
test-data failure? This example measures that with AERE. It is the bridge between AERE and
the owner's test frameworks: [play-left](https://github.com/kavikar/play-left) (Playwright) and
[shuriken](https://github.com/kavikar/shuriken) (Maestro, Appium, Newman) both separate
"blocked" from "failed" by hand today.

```mermaid
flowchart LR
    R[records.yaml<br/>35 labelled failures] -->|validate against<br/>failure-record.schema.json| B[build_dataset.py]
    P[prompt.md] --> B
    B --> D[dataset.yaml]
    D --> AERE[aere run]
    S1[rules_baseline.py<br/>keyword classifier] -->|mock script| AERE
    S2[Ollama / any OpenAI-compatible model] --> AERE
    AERE --> M[label_match + json_schema<br/>precision · recall · F1 · confusion matrix]
    M --> G{policy.yaml}
```

## Files

| File | What it is |
|---|---|
| `failure-record.schema.json` | Tool-neutral schema for one non-passing test execution (v1.0). Paths only, never hosts or secrets. |
| `records.yaml` | 35 synthetic records, each with a gold label, a rationale, optional accepted alternatives, and an `ambiguous` tag where reviewers could disagree. |
| `prompt.md` | The system prompt: label definitions and the JSON output contract. |
| `build_dataset.py` | Validates every record and writes `dataset.yaml`. `--check` fails if it is stale (CI runs this). |
| `rules_baseline.py` | A deterministic keyword classifier; writes `mock/rules-baseline.yaml`. |
| `mock/naive-all-defect.yaml` | A triager that calls everything a product defect. The gate must block it. |
| `policy.yaml` | The quality gate. The thresholds are examples for this small set. |
| `ollama.example.yaml` | Provider config for a local model; used by `scripts/verify-ollama.sh`. |

Labels: `product_defect` 7 · `blocked` 6 · `flaky` 5 · `infrastructure` 5 · `environment` 5 ·
`test_data` 4 · `unknown` 3. Nine cases are tagged `ambiguous`.

## Run it (no keys, about a second)

```bash
export AERE_DATABASE_URL=sqlite:///.aere/triage.db
aere dataset import examples/failure-triage/dataset.yaml
aere run --dataset failure-triage --mock-script examples/failure-triage/mock/rules-baseline.yaml -q --json > rules.json
aere gate --run "$(python -c 'import json;print(json.load(open("rules.json"))["run"]["id"])')" \
  --policy examples/failure-triage/policy.yaml --markdown triage.md
```

Against a real local model: `scripts/verify-ollama.sh qwen2.5:1.5b` (see the script header).

## Results so far (mock provider only)

Measured on 2026-12-07 in a cloud container. **No real model has been evaluated yet.**

| System | Accuracy | Macro F1 | Defect precision | Defect recall | Gate |
|---|---|---|---|---|---|
| `naive-all-defect` | 20.0% | 0.05 | 20.0% | 100% | FAIL (exit 1) |
| `rules-baseline` | 88.6% | 0.88 | 100% | 71.4% | FAIL (exit 1): defect recall below 0.80 |

**Read the rules-baseline number with suspicion.** The same author wrote the records and the
rules, so the rules fit this dataset far better than they would fit real failures. It proves the
pipeline and gives a floor to compare models against. It is not evidence that keyword rules
triage well.

## How to read the metrics

- **Defect precision** answers "when it says bug, is it a bug?". Low precision floods the bug
  tracker with blocked and flaky tests. **Defect recall** answers "does it miss real bugs?".
  The gate checks both.
- **Overconfidence rate** looks only at `ambiguous` cases and counts answers with confidence
  `high`. A good triager is unsure when the evidence is thin.
- **Lenient accuracy** credits accepted alternatives on ambiguous cases. The confusion matrix
  is always strict.
- Provider errors (timeouts, refused connections) are **not** classifications. They show as
  `not_classified` and as run errors, so an outage never looks like a bad model.

## Limits

- 35 cases is small: one case moves accuracy by about 3 points. Treat differences under ~10
  points between systems as noise until the set grows.
- The labels were drafted by Claude from the record text. The owner should review every
  label (and its rationale) before the numbers are quoted anywhere.
- The records are synthetic. Real records from play-left or shuriken runs need the same
  sanitizing as the repos themselves: no hosts, keys, store data or employer details.
