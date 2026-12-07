"""label_match evaluator, classification metrics, gate thresholds and the Markdown section."""

from __future__ import annotations

from typing import Any

import pytest

from aere.domain.models import (
    CaseResult,
    CaseStatus,
    EvaluatorResult,
    ProviderResponse,
    TestCase,
)
from aere.evaluators.base import EvalContext
from aere.evaluators.registry import default_registry
from aere.gates.policy import Threshold, _metric_value
from aere.metrics.aggregate import compute
from aere.metrics.classification import INVALID, compute_classification
from aere.reporting.reports import classification_section

REG = default_registry()
LABELS = ["product_defect", "blocked", "flaky", "unknown"]


def _eval(output: str, gold: str, metadata: dict[str, Any] | None = None, **params: Any) -> EvaluatorResult:
    case = TestCase(id="c", input="q", expected={"output": gold}, metadata=metadata or {})
    ctx = EvalContext(case=case, response=ProviderResponse(output=output), params={"labels": LABELS, **params})
    return REG.get("label_match").evaluate(ctx)


def test_label_match_reads_field_and_confidence() -> None:
    r = _eval('{"category": "flaky", "confidence": "low"}', "flaky", field="category")
    assert r.passed is True
    assert r.evidence["predicted"] == "flaky"
    assert r.evidence["confidence"] == "low"
    assert r.evidence["valid"] is True


@pytest.mark.parametrize(
    ("output", "reason"),
    [
        ("not json", "not_json"),
        ('{"other": 1}', "missing_field"),
        ('["x"]', "missing_field"),
        ('{"label": "x"}', "unknown_label"),
    ],
)
def test_label_match_contract_violations_are_failures_not_errors(output: str, reason: str) -> None:
    r = _eval(output, "blocked")
    assert r.passed is False and r.error is None
    assert r.evidence["valid"] is False
    assert r.evidence["invalid_reason"] == reason


def test_label_match_accepts_listed_alternatives() -> None:
    r = _eval('{"label": "unknown"}', "flaky", metadata={"acceptable_labels": ["unknown"]})
    assert r.passed is True
    assert "accepted alternative" in r.reason


@pytest.mark.parametrize(
    ("gold", "metadata", "params", "message"),
    [
        ("blocked", {}, {"labels": None}, "params.labels"),
        ("nope", {}, {}, "not in params.labels"),
        ("blocked", {"acceptable_labels": ["nope"]}, {}, "acceptable_labels"),
    ],
)
def test_label_match_configuration_errors(
    gold: str, metadata: dict[str, Any], params: dict[str, Any], message: str
) -> None:
    r = _eval('{"label": "blocked"}', gold, metadata=metadata, **params)
    assert r.passed is None
    assert r.error is not None and message in r.error


def _result(
    case_id: str,
    gold: str,
    predicted: str | None,
    *,
    tags: list[str] | None = None,
    confidence: str | None = None,
    status: CaseStatus | None = None,
    acceptable: list[str] | None = None,
) -> CaseResult:
    valid = predicted is not None
    ok = valid and (predicted == gold or predicted in (acceptable or []))
    ev = EvaluatorResult(
        evaluator="label_match",
        evaluator_version="1.0.0",
        passed=ok,
        score=1.0 if ok else 0.0,
        evidence={
            "expected": gold,
            "predicted": predicted,
            "valid": valid,
            "confidence": confidence,
            "acceptable": acceptable or [],
        },
    )
    return CaseResult(
        run_id="r",
        case_id=case_id,
        case_hash="h",
        status=status or (CaseStatus.PASSED if ok else CaseStatus.FAILED),
        evaluator_results=[ev],
        tags=tags or [],
    )


def _sample() -> list[CaseResult]:
    return [
        _result("1", "product_defect", "product_defect"),
        _result("2", "product_defect", "blocked"),
        _result("3", "blocked", "blocked"),
        _result("4", "blocked", "product_defect"),
        _result("5", "flaky", "flaky"),
        _result("6", "flaky", None),  # invalid output
        _result("7", "unknown", "unknown", tags=["ambiguous"], confidence="low"),
        _result("8", "unknown", "flaky", tags=["ambiguous"], confidence="high", acceptable=["flaky"]),
        _result("9", "blocked", None, status=CaseStatus.ERROR),  # provider error: not classified
    ]


def test_classification_metrics_hand_computed() -> None:
    c = compute_classification(_sample())
    assert c is not None
    assert c.cases == 8 and c.not_classified == 1
    assert c.accuracy == pytest.approx(4 / 8)
    assert c.lenient_accuracy == pytest.approx(5 / 8)  # case 8 is an accepted alternative
    assert c.invalid_outputs == 1 and c.invalid_output_rate == pytest.approx(1 / 8)
    pd = c.labels["product_defect"]
    assert (pd.support, pd.predicted, pd.true_positive) == (2, 2, 1)
    assert pd.precision == pytest.approx(0.5) and pd.recall == pytest.approx(0.5) and pd.f1 == pytest.approx(0.5)
    fl = c.labels["flaky"]  # 1 of 2 correct, predicted twice (cases 5 and 8)
    assert fl.precision == pytest.approx(0.5) and fl.recall == pytest.approx(0.5)
    un = c.labels["unknown"]
    assert un.precision == pytest.approx(1.0) and un.recall == pytest.approx(0.5)
    assert un.f1 == pytest.approx(2 * 1.0 * 0.5 / 1.5)
    assert c.macro_f1 == pytest.approx((0.5 + 0.5 + 0.5 + 2 / 3) / 4)
    assert c.confusion["flaky"] == {"flaky": 1, INVALID: 1}
    assert c.confusion["product_defect"] == {"product_defect": 1, "blocked": 1}
    assert c.ambiguous_cases == 2 and c.overconfidence_rate == pytest.approx(0.5)


def test_label_never_predicted_has_no_precision_and_zero_f1() -> None:
    c = compute_classification([_result("1", "blocked", "flaky"), _result("2", "flaky", "flaky")])
    assert c is not None
    assert c.labels["blocked"].precision is None
    assert c.labels["blocked"].f1 == 0.0


def test_no_label_match_means_no_classification_block() -> None:
    plain = CaseResult(run_id="r", case_id="x", case_hash="h", status=CaseStatus.PASSED)
    assert compute([plain]).classification is None


def test_gate_reads_classification_metrics() -> None:
    m = compute(_sample())
    assert _metric_value(Threshold(metric="classification_macro_f1", min=0.5), m) == pytest.approx(
        m.classification.macro_f1 if m.classification else -1
    )
    assert _metric_value(
        Threshold(metric="classification_label_precision", label="product_defect", min=0.9), m
    ) == pytest.approx(0.5)
    assert _metric_value(Threshold(metric="classification_label_recall", label="missing", min=0.9), m) is None
    with pytest.raises(ValueError, match="needs 'label'"):
        Threshold(metric="classification_label_recall", min=0.5)


def test_markdown_section_has_matrix() -> None:
    c = compute_classification(_sample())
    assert c is not None
    text = "\n".join(classification_section(c))
    assert "### Classification" in text
    # columns sorted: __invalid__, blocked, flaky, product_defect, unknown
    assert "| product_defect | · | 1 | · | 1 | · |" in text
    assert INVALID in text
