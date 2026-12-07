"""Report writers: JSON (machine), JUnit XML (CI test UIs), Markdown (humans, PR summaries)."""

from __future__ import annotations

import json
import re
import xml.etree.ElementTree as ET
from typing import Any

from aere.compare.compare import Comparison
from aere.domain.models import CaseResult, CaseStatus, RunInfo
from aere.gates.policy import GateResult
from aere.metrics.aggregate import RunMetrics
from aere.metrics.classification import ClassificationMetrics

# Characters that XML 1.0 forbids. Model output can contain them (e.g. ANSI escapes).
_XML_INVALID = re.compile("[\x00-\x08\x0b\x0c\x0e-\x1f\ufffe\uffff]")


def _xml_safe(text: str) -> str:
    return _XML_INVALID.sub("\ufffd", text)


DEMO_NOTE = "Results produced by the deterministic mock provider are synthetic and say nothing about any real model."


def _is_mock(run: RunInfo) -> bool:
    return bool(run.config.get("run_config", {}).get("provider", {}).get("type") == "mock")


def json_report(
    run: RunInfo,
    metrics: RunMetrics,
    results: list[CaseResult],
    gate: GateResult | None = None,
    comparison: Comparison | None = None,
) -> str:
    data: dict[str, Any] = {
        "schema": "aere.report/v1",
        "run": run.model_dump(mode="json"),
        "synthetic_provider": _is_mock(run),
        "metrics": metrics.model_dump(mode="json"),
        "results": [r.model_dump(mode="json") for r in results],
    }
    if gate:
        data["gate"] = gate.model_dump(mode="json")
    if comparison:
        data["comparison"] = comparison.model_dump(mode="json", exclude={"baseline_metrics", "candidate_metrics"})
    return json.dumps(data, indent=2, ensure_ascii=False)


def junit_report(run: RunInfo, metrics: RunMetrics, results: list[CaseResult]) -> str:
    suite = ET.Element(
        "testsuite",
        {
            "name": f"aere.{run.dataset_name}",
            "tests": str(metrics.total),
            "failures": str(metrics.failed),
            "errors": str(metrics.errored),
            "skipped": str(metrics.cancelled),
            "time": f"{sum((r.latency_ms or 0) for r in results) / 1000:.3f}",
            "timestamp": (run.started_at or run.created_at).isoformat(),
        },
    )
    props = ET.SubElement(suite, "properties")
    for k, v in (
        ("run_id", run.id),
        ("dataset_version", str(run.dataset_version)),
        ("dataset_content_hash", run.dataset_content_hash),
        ("synthetic_provider", str(_is_mock(run)).lower()),
    ):
        ET.SubElement(props, "property", {"name": k, "value": v})
    for r in results:
        tc = ET.SubElement(
            suite,
            "testcase",
            {
                "classname": f"aere.{run.dataset_name}.{r.severity.value}",
                "name": _xml_safe(r.case_id),
                "time": f"{(r.latency_ms or 0) / 1000:.3f}",
            },
        )
        if r.status == CaseStatus.FAILED:
            failed = [e for e in r.evaluator_results if e.passed is False]
            msg = "; ".join(f"{e.evaluator}: {e.reason}" for e in failed)
            el = ET.SubElement(tc, "failure", {"message": _xml_safe(msg[:1000]), "type": "quality"})
            el.text = _xml_safe(
                "\n".join(
                    f"{e.evaluator} v{e.evaluator_version}: {e.reason}\n  evidence: {json.dumps(e.evidence)}"
                    for e in failed
                )
                + (f"\n--- output ---\n{r.output}" if r.output else "")
            )
        elif r.status == CaseStatus.ERROR:
            msg = r.error.message if r.error else "; ".join(e.error or "" for e in r.evaluator_results if e.error)
            el = ET.SubElement(
                tc,
                "error",
                {"message": _xml_safe(msg[:1000]), "type": r.failure_category.value if r.failure_category else "error"},
            )
            el.text = _xml_safe(msg)
        elif r.status == CaseStatus.CANCELLED:
            ET.SubElement(tc, "skipped", {"message": "cancelled"})
    ET.indent(suite)
    return '<?xml version="1.0" encoding="UTF-8"?>\n' + ET.tostring(suite, encoding="unicode") + "\n"


def _pct(v: float | None) -> str:
    return "n/a" if v is None else f"{v * 100:.1f}%"


def _f2(v: float | None) -> str:
    return "n/a" if v is None else f"{v:.2f}"


def _num(v: float | None, unit: str = "") -> str:
    return "n/a" if v is None else f"{v:,.1f}{unit}"


