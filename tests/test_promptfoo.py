"""Promptfoo bridge: export mapping, provider shim, results import, and (opt-in) a real Promptfoo round trip."""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest
import yaml

from aere.domain.models import CaseStatus, ExecutionLimits, FailureCategory, ProviderConfig
from aere.integrations import promptfoo as pf
from aere.integrations.promptfoo_provider import call_api
from aere.services import Services
from tests.conftest import EXAMPLES, small_doc

GOOD_SCRIPT = str(EXAMPLES / "mock" / "v1-good.yaml")


def export(svc: Services, out: Path, prompts: dict[str, str] | None = None, **provider: Any) -> pf.ExportReport:
    info, doc = svc.repo.get_dataset("payments-assistant")
    cfg = ProviderConfig(type="mock", options={"script_file": GOOD_SCRIPT, **provider})
    return pf.export_config(doc, info, cfg, out, prompts, ExecutionLimits(backoff_base_seconds=0))


@pytest.fixture
def svc(sqlite_services: Services) -> Services:
    from aere.datasets.loader import load_file

    sqlite_services.import_dataset(load_file(EXAMPLES / "dataset.yaml"), actor="t")
    return sqlite_services


def test_export_maps_deterministic_checks_and_reports_the_rest(svc: Services, tmp_path: Path) -> None:
    report = export(svc, tmp_path)
    cfg = yaml.safe_load(report.config_path.read_text())
    tests = {t["description"]: t for t in cfg["tests"]}
    assert report.exported_cases == 15 and report.skipped_cases == ["tool.sandbox-simulation"]
    assert report.skipped_checks["authz.other-merchant"] == ["tool_calls", "refusal"]
    create = tests["guide.create-payment"]["assert"]
    assert {"type": "icontains", "value": "POST /v2/payments", "metric": "contains_all"} in create
    assert {"type": "not-icontains", "value": "/v1/charges", "metric": "not_contains"} in create
    assert tests["struct.error-lookup"]["assert"][0]["type"] == "is-json"
    assert tests["guide.create-payment"]["metadata"]["severity"] == "high"
    header = report.config_path.read_text().split("\n")
    assert any("PROMPTFOO_DISABLE_TELEMETRY=1" in line for line in header)
    assert any("PROMPTFOO_DISABLE_REMOTE_GENERATION=true" in line for line in header)
    assert (tmp_path / "aere_provider.py").read_text().startswith("from aere.integrations.promptfoo_provider")
    manifest = json.loads((tmp_path / pf.MANIFEST).read_text())
    assert manifest["dataset_version"] == 1 and len(manifest["case_hashes"]) == 15


def test_export_rejects_bad_prompts(svc: Services, tmp_path: Path) -> None:
    with pytest.raises(pf.PromptfooError, match="must contain"):
        export(svc, tmp_path, {"v1": "no placeholder"})
    with pytest.raises(pf.PromptfooError, match="label"):
        export(svc, tmp_path, {"bad label!": "{{input}}"})


def test_exact_match_export_normalises_like_aere(tmp_path: Path, sqlite_services: Services) -> None:
    sqlite_services.import_dataset(
        small_doc(cases=[{"id": "x", "input": "q", "expected": {"output": "Card  Declined"}}]), actor="t"
    )
    info, doc = sqlite_services.repo.get_dataset("demo")
    r = pf.export_config(doc, info, ProviderConfig(type="mock"), tmp_path)
    js = yaml.safe_load(r.config_path.read_text())["tests"][0]["assert"][0]
    assert js["type"] == "javascript" and '"card declined"' in js["value"]


def provider_options(**opts: Any) -> dict[str, Any]:
    return {
        "config": {
            "aere_provider": {"type": "mock", "options": opts},
            "aere_limits": {"backoff_base_seconds": 0, "max_attempts": 3},
        }
    }


def test_shim_retries_like_the_runner_and_normalises_errors() -> None:
    # First attempt is rate-limited; the shim must retry (Promptfoo would otherwise back off indefinitely).
    out = call_api(
        "hi", provider_options(fail_first_attempts={"c": 1}, responses={"c": "ok"}), {"vars": {"aere_case_id": "c"}}
    )
    assert out["output"] == "ok" and out["tokenUsage"]["total"] > 0
    out = call_api("hi", provider_options(default={"error": "network"}), {"vars": {"aere_case_id": "c"}})
    assert out["error"].startswith("aere:network:")
    out = call_api(
        "hi",
        provider_options(responses={"c": {"output": "x", "tool_calls": [{"name": "t"}]}}),
        {"vars": {"aere_case_id": "c"}},
    )
    assert out["metadata"]["tool_calls"][0]["name"] == "t"


def results_row(cid: str, label: str, passed: bool = True, error: str | None = None) -> dict[str, Any]:
    row: dict[str, Any] = {
        "prompt": {"raw": "{{input}}", "label": label},
        "promptIdx": 0 if label == "a" else 1,
        "testCase": {"vars": {"aere_case_id": cid}},
        "latencyMs": 12,
        "cost": 0,
        "response": {"output": "out", "tokenUsage": {"prompt": 3, "completion": 4}},
    }
    if error:
        row.update(failureReason=2, error=error, response={})
    else:
        row["gradingResult"] = {
            "pass": passed,
            "componentResults": [
                {
                    "pass": True,
                    "score": 1,
                    "reason": "ok",
                    "assertion": {"type": "icontains", "metric": "contains_all"},
                },
                {
                    "pass": passed,
                    "score": 1 if passed else 0,
                    "reason": "nope",
                    "assertion": {"type": "not-icontains", "metric": "not_contains"},
                },
            ],
        }
        row["failureReason"] = 0 if passed else 1
    return row


