"""The failure-triage example: records validate, generated files are fresh, the pipeline runs.

Everything here uses the deterministic mock provider. It proves the pipeline and the
metrics, not the quality of any model.
"""

from __future__ import annotations

import importlib.util
import json
from pathlib import Path
from types import ModuleType

import pytest
import yaml

from aere.cli.main import main
from tests.conftest import EXAMPLES

TRIAGE = EXAMPLES.parent / "failure-triage"


def _load(name: str) -> ModuleType:
    spec = importlib.util.spec_from_file_location(name, TRIAGE / f"{name}.py")
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


@pytest.fixture
def db(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("AERE_DATABASE_URL", f"sqlite:///{tmp_path / 'triage.db'}")
    monkeypatch.delenv("GITHUB_STEP_SUMMARY", raising=False)


def test_records_validate_and_dataset_is_fresh() -> None:
    build = _load("build_dataset")
    entries = build.load_entries()
    assert build.validate(entries) == []
    assert (TRIAGE / "dataset.yaml").read_text(encoding="utf-8") == build.render(build.build(entries))
    labels = {e["label"] for e in entries}
    assert labels == set(build.LABELS), "every label needs at least one case"
    assert any("ambiguous" in e.get("tags", []) for e in entries)


def test_invalid_record_is_reported() -> None:
    build = _load("build_dataset")
    bad = [{"id": "x", "label": "nope", "rationale": "", "record": {"test": {"id": "t"}}}]
    problems = "\n".join(build.validate(bad))
    assert "not in" in problems and "missing rationale" in problems and "required property" in problems


def test_rules_baseline_never_reads_the_label() -> None:
    rules = _load("rules_baseline")
    doc = yaml.safe_load((TRIAGE / "dataset.yaml").read_text(encoding="utf-8"))
    script = yaml.safe_load((TRIAGE / "mock/rules-baseline.yaml").read_text(encoding="utf-8"))
    for case in doc["cases"]:
        record = json.loads(case["messages"][-1]["content"])
        assert "label" not in json.dumps(record["outcome"])  # the gold label is not in the record
        label, confidence, reason = rules.classify(record)
        assert json.loads(script["responses"][case["id"]]) == {
            "label": label,
            "confidence": confidence,
            "reason": reason,
        }, "mock/rules-baseline.yaml is stale: run rules_baseline.py"


def _run(capsys: pytest.CaptureFixture[str], script: str) -> dict:  # type: ignore[type-arg]
    assert main(["run", "--dataset", "failure-triage", "-q", "--mock-script", str(TRIAGE / script), "--json"]) == 0
    return json.loads(capsys.readouterr().out)  # type: ignore[no-any-return]


def test_pipeline_metrics_and_gate(db: None, capsys: pytest.CaptureFixture[str], tmp_path: Path) -> None:
    assert main(["dataset", "import", str(TRIAGE / "dataset.yaml")]) == 0
    capsys.readouterr()
    policy = str(TRIAGE / "policy.yaml")

    naive = _run(capsys, "mock/naive-all-defect.yaml")
    c = naive["metrics"]["classification"]
    assert c["cases"] == 35 and c["invalid_outputs"] == 0
    assert c["labels"]["product_defect"]["precision"] == pytest.approx(7 / 35)
    assert c["labels"]["product_defect"]["recall"] == 1.0
    assert c["overconfidence_rate"] == 1.0
    assert main(["gate", "--run", naive["run"]["id"], "--policy", policy]) == 1
    capsys.readouterr()

    rules = _run(capsys, "mock/rules-baseline.yaml")
    rc = rules["metrics"]["classification"]
    assert rc["macro_f1"] > c["macro_f1"]
    md = tmp_path / "report.md"
    assert main(["report", "--run", rules["run"]["id"], "--format", "markdown", "-o", str(md)]) == 0
    text = md.read_text(encoding="utf-8")
    assert "### Classification" in text and "Confusion matrix" in text
