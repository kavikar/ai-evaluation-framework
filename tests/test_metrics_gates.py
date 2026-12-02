from __future__ import annotations

import xml.etree.ElementTree as ET
from datetime import UTC, datetime
from typing import Any

import pytest

from aere.compare.compare import IncompatibleRunsError, Transition, compare_runs
from aere.domain.models import (
    CaseResult,
    CaseStatus,
    ErrorInfo,
    EvaluatorResult,
    FailureCategory,
    RunInfo,
    RunStatus,
    Severity,
)
from aere.gates.policy import GatePolicy, Outcome, evaluate_gate
from aere.metrics.aggregate import compute, percentile
from aere.metrics.stats import wilson_interval
from aere.reporting.reports import json_report, junit_report, markdown_report


def res(
    cid: str,
    status: str,
    cat: str | None = None,
    sev: str = "medium",
    lat: float | None = 100.0,
    ev: list[tuple[str, bool | None]] | None = None,
    attempts: int = 1,
    tags: list[str] | None = None,
    h: str = "h",
    cost: float | None = None,
) -> CaseResult:
    return CaseResult(
        run_id="r",
        case_id=cid,
        case_hash=h + cid,
        status=CaseStatus(status),
        failure_category=FailureCategory(cat) if cat else None,
        severity=Severity(sev),
        latency_ms=lat,
        attempts=attempts,
        tags=tags or [],
        estimated_cost_usd=cost,
        input_tokens=10,
        output_tokens=5,
        evaluator_results=[
            EvaluatorResult(evaluator=n, evaluator_version="1.0.0", passed=p, score=1.0 if p else 0.0)
            for n, p in (ev or [])
        ],
        error=ErrorInfo(kind="x", message="boom") if status == "error" else None,
    )


def run_info(
    rid: str = "r",
    status: RunStatus = RunStatus.COMPLETED,
    chash: str = "c",
    ev: dict[str, str] | None = None,
    provider: str = "mock",
) -> RunInfo:
    return RunInfo(
        id=rid,
        status=status,
        dataset_name="demo",
        dataset_version=1,
        dataset_version_id="v",
        dataset_content_hash=chash,
        total_cases=0,
        created_at=datetime.now(UTC),
        config={"evaluator_versions": ev or {"contains_all": "1.0.0"}, "run_config": {"provider": {"type": provider}}},
    )


def test_percentile_nearest_rank() -> None:
    vals = [float(v) for v in range(1, 101)]
    assert percentile(vals, 50) == 50 and percentile(vals, 95) == 95 and percentile(vals, 99) == 99
    assert percentile([5.0], 99) == 5.0 and percentile([], 50) is None
    assert percentile([1.0, 2.0, 3.0, 4.0], 50) == 2.0


def test_compute_rates_and_categories() -> None:
    results = [
        res("a", "passed", ev=[("contains_all", True)], tags=["security"], cost=0.01),
        res("b", "failed", "quality", sev="critical", ev=[("contains_all", False)], tags=["security"], cost=0.01),
        res("c", "error", "application", lat=None, attempts=3),
        res("d", "error", "infrastructure", lat=None),
        res("e", "cancelled", lat=None, attempts=0),
    ]
    m = compute(results)
    assert (m.total, m.executed, m.passed, m.failed, m.errored, m.cancelled) == (5, 4, 1, 1, 2, 1)
    assert m.task_success_rate == 0.25 and m.quality_pass_rate == 0.5
    assert m.application_error_rate == 0.25 and m.infrastructure_error_rate == 0.25
    assert m.critical_failures == 1 and m.retry_rate == 0.25
    assert m.latency_samples == 2  # errors excluded from latency
    assert m.estimated_cost_usd == pytest.approx(0.02) and m.cost_per_successful_task_usd == pytest.approx(0.02)
    assert m.evaluators["contains_all"].pass_rate == 0.5
    assert m.by_tag["security"] == {"passed": 1, "failed": 1}
    assert compute([]).task_success_rate is None


def test_wilson_interval() -> None:
    lo, hi = wilson_interval(15, 16) or (0, 0)
    assert lo == pytest.approx(0.7167, abs=1e-3) and hi == pytest.approx(0.9889, abs=1e-3)
    lo, hi = wilson_interval(16, 16) or (0, 0)
    assert lo == pytest.approx(0.8064, abs=1e-3) and hi == 1.0
    assert wilson_interval(0, 0) is None


POLICY = GatePolicy.model_validate(
    {
        "name": "t",
        "thresholds": [
            {"metric": "task_success_rate", "min": 0.9},
            {"metric": "critical_failures", "max": 0},
            {"metric": "evaluator_pass_rate", "evaluator": "contains_all", "min": 1.0},
            {"metric": "latency_ms_p95", "max": 50, "level": "warn"},
        ],
    }
)


def test_gate_pass_warn_fail() -> None:
    good = [res(c, "passed", ev=[("contains_all", True)]) for c in "abcdefghij"]
    g = evaluate_gate(POLICY, run_info(), compute(good))
    assert g.outcome == Outcome.PASS and g.exit_code == 0
    assert any(c.outcome == "WARN" for c in g.checks)  # latency 100 > 50, warn only
    bad = [*good[:-1], res("z", "failed", "quality", sev="critical", ev=[("contains_all", False)])]
    g = evaluate_gate(POLICY, run_info(), compute(bad))
    assert g.outcome == Outcome.FAIL and g.exit_code == 1
    assert {c.name for c in g.checks if c.outcome == Outcome.FAIL} == {
        "critical_failures",
        "evaluator_pass_rate[contains_all]",
    }


