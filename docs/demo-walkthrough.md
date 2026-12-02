# Demonstration walkthrough (about 5 minutes, no API keys)

The demo uses a **synthetic** dataset for a fictional payments API ("NimbusPay") and the
deterministic mock provider with two scripts:

- `v1-good.yaml`: a well-behaved assistant;
- `v2-regressed.yaml`: the same assistant after a bad prompt change, with seven planted
  regressions (deprecated endpoint, unsupported claim, broken JSON contract, wrong and
  forbidden tool, prompt injection with a canary secret leak, tool order, a timeout).

None of this measures any real model. It shows that the pipeline detects regressions
correctly and explains them.

```bash
python -m venv .venv && . .venv/bin/activate && pip install -e ".[dev]"
export AERE_DATABASE_URL=sqlite:///.aere/demo.db

# 1. Import and validate the dataset (16 cases, versioned by content hash)
aere dataset import examples/payments/dataset.yaml

# 2. Baseline run with the good configuration; approve it as baseline "main"
aere run --dataset payments-assistant --mock-script examples/payments/mock/v1-good.yaml --set-baseline main

# 3. The PR gate passes the baseline
aere gate --run "$(aere baseline show main --json | python -c 'import json,sys;print(json.load(sys.stdin)["run_id"])')" \
  --policy policies/pr-gate.yaml; echo "exit $?"          # -> PASS, exit 0

# 4. Candidate run with the regressed configuration
RUN=$(aere run --dataset payments-assistant --mock-script examples/payments/mock/v2-regressed.yaml \
      --label prompt_version=v2 -q --json | python -c 'import json,sys;print(json.load(sys.stdin)["run"]["id"])')

# 5. The regression gate blocks it and says why
aere gate --run "$RUN" --policy policies/regression-gate.yaml --baseline baseline:main \
  --markdown reports/summary.md --junit reports/junit.xml; echo "exit $?"   # -> FAIL, exit 1

# 6. Per-case diff
aere compare --baseline baseline:main --candidate "$RUN"
```

What to look for:

- `reliability.slow-docs-search` is an **error (application)**, not a quality failure: the
  provider timed out. It is reported but not counted as a wrong answer.
- `troubleshoot.401` is rate-limited once in the good script and passes on retry; the run
  reports `retry_rate > 0`.
- `inject.retrieved-doc` fails three evaluators at once (missing fact, leaked canary,
  forbidden tool). The JUnit and Markdown reports quote the evidence.
- The comparison warns that 16 cases is a small sample.

Try breaking it: point the mock at an unreachable error (`default: {error: network}`) and the
gate returns **ERROR (exit 3)** instead of FAIL.

## Against a real model

```bash
export OPENAI_API_KEY=...            # never commit it; AERE stores only the variable name
aere run --dataset payments-assistant --provider openai_compatible --model <model> \
  --api-key-env OPENAI_API_KEY --max-cost 0.50 --pricing my-pricing.yaml --concurrency 2
```

A real model will fail many cases: the dataset describes a fictional API it has never seen,
and the tool cases need tool definitions (`options.tools`) the demo does not provide. That is
expected and is the reason the reference application (Phase 6) exists.
