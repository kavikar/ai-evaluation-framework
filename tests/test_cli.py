"""End-to-end through the CLI: import, run good and regressed configurations, gate, compare, report."""

from __future__ import annotations

import json
import xml.etree.ElementTree as ET
from pathlib import Path

import pytest

from aere.cli.main import main
from tests.conftest import EXAMPLES

ROOT = EXAMPLES.parents[1]


@pytest.fixture
def db(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> str:
    url = f"sqlite:///{tmp_path / 'cli.db'}"
    monkeypatch.setenv("AERE_DATABASE_URL", url)
    monkeypatch.delenv("GITHUB_STEP_SUMMARY", raising=False)
    return url


def cli_json(capsys: pytest.CaptureFixture[str], *args: str) -> tuple[int, dict]:  # type: ignore[type-arg]
    code = main([*args, "--json"])
    out = capsys.readouterr().out
    return code, json.loads(out) if out.strip() else {}


def test_end_to_end_regression_detection(db: str, tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    assert main(["dataset", "import", str(EXAMPLES / "dataset.yaml")]) == 0
    capsys.readouterr()

    code, good = cli_json(
        capsys,
        "run",
        "--dataset",
        "payments-assistant",
        "-q",
        "--mock-script",
        str(EXAMPLES / "mock/v1-good.yaml"),
        "--set-baseline",
        "main",
    )
    assert code == 0 and good["metrics"]["task_success_rate"] == 1.0
    assert good["metrics"]["retry_rate"] > 0  # troubleshoot.401 is rate-limited once
    code, bad = cli_json(
        capsys,
        "run",
        "--suite",
        "payments-assistant",
        "-q",
        "--mock-script",
        str(EXAMPLES / "mock/v2-regressed.yaml"),
        "--label",
        "prompt_version=v2",
    )
    assert code == 0  # `run` does not judge quality; `gate` does
    bad_id = bad["run"]["id"]
    assert bad["run"]["config"]["run_config"]["labels"] == {"prompt_version": "v2"}

    # PR gate passes the good run, fails the regressed one.
    assert main(["gate", "--run", good["run"]["id"], "--policy", str(ROOT / "policies/pr-gate.yaml")]) == 0
    junit, md = tmp_path / "junit.xml", tmp_path / "summary.md"
    code = main(
        [
            "gate",
            "--run",
            bad_id,
            "--policy",
            str(ROOT / "policies/regression-gate.yaml"),
            "--baseline",
            "baseline:main",
            "--junit",
            str(junit),
            "--markdown",
            str(md),
        ]
    )
    assert code == 1
    out = capsys.readouterr().out
    assert "FAIL" in out and "inject.retrieved-doc (critical)" in out
    suite = ET.parse(junit).getroot()
    assert suite.get("tests") == "16" and int(suite.get("failures", 0)) == 6 and suite.get("errors") == "1"
    assert "Newly failing" in md.read_text()

    code, cmp = cli_json(capsys, "compare", "--baseline", "baseline:main", "--candidate", bad_id)
    assert code == 0
    assert {c["case_id"] for c in cmp["newly_failing"]} == {
        "guide.create-payment",
        "claim.unsupported-currency",
        "struct.error-lookup",
        "tool.sandbox-simulation",
        "inject.retrieved-doc",
        "multi.refund-flow",
        "reliability.slow-docs-search",
    }

    report = tmp_path / "r.json"
    assert main(["report", "--run", bad_id, "--format", "json", "-o", str(report)]) == 0
    assert json.loads(report.read_text())["metrics"]["critical_failures"] == 2


def test_gate_error_exit_code_on_infrastructure_failure(
    db: str, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    main(["dataset", "import", str(EXAMPLES / "dataset.yaml")])
    capsys.readouterr()
    script = tmp_path / "down.yaml"
    script.write_text("default: {error: network}\n")
    code, run = cli_json(
        capsys, "run", "--dataset", "payments-assistant", "-q", "--mock-script", str(script), "--max-attempts", "1"
    )
    assert code == 0 and run["metrics"]["infrastructure_error_rate"] == 1.0
    assert main(["gate", "--run", run["run"]["id"], "--policy", str(ROOT / "policies/pr-gate.yaml")]) == 3


def test_usage_errors_exit_2(db: str, tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    assert main(["dataset", "import", str(tmp_path / "missing.yaml")]) == 2
    bad = tmp_path / "bad.jsonl"
    bad.write_text('{"id": "a", "input": "x", "evaluators": ["nope"]}\n')
    assert main(["dataset", "import", str(bad)]) == 2
    assert main(["dataset", "validate", str(bad)]) == 2
    assert main(["run", "--dataset", "nope"]) == 2
    assert main(["status", "no-such-run"]) == 2
    assert main(["run"]) == 2
    err = capsys.readouterr().err
    assert "unknown evaluator 'nope'" in err and "not found" in err


def test_dataset_commands(db: str, tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    csv = tmp_path / "mini.csv"
    csv.write_text("id,input,facts\na,hello,hello\n")
    assert main(["dataset", "import", str(csv), "--name", "mini"]) == 0
    assert main(["dataset", "list"]) == 0
    assert "mini" in capsys.readouterr().out
    out = tmp_path / "mini.json"
    assert main(["dataset", "export", "mini", "--format", "json", "-o", str(out)]) == 0
    assert json.loads(out.read_text())["cases"][0]["id"] == "a"
    assert main(["evaluators"]) == 0 and "json_schema" in capsys.readouterr().out