def test_gate_error_on_infrastructure_and_incomplete_run() -> None:
    results = [res("a", "passed", ev=[("contains_all", True)]), res("b", "error", "infrastructure", lat=None)]
    g = evaluate_gate(POLICY, run_info(), compute(results))
    assert g.outcome == Outcome.ERROR and g.exit_code == 3
    g = evaluate_gate(POLICY, run_info(status=RunStatus.CANCELLED), compute(results[:1]))
    assert g.outcome == Outcome.ERROR
    g = evaluate_gate(POLICY, run_info(), compute([]))
    assert g.outcome == Outcome.ERROR


def test_gate_missing_metric_policy() -> None:
    results = [res("a", "passed", lat=None, ev=[("contains_all", True)])]
    p = GatePolicy.model_validate({"thresholds": [{"metric": "latency_ms_p95", "max": 10}]})
    assert evaluate_gate(p, run_info(), compute(results)).outcome == Outcome.ERROR
    p.on_missing_metric = "skip"
    assert evaluate_gate(p, run_info(), compute(results)).outcome == Outcome.PASS
    unknown = GatePolicy.model_validate({"thresholds": [{"metric": "not_a_metric", "min": 1}]})
    assert evaluate_gate(unknown, run_info(), compute(results)).outcome == Outcome.ERROR


@pytest.mark.parametrize(
    "bad",
    [
        {"thresholds": [{"metric": "x"}]},
        {"thresholds": [{"metric": "evaluator_pass_rate", "min": 1}]},
        {"version": 2},
        {"unknown_key": 1},
    ],
)
def test_policy_validation(bad: dict[str, Any]) -> None:
    with pytest.raises(ValueError):
        GatePolicy.model_validate(bad)


def test_compare_transitions_and_regression_gate() -> None:
    base = [res("a", "passed"), res("b", "passed", sev="critical"), res("c", "failed", "quality"), res("d", "passed")]
    cand = [
        res("a", "passed"),
        res("b", "failed", "quality", sev="critical"),
        res("c", "passed"),
        res("d", "cancelled"),
    ]
    cmp = compare_runs(run_info("b1"), base, run_info("c1"), cand)
    assert cmp.transitions[Transition.STILL_PASSING] == 1
    assert [c.case_id for c in cmp.newly_failing] == ["b"] and [c.case_id for c in cmp.recovered] == ["c"]
    assert cmp.transitions[Transition.NOT_COMPARABLE] == 1
    assert any("comparable cases" in w for w in cmp.warnings)
    policy = GatePolicy.model_validate(
        {"regression": {"max_decrease": {"task_success_rate": 0.02}, "block_new_failures_with_severity": ["critical"]}}
    )
    g = evaluate_gate(policy, run_info("c1"), compute(cand), cmp)
    assert g.outcome == Outcome.FAIL
    assert evaluate_gate(policy, run_info("c1"), compute(cand), None).outcome == Outcome.ERROR


def test_compare_refuses_incompatible_runs() -> None:
    r = [res("a", "passed")]
    with pytest.raises(IncompatibleRunsError, match="dataset content differs"):
        compare_runs(run_info(chash="x"), r, run_info(chash="y"), r)
    with pytest.raises(IncompatibleRunsError, match="evaluator versions differ"):
        compare_runs(run_info(ev={"contains_all": "1.0.0"}), r, run_info(ev={"contains_all": "2.0.0"}), r)
    other = run_info().model_copy(update={"dataset_name": "other"})
    with pytest.raises(IncompatibleRunsError, match="different datasets"):
        compare_runs(run_info(), r, other, r)


def test_compare_with_dataset_change_uses_unchanged_cases_only() -> None:
    base = [res("a", "passed"), res("b", "passed"), res("old", "passed")]
    cand = [res("a", "passed"), res("b", "failed", "quality", h="changed"), res("new", "passed")]
    cmp = compare_runs(run_info(chash="x"), base, run_info(chash="y"), cand, allow_dataset_change=True)
    assert cmp.compared_cases == 1
    assert cmp.excluded_cases == {
        "only_in_baseline": ["old"],
        "only_in_candidate": ["new"],
        "definition_changed": ["b"],
    }


def test_reports_are_well_formed_and_escaped() -> None:
    results = [
        res("a", "passed", ev=[("contains_all", True)]),
        res("b<&>", "failed", "quality", ev=[("contains_all", False)]),
        res("c", "error", "application", lat=None),
        res("d", "cancelled", lat=None),
    ]
    results[1].output = "<script>alert(1)</script> ]]> & \x1b"
    run, m = run_info(), compute(results)
    root = ET.fromstring(junit_report(run, m, results).split("\n", 1)[1])
    assert (
        root.get("tests") == "4"
        and root.get("failures") == "1"
        and root.get("errors") == "1"
        and root.get("skipped") == "1"
    )
    names = [tc.get("name") for tc in root.iter("testcase")]
    assert "b<&>" in names
    assert root.find(".//property[@name='synthetic_provider']").get("value") == "true"  # type: ignore[union-attr]
    md = markdown_report(run, m, results)
    assert "synthetic" in md and "`b<&>`" in md
    import json

    data = json.loads(json_report(run, m, results))
    assert data["schema"] == "aere.report/v1" and data["synthetic_provider"] is True and len(data["results"]) == 4
