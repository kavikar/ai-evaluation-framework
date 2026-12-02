# Quality gates

A gate turns a run (and optionally a baseline) into **PASS / FAIL / ERROR** and a stable exit
code. Policies are YAML files kept in version control next to the code they protect.

```mermaid
flowchart LR
    R[Run results] --> M[Metrics]
    B[(Approved baseline)] --> C[Comparison]
    M --> C
    M --> T{Thresholds}
    C --> G{Regression rules}
    I{Infrastructure checks} --> O
    T --> O[Outcome]
    G --> O
    O -->|0| PASS
    O -->|1| FAIL
    O -->|3| ERROR
```

## Policy schema

```yaml
version: 1
name: pr-gate
thresholds:                                   # absolute limits on this run
  - {metric: task_success_rate, min: 0.95}
  - {metric: evaluator_pass_rate, evaluator: json_schema, min: 1.0}
  - {metric: tag_success_rate, tag: security, min: 1.0}
  - {metric: critical_failures, max: 0}
  - {metric: latency_ms_p95, max: 2000, level: warn}   # warn = reported, never blocks
regression:                                   # needs --baseline
  max_decrease: {task_success_rate: 0.02}     # absolute, 0.02 = 2 percentage points
  max_increase: {latency_ms_p95: 500}
  block_new_failures_with_severity: [critical, high]
  allow_dataset_change: false
infrastructure:
  max_infrastructure_error_rate: 0.0          # above this -> ERROR, not FAIL
  require_completed_run: true                 # cancelled/interrupted runs -> ERROR
on_missing_metric: error                      # error | fail | skip (e.g. no pricing for cost rules)
```

Any numeric field of `RunMetrics` can be a threshold metric (see [metrics.md](metrics.md)),
plus the two parameterised metrics `evaluator_pass_rate` and `tag_success_rate`.

## Outcome rules

- **ERROR** if any check is ERROR: incomplete run, too many infrastructure errors, no executed
  cases, a metric without data (unless `on_missing_metric` says otherwise), an unknown metric,
  regression rules without a usable baseline, or an incompatible baseline.
- Else **FAIL** if any blocking check failed.
- Else **PASS**.

ERROR exists so that "we could not evaluate" is never reported as "the model got worse", and
never silently as "fine". In GitLab you can `allow_failure: {exit_codes: [3]}`; in GitHub
Actions, test `$?` (see `.github/workflows/ci.yml`).

## The thresholds are examples

The numbers in `policies/` illustrate the mechanism. They are not industry standards or
evidence of production readiness. Set them from your own baseline data and risk appetite,
and revisit them when the dataset changes.

## Baselines

`aere baseline approve --name main --run RUN` (admin role on the API) records who approved
which run and when, in the audit log. Gates reference it as `--baseline baseline:main`.
Only completed runs can be baselines.
