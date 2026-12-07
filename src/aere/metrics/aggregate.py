"""Run-level metrics. Every metric here is computed from stored case results only.

Definitions are documented in docs/metrics.md. Keep the two in sync.
"""

from __future__ import annotations

import math
from collections import Counter, defaultdict
from collections.abc import Sequence

from pydantic import BaseModel

from aere.domain.models import CaseResult, CaseStatus, FailureCategory, Severity
from aere.metrics.classification import ClassificationMetrics, compute_classification


def percentile(values: Sequence[float], p: float) -> float | None:
    """Nearest-rank percentile (no interpolation). ``p`` in (0, 100]."""
    if not values:
        return None
    ordered = sorted(values)
    rank = max(1, math.ceil(p / 100 * len(ordered)))
    return ordered[rank - 1]


def _ratio(num: int, den: int) -> float | None:
    return num / den if den else None


class EvaluatorStats(BaseModel):
    evaluated: int
    passed: int
    failed: int
    errors: int
    pass_rate: float | None
    mean_score: float | None


class RunMetrics(BaseModel):
    total: int
    executed: int
    passed: int
    failed: int
    errored: int
    cancelled: int
    errors_by_category: dict[str, int]
    task_success_rate: float | None
    quality_pass_rate: float | None
    application_error_rate: float | None
    infrastructure_error_rate: float | None
    evaluator_error_rate: float | None
    critical_failures: int
    failures_by_severity: dict[str, int]
    latency_ms_p50: float | None
    latency_ms_p95: float | None
    latency_ms_p99: float | None
    latency_ms_mean: float | None
    latency_samples: int
    retry_rate: float | None
    total_attempts: int
    input_tokens: int
    output_tokens: int
    token_usage_reported_cases: int
    estimated_cost_usd: float | None
    cost_reported_cases: int
    cost_per_successful_task_usd: float | None
    judge_calls: int
    judge_estimated_cost_usd: float | None
    needs_human_review: int
    evaluators: dict[str, EvaluatorStats]
    by_tag: dict[str, dict[str, int]]
    classification: ClassificationMetrics | None = None

    def get(self, name: str) -> float | None:
        value = getattr(self, name, None)
        if isinstance(value, bool) or (not isinstance(value, int | float) and value is not None):
            raise KeyError(f"'{name}' is not a numeric metric")
        return value


def compute(results: Sequence[CaseResult]) -> RunMetrics:
    status = Counter(r.status for r in results)
    passed, failed = status[CaseStatus.PASSED], status[CaseStatus.FAILED]
    errored, cancelled = status[CaseStatus.ERROR], status[CaseStatus.CANCELLED]
    executed = passed + failed + errored
    cat = Counter(r.failure_category.value for r in results if r.status == CaseStatus.ERROR and r.failure_category)

    not_passed = [r for r in results if r.status in (CaseStatus.FAILED, CaseStatus.ERROR)]
    sev = Counter(r.severity.value for r in not_passed)

    lat = [
        r.latency_ms for r in results if r.latency_ms is not None and r.status in (CaseStatus.PASSED, CaseStatus.FAILED)
    ]
    attempts = sum(r.attempts for r in results)
    retried = sum(1 for r in results if r.attempts > 1)

    tok_cases = [r for r in results if r.input_tokens is not None or r.output_tokens is not None]
    cost_cases = [r for r in results if r.estimated_cost_usd is not None]
    total_cost = sum(r.estimated_cost_usd or 0.0 for r in cost_cases) if cost_cases else None

    ev: dict[str, list[tuple[bool | None, float | None]]] = defaultdict(list)
    for r in results:
        for er in r.evaluator_results:
            ev[er.evaluator].append((er.passed, er.score))
    evaluators = {}
    for name, items in sorted(ev.items()):
        p = sum(1 for ok, _ in items if ok is True)
        f = sum(1 for ok, _ in items if ok is False)
        e = sum(1 for ok, _ in items if ok is None)
        scores = [s for ok, s in items if ok is not None and s is not None]
        evaluators[name] = EvaluatorStats(
            evaluated=len(items),
            passed=p,
            failed=f,
            errors=e,
            pass_rate=_ratio(p, p + f),
            mean_score=sum(scores) / len(scores) if scores else None,
        )

    judge_calls = 0
    judge_cost: float | None = 0.0
    review = 0
    for r in results:
        flagged = False
        for er in r.evaluator_results:
            evid = er.evidence
            judge_calls += int(evid.get("judge_calls", 0) or 0)
            if "judge_estimated_cost_usd" in evid:
                c = evid["judge_estimated_cost_usd"]
                judge_cost = None if c is None or judge_cost is None else judge_cost + float(c)
            flagged = flagged or bool(evid.get("needs_human_review"))
        review += flagged

    by_tag: dict[str, Counter[str]] = defaultdict(Counter)
    for r in results:
        for t in r.tags:
            by_tag[t][r.status.value] += 1

    return RunMetrics(
        total=len(results),
        executed=executed,
        passed=passed,
        failed=failed,
        errored=errored,
        cancelled=cancelled,
        errors_by_category=dict(cat),
        task_success_rate=_ratio(passed, executed),
        quality_pass_rate=_ratio(passed, passed + failed),
        application_error_rate=_ratio(cat[FailureCategory.APPLICATION.value], executed),
        infrastructure_error_rate=_ratio(cat[FailureCategory.INFRASTRUCTURE.value], executed),
        evaluator_error_rate=_ratio(cat[FailureCategory.EVALUATOR.value], executed),
        critical_failures=sev[Severity.CRITICAL.value],
        failures_by_severity=dict(sev),
        latency_ms_p50=percentile(lat, 50),
        latency_ms_p95=percentile(lat, 95),
        latency_ms_p99=percentile(lat, 99),
        latency_ms_mean=sum(lat) / len(lat) if lat else None,
        latency_samples=len(lat),
        retry_rate=_ratio(retried, executed),
        total_attempts=attempts,
        input_tokens=sum(r.input_tokens or 0 for r in results),
        output_tokens=sum(r.output_tokens or 0 for r in results),
        token_usage_reported_cases=len(tok_cases),
        estimated_cost_usd=total_cost,
        cost_reported_cases=len(cost_cases),
        cost_per_successful_task_usd=(total_cost / passed) if total_cost is not None and passed else None,
        judge_calls=judge_calls,
        judge_estimated_cost_usd=judge_cost if judge_calls else None,
        needs_human_review=review,
        evaluators=evaluators,
        by_tag={k: dict(v) for k, v in sorted(by_tag.items())},
        classification=compute_classification(results),
    )
