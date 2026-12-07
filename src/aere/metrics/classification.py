"""Classification metrics computed from ``label_match`` evidence.

Only cases the system answered (status passed or failed) are counted. Provider errors are
reported elsewhere as errors; they are never counted as a wrong label.

Definitions (also in docs/metrics.md):

- accuracy: predicted == expected (strict; accepted alternatives do not count).
- lenient_accuracy: the case passed label_match (expected or an accepted alternative).
- invalid_output_rate: share of answers that broke the contract (not JSON, no label field,
  label outside the allowed set). Invalid answers count as wrong for every recall.
- per label: precision = TP / predicted-as-label (None when never predicted),
  recall = TP / gold-label support, F1 = harmonic mean (0 when either is 0 or None).
- macro_f1: mean F1 over labels with gold support > 0.
- overconfidence_rate: among cases tagged ``ambiguous``, the share answered with
  confidence ``high``. None when no ambiguous case reported a confidence.
"""

from __future__ import annotations

from collections import Counter
from collections.abc import Sequence
from typing import Any

from pydantic import BaseModel

from aere.domain.models import CaseResult, CaseStatus

EVALUATOR = "label_match"
INVALID = "__invalid__"
AMBIGUOUS_TAG = "ambiguous"


class LabelStats(BaseModel):
    support: int
    predicted: int
    true_positive: int
    precision: float | None
    recall: float | None
    f1: float


class ClassificationMetrics(BaseModel):
    cases: int
    not_classified: int
    accuracy: float | None
    lenient_accuracy: float | None
    invalid_outputs: int
    invalid_output_rate: float | None
    macro_f1: float | None
    labels: dict[str, LabelStats]
    confusion: dict[str, dict[str, int]]
    ambiguous_cases: int
    overconfidence_rate: float | None

    def label_metric(self, metric: str, label: str) -> float | None:
        stats = self.labels.get(label)
        if stats is None:
            return None
        value = getattr(stats, metric, None)
        return float(value) if isinstance(value, int | float) else None


def _evidence(result: CaseResult) -> tuple[bool | None, dict[str, Any]] | None:
    for er in result.evaluator_results:
        if er.evaluator == EVALUATOR and "expected" in er.evidence:
            return er.passed, er.evidence
    return None


def compute_classification(results: Sequence[CaseResult]) -> ClassificationMetrics | None:
    """None when the run used no ``label_match`` evaluator."""
    rows: list[tuple[str, str, bool, CaseResult, dict[str, Any]]] = []
    not_classified = 0
    seen_any = False
    for r in results:
        ev = _evidence(r)
        if ev is None:
            continue
        seen_any = True
        if r.status not in (CaseStatus.PASSED, CaseStatus.FAILED):
            not_classified += 1
            continue
        passed, evidence = ev
        predicted = str(evidence["predicted"]) if evidence.get("valid") else INVALID
        rows.append((str(evidence["expected"]), predicted, passed is True, r, evidence))
    if not seen_any:
        # A run where every case errored before evaluation still has no evidence; that is fine.
        return None

    n = len(rows)
    gold = Counter(g for g, _, _, _, _ in rows)
    pred = Counter(p for _, p, _, _, _ in rows if p != INVALID)
    tp = Counter(g for g, p, _, _, _ in rows if g == p)
    all_labels = sorted(set(gold) | set(pred))

    labels: dict[str, LabelStats] = {}
    for label in all_labels:
        precision = tp[label] / pred[label] if pred[label] else None
        recall = tp[label] / gold[label] if gold[label] else None
        f1 = 2 * precision * recall / (precision + recall) if precision and recall else 0.0
        labels[label] = LabelStats(
            support=gold[label],
            predicted=pred[label],
            true_positive=tp[label],
            precision=precision,
            recall=recall,
            f1=f1,
        )

    confusion: dict[str, dict[str, int]] = {}
    for g, p, _, _, _ in rows:
        confusion.setdefault(g, {}).setdefault(p, 0)
        confusion[g][p] += 1

    supported = [s.f1 for s in labels.values() if s.support > 0]
    invalid = sum(1 for _, p, _, _, _ in rows if p == INVALID)

    ambiguous = [e for _, _, _, r, e in rows if AMBIGUOUS_TAG in r.tags]
    with_conf = [e for e in ambiguous if e.get("confidence") is not None]
    over = sum(1 for e in with_conf if str(e["confidence"]).lower() == "high")

    return ClassificationMetrics(
        cases=n,
        not_classified=not_classified,
        accuracy=tp.total() / n if n else None,
        lenient_accuracy=sum(1 for _, _, ok, _, _ in rows if ok) / n if n else None,
        invalid_outputs=invalid,
        invalid_output_rate=invalid / n if n else None,
        macro_f1=sum(supported) / len(supported) if supported else None,
        labels=labels,
        confusion=confusion,
        ambiguous_cases=len(ambiguous),
        overconfidence_rate=over / len(with_conf) if with_conf else None,
    )
