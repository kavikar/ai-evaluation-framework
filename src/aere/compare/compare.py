"""Baseline vs candidate comparison.

Comparisons are only meaningful between runs that tested the same cases with the same
evaluator versions. This module refuses incompatible comparisons instead of guessing.
"""

from __future__ import annotations

from enum import StrEnum

from pydantic import BaseModel

from aere.domain.models import CaseResult, CaseStatus, RunInfo
from aere.metrics.aggregate import RunMetrics, compute
from aere.metrics.stats import wilson_interval

COMPARED_METRICS = (
    "task_success_rate",
    "quality_pass_rate",
    "application_error_rate",
    "infrastructure_error_rate",
    "critical_failures",
    "latency_ms_p50",
    "latency_ms_p95",
    "latency_ms_p99",
    "retry_rate",
    "estimated_cost_usd",
    "cost_per_successful_task_usd",
    "judge_estimated_cost_usd",
    "needs_human_review",
)


class IncompatibleRunsError(ValueError):
    pass


class Transition(StrEnum):
    STILL_PASSING = "still_passing"
    NEWLY_FAILING = "newly_failing"
    RECOVERED = "recovered"
    STILL_FAILING = "still_failing"
    NOT_COMPARABLE = "not_comparable"  # cancelled on either side


class CaseChange(BaseModel):
    case_id: str
    severity: str
    baseline_status: str
    candidate_status: str
    transition: Transition
    candidate_failure_category: str | None = None


class MetricDelta(BaseModel):
    baseline: float | None
    candidate: float | None
    delta: float | None


class Comparison(BaseModel):
    baseline_run_id: str
    candidate_run_id: str
    dataset: str
    same_dataset_version: bool
    compared_cases: int
    excluded_cases: dict[str, list[str]]
    warnings: list[str]
    metrics: dict[str, MetricDelta]
    transitions: dict[str, int]
    newly_failing: list[CaseChange]
    recovered: list[CaseChange]
    baseline_success_interval: tuple[float, float] | None
    candidate_success_interval: tuple[float, float] | None
    baseline_metrics: RunMetrics
    candidate_metrics: RunMetrics


def _ok(s: CaseStatus) -> bool:
    return s == CaseStatus.PASSED


def compare_runs(
    baseline: RunInfo,
    baseline_results: list[CaseResult],
    candidate: RunInfo,
    candidate_results: list[CaseResult],
    *,
    allow_dataset_change: bool = False,
) -> Comparison:
    if baseline.dataset_name != candidate.dataset_name:
        raise IncompatibleRunsError(
            f"runs use different datasets ('{baseline.dataset_name}' vs '{candidate.dataset_name}')"
        )
    same_version = baseline.dataset_content_hash == candidate.dataset_content_hash
    if not same_version and not allow_dataset_change:
        raise IncompatibleRunsError(
            f"dataset content differs (v{baseline.dataset_version} vs v{candidate.dataset_version}); "
            "pass allow_dataset_change to compare only unchanged cases"
        )

    b_ev = baseline.config.get("evaluator_versions", {})
    c_ev = candidate.config.get("evaluator_versions", {})
    changed = sorted(n for n in set(b_ev) & set(c_ev) if b_ev[n] != c_ev[n])
    if changed:
        raise IncompatibleRunsError(
            "evaluator versions differ: " + ", ".join(f"{n} {b_ev[n]} -> {c_ev[n]}" for n in changed)
        )

    b_judge, c_judge = baseline.config.get("judge_fingerprint"), candidate.config.get("judge_fingerprint")
    if b_judge and c_judge and b_judge != c_judge:
        raise IncompatibleRunsError(f"runs were scored by different judges ({b_judge} vs {c_judge})")

    warnings: list[str] = []
    if set(b_ev) != set(c_ev):
        warnings.append(f"evaluator sets differ: baseline={sorted(b_ev)} candidate={sorted(c_ev)}")
    if not same_version:
        warnings.append("dataset versions differ; only cases with identical definitions are compared")

    b_map = {r.case_id: r for r in baseline_results}
    c_map = {r.case_id: r for r in candidate_results}
    excluded: dict[str, list[str]] = {"only_in_baseline": [], "only_in_candidate": [], "definition_changed": []}
    common: list[str] = []
    for cid in sorted(set(b_map) | set(c_map)):
        if cid not in c_map:
            excluded["only_in_baseline"].append(cid)
        elif cid not in b_map:
            excluded["only_in_candidate"].append(cid)
        elif b_map[cid].case_hash != c_map[cid].case_hash:
            excluded["definition_changed"].append(cid)
        else:
            common.append(cid)

    changes: list[CaseChange] = []
    for cid in common:
        b, c = b_map[cid], c_map[cid]
        if CaseStatus.CANCELLED in (b.status, c.status):
            t = Transition.NOT_COMPARABLE
        elif _ok(b.status) and _ok(c.status):
            t = Transition.STILL_PASSING
        elif _ok(b.status):
            t = Transition.NEWLY_FAILING
        elif _ok(c.status):
            t = Transition.RECOVERED
        else:
            t = Transition.STILL_FAILING
        changes.append(
            CaseChange(
                case_id=cid,
                severity=c.severity.value,
                baseline_status=b.status.value,
                candidate_status=c.status.value,
                transition=t,
                candidate_failure_category=c.failure_category.value if c.failure_category else None,
            )
        )

    bm = compute([b_map[c] for c in common])
    cm = compute([c_map[c] for c in common])
    deltas = {}
    for name in COMPARED_METRICS:
        bv, cv = bm.get(name), cm.get(name)
        deltas[name] = MetricDelta(
            baseline=bv, candidate=cv, delta=(cv - bv) if bv is not None and cv is not None else None
        )

    counts = {t.value: 0 for t in Transition}
    for ch in changes:
        counts[ch.transition.value] += 1

    if len(common) < 30:
        warnings.append(
            f"only {len(common)} comparable cases; a change of one case moves rates by "
            f"{100 / max(len(common), 1):.1f} points. Treat rate deltas as indicative."
        )

    return Comparison(
        baseline_run_id=baseline.id,
        candidate_run_id=candidate.id,
        dataset=baseline.dataset_name,
        same_dataset_version=same_version,
        compared_cases=len(common),
        excluded_cases={k: v for k, v in excluded.items() if v},
        warnings=warnings,
        metrics=deltas,
        transitions=counts,
        newly_failing=[c for c in changes if c.transition == Transition.NEWLY_FAILING],
        recovered=[c for c in changes if c.transition == Transition.RECOVERED],
        baseline_success_interval=wilson_interval(bm.passed, bm.executed),
        candidate_success_interval=wilson_interval(cm.passed, cm.executed),
        baseline_metrics=bm,
        candidate_metrics=cm,
    )