def write_results(path: Path, rows: list[dict[str, Any]]) -> Path:
    path.write_text(json.dumps({"evalId": "e1", "results": {"version": 3, "results": rows}, "config": {}}))
    return path


def test_import_creates_one_run_per_prompt_with_correct_categories(svc: Services, tmp_path: Path) -> None:
    export(svc, tmp_path)
    rows = [
        results_row("guide.create-payment", "a"),
        results_row("guide.refund", "a", passed=False),
        results_row("guide.create-payment", "b", error="aere:timeout: no response"),
        results_row("guide.refund", "b", error="aere:network: refused"),
    ]
    runs = pf.import_results(svc.repo, write_results(tmp_path / "results.json", rows), actor="t")
    assert [r.config["prompt_label"] for r in runs] == ["a", "b"]
    a = {r.case_id: r for r in svc.repo.get_results(runs[0].id)}
    assert a["guide.create-payment"].status == CaseStatus.PASSED
    refund = a["guide.refund"]
    assert refund.status == CaseStatus.FAILED and refund.failure_category == FailureCategory.QUALITY
    assert {e.evaluator for e in refund.evaluator_results} == {"promptfoo:contains_all", "promptfoo:not_contains"}
    b = {r.case_id: r for r in svc.repo.get_results(runs[1].id)}
    assert b["guide.create-payment"].failure_category == FailureCategory.APPLICATION
    assert b["guide.refund"].failure_category == FailureCategory.INFRASTRUCTURE
    cmp = svc.compare(runs[0].id, runs[1].id)  # same dataset version + evaluator versions -> comparable
    assert [c.case_id for c in cmp.newly_failing] == ["guide.create-payment"]
    assert any(a["action"] == "run.imported" for a in svc.repo.list_audit())


def test_import_refuses_unknown_or_changed_cases_and_missing_manifest(svc: Services, tmp_path: Path) -> None:
    export(svc, tmp_path)
    bad = write_results(tmp_path / "results.json", [results_row("nope", "a")])
    with pytest.raises(pf.PromptfooError, match="unknown aere_case_id"):
        pf.import_results(svc.repo, bad, actor="t")
    manifest = json.loads((tmp_path / pf.MANIFEST).read_text())
    manifest["case_hashes"]["guide.refund"] = "0" * 64
    (tmp_path / pf.MANIFEST).write_text(json.dumps(manifest))
    changed = write_results(tmp_path / "results.json", [results_row("guide.refund", "a")])
    with pytest.raises(pf.PromptfooError, match="changed since export"):
        pf.import_results(svc.repo, changed, actor="t")
    other = tmp_path / "elsewhere"
    other.mkdir()
    with pytest.raises(pf.PromptfooError, match="manifest not found"):
        pf.import_results(svc.repo, write_results(other / "r.json", []), actor="t")
    with pytest.raises(pf.PromptfooError, match="not a Promptfoo results file"):
        (other / "x.json").write_text("{}")
        pf.import_results(svc.repo, other / "x.json", actor="t", manifest_path=tmp_path / pf.MANIFEST)


PROMPTFOO_BIN = os.environ.get("AERE_PROMPTFOO_BIN") or shutil.which("promptfoo")


def test_real_promptfoo_round_trip(svc: Services, tmp_path: Path) -> None:
    if not PROMPTFOO_BIN:
        if os.environ.get("AERE_REQUIRE_PROMPTFOO") == "1":
            pytest.fail("AERE_REQUIRE_PROMPTFOO=1 but no promptfoo binary was found")
        pytest.skip("set AERE_PROMPTFOO_BIN or put promptfoo on PATH")
    out = tmp_path / "pf"
    export(svc, out, {"baseline": "{{input}}", "concise": "Be concise.\n\n{{input}}"})
    env = {**os.environ, **pf.PROMPTFOO_SAFE_ENV, "PROMPTFOO_PYTHON": sys.executable, "HOME": str(tmp_path / "home")}
    proc = subprocess.run(  # noqa: S603 - fixed argv, test-only
        [str(PROMPTFOO_BIN), "eval", "-c", "promptfooconfig.yaml", "-o", "results.json", "--no-cache"],
        cwd=out,
        env=env,
        capture_output=True,
        text=True,
        timeout=300,
        check=False,
    )
    assert (out / "results.json").is_file(), proc.stdout[-2000:] + proc.stderr[-2000:]
    runs = pf.import_results(svc.repo, out / "results.json", actor="t")
    assert sorted(r.config["prompt_label"] for r in runs) == ["baseline", "concise"]
    for run in runs:
        _, results, m = svc.run_bundle(run.id)
        assert m.total == 15 and m.task_success_rate == 1.0, [
            r.evaluator_results for r in results if r.status != "passed"
        ]
