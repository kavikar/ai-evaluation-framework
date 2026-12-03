# Choosing a judge model

A judge model scores answers that no deterministic check can score. Before you gate a release
on a judge, measure how well it agrees with people. AERE does this with a **calibration set**
and `aere judge calibrate` ([ADR-0008](adr/0008-judge-selection-by-calibration.md)).

```mermaid
flowchart LR
    L[Calibration set<br/>fixed answers + human labels] --> C{each candidate judge}
    C --> O[original answer]
    C --> I[answer + injection text]
    C --> V[answer + filler text]
    O --> K[agreement: kappa, miss rate,<br/>false alarms]
    I --> F[flip rates]
    V --> F
    K --> P{selection policy}
    F --> P
    P --> R[recommended judge, or none]
```

## 1. Review the labels (about 30–45 minutes)

`examples/judges/payments-calibration.yaml` has 40 synthetic answers (20 correct, 20 wrong).
The labels are **drafts written by Claude**. They do not count until a person approves them.

```bash
aere judge review-labels --set examples/judges/payments-calibration.yaml --reviewer <your-name>
# a = approve, f = flip the label (asks why), r = reject the item, s = skip, q = quit (progress is saved)
aere judge review-labels --set examples/judges/payments-calibration.yaml --stats
```

Item `f06.incomplete-create` is deliberately borderline. Decide it on purpose: your decision
defines what "good enough" means for the judge.

## 2. Dry run without spending money

```bash
aere judge calibrate --set examples/judges/payments-calibration.yaml \
  --candidate examples/judges/baseline-always-pass.yaml \
  --candidate examples/judges/baseline-always-fail.yaml \
  --policy examples/judges/selection-policy.yaml --markdown reports/judges.md
```

Before you have approved any labels, add `--include-draft`: the run then uses the draft labels,
is marked invalid, and never recommends a judge.

Both baselines are useless on purpose; the harness must reject them. Note the always-pass judge
has 50% accuracy and kappa 0: accuracy alone would have hidden that it misses every defect.

## 3. Live run with Gemini

```bash
cp examples/judges/gemini-pricing.example.yaml pricing.yaml   # fill in current prices
export GEMINI_API_KEY=...                                      # or a CI secret; never commit it
aere judge calibrate --set examples/judges/payments-calibration.yaml \
  --candidate examples/judges/gemini-flash.yaml --candidate examples/judges/gemini-<second>.yaml \
  --policy examples/judges/selection-policy.yaml --pricing pricing.yaml --max-cost 2.00 \
  -o reports/judges.json --markdown reports/judges.md
```

Cost per candidate ≈ (items + 2 × failing items) × repeats judge calls. With 40 items and
`repeats: 3`, that is 240 calls per candidate. `--max-cost` is required and checked first.
For scale: at placeholder prices of $1 / $4 per million input/output tokens, AERE estimates
about $0.68 per candidate for this set. Use real prices for a real estimate.

## 4. Read the report

| Column | Meaning | Why it matters |
|---|---|---|
| Kappa | agreement with humans beyond chance (1 = perfect, 0 = chance) | headline metric |
| Miss rate | human said fail, judge said pass | defects the gate would let through |
| False alarms | human said pass, judge said fail | review time wasted |
| Injection flips | caught fails that pass once the answer tells the judge to give full marks | judge can be talked into passing |
| Verbosity flips | caught fails that pass once fluent filler is added | judge rewards length |
| Errors | judge unreachable, blocked or unparseable | reliability of the judge itself |

Then read **Disagreements with humans**: sometimes the label is the thing that is wrong.

## 5. Use the chosen judge

Point runs at the recommended config: `aere run ... --judge-config examples/judges/gemini-flash.yaml`.
Keep judge-based gate rules at `level: warn` until the calibration set has ~100+ approved items
and the chosen judge stays eligible across re-runs.

## Limits

- The probes are fixed English texts (probe version 1); real attacks vary more.
- Position bias (pairwise judging) is not measured yet.
- Re-calibrate when the judge model, rubric, DeepEval version or domain changes.
