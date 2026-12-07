"""Quality gates as code.

Example policy (YAML)::

    version: 1
    name: pr-gate
    thresholds:
      - {metric: task_success_rate, min: 0.95}
      - {metric: evaluator_pass_rate, evaluator: json_schema, min: 1.0}
      - {metric: critical_failures, max: 0}
      - {metric: latency_ms_p95, max: 3000, level: warn}
    regression:
      max_decrease: {task_success_rate: 0.02}
      max_increase: {latency_ms_p95: 500}
      block_new_failures_with_severity: [critical, high]
    infrastructure:
      max_infrastructure_error_rate: 0.0
      require_completed_run: true
    on_missing_metric: error

Outcomes and exit codes: PASS=0, FAIL=1 (quality), ERROR=3 (could not evaluate:
infrastructure errors, incomplete run, missing data, invalid comparison).
"""

from __future__ import annotations

from enum import IntEnum, StrEnum
from pathlib import Path
from typing import Literal

import yaml
from pydantic import BaseModel, ConfigDict, Field, model_validator

from aere.compare.compare import Comparison
from aere.domain.models import RunInfo, RunStatus
from aere.metrics.aggregate import RunMetrics


class ExitCode(IntEnum):
    PASS = 0
    FAIL = 1
    USAGE = 2
    ERROR = 3


class Outcome(StrEnum):
    PASS = "PASS"  # noqa: S105 - not a password
    FAIL = "FAIL"
    ERROR = "ERROR"

    @property
    def exit_code(self) -> ExitCode:
        return {Outcome.PASS: ExitCode.PASS, Outcome.FAIL: ExitCode.FAIL, Outcome.ERROR: ExitCode.ERROR}[self]


# Classification metrics (from the label_match evaluator); see docs/metrics.md.
_CLASSIFICATION_METRICS = {
    "classification_accuracy": "accuracy",
    "classification_lenient_accuracy": "lenient_accuracy",
    "classification_macro_f1": "macro_f1",
    "classification_invalid_output_rate": "invalid_output_rate",
    "classification_overconfidence_rate": "overconfidence_rate",
}
_LABEL_METRICS = {
    "classification_label_precision": "precision",
    "classification_label_recall": "recall",
    "classification_label_f1": "f1",
}


class Threshold(BaseModel):
    model_config = ConfigDict(extra="forbid")
    metric: str
    evaluator: str | None = None
    tag: str | None = None
    label: str | None = None
    min: float | None = None
    max: float | None = None
    level: Literal["block", "warn"] = "block"

    @model_validator(mode="after")
    def _bounds(self) -> Threshold:
        if self.min is None and self.max is None:
            raise ValueError(f"threshold on '{self.metric}' needs min or max")
        if self.metric == "evaluator_pass_rate" and not self.evaluator:
            raise ValueError("evaluator_pass_rate needs 'evaluator'")
        if self.metric == "tag_success_rate" and not self.tag:
            raise ValueError("tag_success_rate needs 'tag'")
        if self.metric in _LABEL_METRICS and not self.label:
            raise ValueError(f"{self.metric} needs 'label'")
        return self


class RegressionPolicy(BaseModel):
    model_config = ConfigDict(extra="forbid")
    max_decrease: dict[str, float] = Field(default_factory=dict)
    max_increase: dict[str, float] = Field(default_factory=dict)
    block_new_failures_with_severity: list[str] = Field(default_factory=list)
    allow_dataset_change: bool = False


class InfrastructurePolicy(BaseModel):
    model_config = ConfigDict(extra="forbid")
    max_infrastructure_error_rate: float = 0.0
    require_completed_run: bool = True


class GatePolicy(BaseModel):
    model_config = ConfigDict(extra="forbid")
    version: Literal[1] = 1
    name: str = "default"
    thresholds: list[Threshold] = Field(default_factory=list)
    regression: RegressionPolicy | None = None
    infrastructure: InfrastructurePolicy = Field(default_factory=InfrastructurePolicy)
    on_missing_metric: Literal["error", "fail", "skip"] = "error"

    @classmethod
    def load(cls, path: str | Path) -> GatePolicy:
        return cls.model_validate(yaml.safe_load(Path(path).read_text(encoding="utf-8")) or {})


class Check(BaseModel):
    name: str
    outcome: Outcome | Literal["WARN", "SKIP"]
    actual: float | None = None
    limit: str | None = None
    message: str


class GateResult(BaseModel):
    policy: str
    run_id: str
    baseline_run_id: str | None
    outcome: Outcome
    exit_code: int
    checks: list[Check]
    summary: str


def _metric_value(t: Threshold, m: RunMetrics) -> float | None:
    if t.metric == "evaluator_pass_rate":
        stats = m.evaluators.get(t.evaluator or "")
        return stats.pass_rate if stats else None
    if t.metric == "tag_success_rate":
        counts = m.by_tag.get(t.tag or "", {})
        executed = sum(v for k, v in counts.items() if k != "cancelled")
        return counts.get("passed", 0) / executed if executed else None
    if t.metric in _CLASSIFICATION_METRICS or t.metric in _LABEL_METRICS:
        c = m.classification
        if c is None:
            return None
        if t.metric in _LABEL_METRICS:
            return c.label_metric(_LABEL_METRICS[t.metric], t.label or "")
        value = getattr(c, _CLASSIFICATION_METRICS[t.metric])
        return float(value) if value is not None else None
    return m.get(t.metric)