def classification_section(c: ClassificationMetrics) -> list[str]:
    """Per-label scores and a confusion matrix (rows = expected, columns = predicted)."""
    lines = [
        "### Classification",
        "",
        f"Cases classified: {c.cases} (not classified: {c.not_classified}) · accuracy {_pct(c.accuracy)} · "
        f"lenient accuracy {_pct(c.lenient_accuracy)} · macro F1 {_f2(c.macro_f1)} · "
        f"invalid outputs {c.invalid_outputs} ({_pct(c.invalid_output_rate)}) · "
        f"overconfident on ambiguous cases {_pct(c.overconfidence_rate)} of {c.ambiguous_cases}",
        "",
        "| Label | Support | Predicted | Precision | Recall | F1 |",
        "|---|---|---|---|---|---|",
    ]
    for name, s in c.labels.items():
        lines.append(f"| {name} | {s.support} | {s.predicted} | {_pct(s.precision)} | {_pct(s.recall)} | {_f2(s.f1)} |")
    columns = sorted({p for row in c.confusion.values() for p in row} | set(c.confusion))
    lines += ["", "Confusion matrix (rows: expected, columns: predicted)", ""]
    lines.append("| expected \\ predicted | " + " | ".join(columns) + " |")
    lines.append("|---" * (len(columns) + 1) + "|")
    for g in sorted(c.confusion):
        row = c.confusion[g]
        lines.append(f"| {g} | " + " | ".join(str(row.get(col, 0) or "·") for col in columns) + " |")
    lines.append("")
    return lines


def markdown_report(
    run: RunInfo,
    metrics: RunMetrics,
    results: list[CaseResult],
    gate: GateResult | None = None,
    comparison: Comparison | None = None,
    max_failures: int = 20,
) -> str:
    lines = [f"## AERE run `{run.id[:8]}` — {run.dataset_name} v{run.dataset_version}", ""]
    if gate:
        icon = {"PASS": "✅", "FAIL": "❌", "ERROR": "⚠️"}[gate.outcome.value]
        lines += [f"**Quality gate `{gate.policy}`: {icon} {gate.outcome.value}** — {gate.summary}", ""]
    if _is_mock(run):
        lines += [f"> {DEMO_NOTE}", ""]
    m = metrics
    cost = "n/a (no pricing configured)" if m.estimated_cost_usd is None else f"${m.estimated_cost_usd:.4f}"
    lines += [
        "| Metric | Value |",
        "|---|---|",
        f"| Status | {run.status.value} |",
        f"| Cases (passed / failed / error / cancelled) | {m.passed} / {m.failed} / {m.errored} / {m.cancelled} |",
        f"| Task success rate | {_pct(m.task_success_rate)} |",
        f"| Quality pass rate | {_pct(m.quality_pass_rate)} |",
        f"| Critical failures | {m.critical_failures} |",
        f"| Errors by category | {', '.join(f'{k}: {v}' for k, v in m.errors_by_category.items()) or 'none'} |",
        f"| Latency p50 / p95 / p99 | {_num(m.latency_ms_p50, ' ms')} / {_num(m.latency_ms_p95, ' ms')} / "
        f"{_num(m.latency_ms_p99, ' ms')} |",
        f"| Tokens in / out | {m.input_tokens:,} / {m.output_tokens:,} |",
        f"| Estimated cost | {cost} |",
        "",
    ]
    if m.classification is not None:
        lines += classification_section(m.classification)
    if gate:
        lines += ["### Gate checks", "", "| Check | Result | Detail |", "|---|---|---|"]
        lines += [
            f"| {c.name} | {c.outcome if isinstance(c.outcome, str) else c.outcome.value} | {c.message} |"
            for c in gate.checks
        ]
        lines.append("")
    if comparison:
        lines += [
            f"### Compared with baseline `{comparison.baseline_run_id[:8]}` ({comparison.compared_cases} cases)",
            "",
        ]
        lines += ["| Metric | Baseline | Candidate | Delta |", "|---|---|---|---|"]
        for name in (
            "task_success_rate",
            "quality_pass_rate",
            "critical_failures",
            "latency_ms_p95",
            "estimated_cost_usd",
        ):
            d = comparison.metrics[name]
            if name.endswith("_rate"):
                delta = "n/a" if d.delta is None else f"{d.delta * 100:+.1f} pts"
                lines.append(f"| {name} | {_pct(d.baseline)} | {_pct(d.candidate)} | {delta} |")
            else:
                lines.append(f"| {name} | {_num(d.baseline)} | {_num(d.candidate)} | {_num(d.delta)} |")
        lines.append("")
        if comparison.newly_failing:
            lines.append(
                "**Newly failing:** " + ", ".join(f"`{c.case_id}` ({c.severity})" for c in comparison.newly_failing)
            )
        if comparison.recovered:
            lines.append("**Recovered:** " + ", ".join(f"`{c.case_id}`" for c in comparison.recovered))
        lines += [f"> {w}" for w in comparison.warnings]
        lines.append("")
    bad = [r for r in results if r.status in (CaseStatus.FAILED, CaseStatus.ERROR)]
    if bad:
        lines += ["### Failing cases", "", "| Case | Severity | Status | Reason |", "|---|---|---|---|"]
        for r in bad[:max_failures]:
            if r.status == CaseStatus.FAILED:
                reason = "; ".join(f"{e.evaluator}: {e.reason}" for e in r.evaluator_results if e.passed is False)
            else:
                cat = r.failure_category.value if r.failure_category else "error"
                reason = f"{cat}: {r.error.message if r.error else 'evaluator error'}"
            reason = reason.replace("|", "\\|").replace("\n", " ")[:200]
            lines.append(f"| `{r.case_id}` | {r.severity.value} | {r.status.value} | {reason} |")
        if len(bad) > max_failures:
            lines.append(f"\n…and {len(bad) - max_failures} more.")
    return "\n".join(lines) + "\n"