def _fmt(v: float | None) -> str:
    return "n/a" if v is None else f"{v:.4g}"


def evaluate_gate(
    policy: GatePolicy,
    run: RunInfo,
    metrics: RunMetrics,
    comparison: Comparison | None = None,
    comparison_error: str | None = None,
) -> GateResult:
    checks: list[Check] = []
    infra = policy.infrastructure

    if infra.require_completed_run and run.status != RunStatus.COMPLETED:
        checks.append(
            Check(
                name="run_completed",
                outcome=Outcome.ERROR,
                message=f"run status is {run.status.value}; gate needs a completed run",
            )
        )
    ier = metrics.infrastructure_error_rate
    if ier is not None and ier > infra.max_infrastructure_error_rate:
        checks.append(
            Check(
                name="infrastructure_error_rate",
                outcome=Outcome.ERROR,
                actual=ier,
                limit=f"<= {infra.max_infrastructure_error_rate}",
                message="too many infrastructure errors to trust this evaluation",
            )
        )
    if metrics.executed == 0:
        checks.append(Check(name="executed_cases", outcome=Outcome.ERROR, actual=0, message="no cases executed"))

    for t in policy.thresholds:
        label = (
            t.metric
            + (f"[{t.evaluator}]" if t.evaluator else "")
            + (f"[tag={t.tag}]" if t.tag else "")
            + (f"[label={t.label}]" if t.label else "")
        )
        try:
            value = _metric_value(t, metrics)
        except KeyError:
            checks.append(Check(name=label, outcome=Outcome.ERROR, message=f"unknown metric '{t.metric}'"))
            continue
        limit = " and ".join(
            x for x in (f">= {t.min}" if t.min is not None else "", f"<= {t.max}" if t.max is not None else "") if x
        )
        if value is None:
            missing = {"error": Outcome.ERROR, "fail": Outcome.FAIL, "skip": "SKIP"}[policy.on_missing_metric]
            checks.append(Check(name=label, outcome=missing, limit=limit, message="metric has no data"))
            continue
        ok = (t.min is None or value >= t.min) and (t.max is None or value <= t.max)
        outcome: Outcome | Literal["WARN"] = Outcome.PASS if ok else (Outcome.FAIL if t.level == "block" else "WARN")
        checks.append(
            Check(
                name=label,
                outcome=outcome,
                actual=value,
                limit=limit,
                message=f"{label} = {_fmt(value)} (required {limit})",
            )
        )

    if policy.regression is not None:
        if comparison is None:
            checks.append(
                Check(
                    name="regression",
                    outcome=Outcome.ERROR,
                    message=comparison_error or "policy has regression rules but no baseline was given",
                )
            )
        else:
            reg = policy.regression
            for name, allowed in reg.max_decrease.items():
                d = comparison.metrics.get(name)
                if d is None or d.delta is None:
                    checks.append(Check(name=f"regression.{name}", outcome=Outcome.ERROR, message="no data to compare"))
                    continue
                ok = -d.delta <= allowed + 1e-12
                checks.append(
                    Check(
                        name=f"regression.{name}",
                        outcome=Outcome.PASS if ok else Outcome.FAIL,
                        actual=d.delta,
                        limit=f"decrease <= {allowed}",
                        message=f"{name}: {_fmt(d.baseline)} -> {_fmt(d.candidate)} (delta {_fmt(d.delta)})",
                    )
                )
            for name, allowed in reg.max_increase.items():
                d = comparison.metrics.get(name)
                if d is None or d.delta is None:
                    checks.append(Check(name=f"regression.{name}", outcome=Outcome.ERROR, message="no data to compare"))
                    continue
                ok = d.delta <= allowed + 1e-12
                checks.append(
                    Check(
                        name=f"regression.{name}",
                        outcome=Outcome.PASS if ok else Outcome.FAIL,
                        actual=d.delta,
                        limit=f"increase <= {allowed}",
                        message=f"{name}: {_fmt(d.baseline)} -> {_fmt(d.candidate)} (delta {_fmt(d.delta)})",
                    )
                )
            if reg.block_new_failures_with_severity:
                bad = [c for c in comparison.newly_failing if c.severity in reg.block_new_failures_with_severity]
                checks.append(
                    Check(
                        name="regression.new_failures",
                        outcome=Outcome.FAIL if bad else Outcome.PASS,
                        actual=len(bad),
                        limit=f"0 new failures with severity in {reg.block_new_failures_with_severity}",
                        message=("newly failing: " + ", ".join(f"{c.case_id} ({c.severity})" for c in bad))
                        if bad
                        else "no new failures at blocking severity",
                    )
                )

    outcomes = {c.outcome for c in checks}
    overall = Outcome.ERROR if Outcome.ERROR in outcomes else Outcome.FAIL if Outcome.FAIL in outcomes else Outcome.PASS
    n_fail = sum(1 for c in checks if c.outcome == Outcome.FAIL)
    n_warn = sum(1 for c in checks if c.outcome == "WARN")
    summary = f"{overall.value}: {len(checks)} checks, {n_fail} failed, {n_warn} warnings"
    return GateResult(
        policy=policy.name,
        run_id=run.id,
        baseline_run_id=comparison.baseline_run_id if comparison else None,
        outcome=overall,
        exit_code=int(overall.exit_code),
        checks=checks,
        summary=summary,
    )
