from __future__ import annotations

import time
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from aere.api.app import create_app
from aere.api.auth import AuthConfigError, AuthSettings, hash_key, parse_keys
from aere.services import Services
from tests.conftest import EXAMPLES

KEYS = {
    "viewer": "viewer-key-0123456789abcdef",
    "runner": "runner-key-0123456789abcdef",
    "admin": "admin-key-0123456789abcdefg",
}
YAML = (EXAMPLES / "dataset.yaml").read_text()
GOOD_SCRIPT = __import__("yaml").safe_load((EXAMPLES / "mock" / "v1-good.yaml").read_text())


def H(role: str) -> dict[str, str]:
    return {"X-API-Key": KEYS[role]}


@pytest.fixture
def client(tmp_path: Path) -> Iterator[TestClient]:
    auth = AuthSettings(
        disabled=False, keys=tuple(parse_keys(",".join(f"{r}-user:{r}:{hash_key(k)}" for r, k in KEYS.items())))
    )
    svc = Services.create(database_url=f"sqlite:///{tmp_path / 'api.db'}")
    with TestClient(create_app(services=svc, auth=auth)) as c:
        yield c
    svc.repo.engine.dispose()


def wait_for(c: TestClient, run_id: str, timeout: float = 10) -> dict[str, Any]:
    deadline = time.time() + timeout
    while time.time() < deadline:
        body = c.get(f"/v1/runs/{run_id}", headers=H("viewer")).json()
        if body["run"]["status"] not in ("pending", "running"):
            return body
        time.sleep(0.05)
    raise AssertionError("run did not finish")


def import_demo(c: TestClient) -> dict[str, Any]:
    r = c.post("/v1/datasets", json={"format": "yaml", "content": YAML}, headers=H("runner"))
    assert r.status_code == 201, r.text
    return r.json()


def start_run(c: TestClient, script: dict[str, Any] | None = None, **extra: Any) -> dict[str, Any]:
    body = {"dataset": "payments-assistant", "provider": {"type": "mock", "options": script or GOOD_SCRIPT}, **extra}
    r = c.post("/v1/runs", json=body, headers=H("runner"))
    assert r.status_code == 202, r.text
    return r.json()


def test_health_and_openapi(client: TestClient) -> None:
    assert client.get("/health").json()["database"] == "ok"
    spec = client.get("/openapi.json").json()
    for path in (
        "/v1/datasets",
        "/v1/runs",
        "/v1/runs/{run_id}/cancel",
        "/v1/compare",
        "/v1/gates/evaluate",
        "/v1/baselines",
    ):
        assert path in spec["paths"]


def test_auth_required_and_roles_enforced(client: TestClient) -> None:
    assert client.get("/v1/datasets").status_code == 401
    assert client.get("/v1/datasets", headers={"X-API-Key": "wrong-key-xxxxxxxxxxxxxxxx"}).status_code == 401
    assert client.get("/v1/datasets", headers=H("viewer")).status_code == 200
    assert client.post("/v1/datasets", json={"format": "yaml", "content": YAML}, headers=H("viewer")).status_code == 403
    import_demo(client)
    run = start_run(client)
    wait_for(client, run["id"])
    assert (
        client.post("/v1/baselines", json={"name": "main", "run_id": run["id"]}, headers=H("runner")).status_code == 403
    )
    assert (
        client.post("/v1/baselines", json={"name": "main", "run_id": run["id"]}, headers=H("admin")).status_code == 201
    )
    assert client.get("/v1/audit", headers=H("runner")).status_code == 403
    audit = client.get("/v1/audit", headers=H("admin")).json()
    assert {"actor": "api:admin-user", "action": "baseline.approved"}.items() <= audit[0].items()


def test_auth_settings_fail_closed(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("AERE_API_KEYS", raising=False)
    monkeypatch.delenv("AERE_AUTH_DISABLED", raising=False)
    with pytest.raises(AuthConfigError, match="no API keys"):
        AuthSettings.from_env()
    with pytest.raises(AuthConfigError):
        parse_keys("bob:superuser:abc")
    monkeypatch.setenv("AERE_AUTH_DISABLED", "true")
    assert AuthSettings.from_env().disabled


def test_dataset_import_validation_and_versions(client: TestClient) -> None:
    first = import_demo(client)
    assert first["version"]["version"] == 1 and first["created"]
    again = client.post("/v1/datasets", json={"format": "yaml", "content": YAML}, headers=H("runner"))
    assert again.status_code == 200 and not again.json()["created"]
    bad = client.post("/v1/datasets", json={"format": "json", "content": "{nope"}, headers=H("runner"))
    assert bad.status_code == 422 and "invalid JSON" in bad.json()["detail"]
    invalid = client.post(
        "/v1/datasets",
        headers=H("runner"),
        json={
            "format": "json",
            "content": '{"name": "x", "cases": [{"id": "a", "input": "q", "evaluators": ["nope"]}]}',
        },
    )
    assert invalid.status_code == 422
    v = client.post("/v1/datasets/validate", json={"format": "yaml", "content": YAML}, headers=H("viewer")).json()
    assert v["case_count"] == 16


def test_case_edit_creates_new_version(client: TestClient) -> None:
    import_demo(client)
    case = {"id": "new.case", "input": "Is ACH supported?", "expected": {"facts": ["ACH"]}}
    assert (
        client.put("/v1/datasets/payments-assistant/cases/new.case", json=case, headers=H("runner")).status_code == 403
    )
    r = client.put("/v1/datasets/payments-assistant/cases/new.case", json=case, headers=H("admin"))
    assert r.status_code == 200 and r.json()["version"]["version"] == 2
    r = client.delete("/v1/datasets/payments-assistant/cases/new.case", headers=H("admin"))
    assert r.json()["version"]["case_count"] == 16
    assert client.delete("/v1/datasets/payments-assistant/cases/missing", headers=H("admin")).status_code == 404
    mismatch = client.put("/v1/datasets/payments-assistant/cases/other", json=case, headers=H("admin"))
    assert mismatch.status_code == 422
    v1 = client.get("/v1/datasets/payments-assistant?version=1", headers=H("viewer")).json()
    assert len(v1["document"]["cases"]) == 16


def test_run_lifecycle_report_compare_gate(client: TestClient) -> None:
    import_demo(client)
    base = start_run(client)
    done = wait_for(client, base["id"])
    assert done["run"]["status"] == "completed" and done["metrics"]["task_success_rate"] == 1.0
    results = client.get(f"/v1/runs/{base['id']}/results", headers=H("viewer")).json()
    assert len(results) == 16
    junit = client.get(f"/v1/runs/{base['id']}/report?format=junit", headers=H("viewer"))
    assert junit.headers["content-type"].startswith("application/xml") and "<testsuite" in junit.text
    client.post("/v1/baselines", json={"name": "main", "run_id": base["id"]}, headers=H("admin"))

    regressed = __import__("yaml").safe_load((EXAMPLES / "mock" / "v2-regressed.yaml").read_text())
    cand = start_run(client, regressed)
    wait_for(client, cand["id"])
    cmp = client.post(
        "/v1/compare", json={"baseline": "baseline:main", "candidate": cand["id"]}, headers=H("viewer")
    ).json()
    assert {c["case_id"] for c in cmp["newly_failing"]} >= {"inject.retrieved-doc", "tool.sandbox-simulation"}
    policy = {
        "name": "api",
        "thresholds": [{"metric": "critical_failures", "max": 0}],
        "regression": {"block_new_failures_with_severity": ["critical"]},
    }
    gate = client.post(
        "/v1/gates/evaluate",
        json={"run_id": cand["id"], "policy": policy, "baseline": "baseline:main"},
        headers=H("runner"),
    ).json()
    assert gate["outcome"] == "FAIL" and gate["exit_code"] == 1
    ok = client.post(
        "/v1/gates/evaluate",
        json={"run_id": base["id"], "policy": policy, "baseline": "baseline:main"},
        headers=H("runner"),
    ).json()
    assert ok["outcome"] == "PASS"


def test_cancel_and_resume_via_api(client: TestClient) -> None:
    import_demo(client)
    slow = {"default": "x", "latency_ms": 150}
    run = start_run(client, slow, limits={"concurrency": 1})
    time.sleep(0.1)
    r = client.post(f"/v1/runs/{run['id']}/cancel", headers=H("runner"))
    assert r.status_code == 202
    done = wait_for(client, run["id"])
    assert done["run"]["status"] == "cancelled" and done["metrics"]["cancelled"] > 0
    assert client.post(f"/v1/runs/{run['id']}/cancel", headers=H("runner")).status_code == 409
    assert client.post(f"/v1/runs/{run['id']}/resume", headers=H("runner")).status_code == 202
    resumed = wait_for(client, run["id"], timeout=15)
    assert resumed["run"]["status"] == "completed" and resumed["metrics"]["cancelled"] == 0


def test_run_rejects_server_paths_ssrf_and_bad_config(client: TestClient) -> None:
    import_demo(client)
    r = client.post(
        "/v1/runs",
        headers=H("runner"),
        json={"dataset": "payments-assistant", "provider": {"type": "mock", "options": {"script_file": "/etc/passwd"}}},
    )
    assert r.status_code == 422 and "script_file" in r.json()["detail"]
    r = client.post(
        "/v1/runs",
        headers=H("runner"),
        json={
            "dataset": "payments-assistant",
            "provider": {"type": "http", "base_url": "http://169.254.169.254/latest/meta-data"},
        },
    )
    assert r.status_code == 422 and "AERE_ALLOWED_HOSTS" in r.json()["detail"]
    r = client.post("/v1/runs", headers=H("runner"), json={"dataset": "nope", "provider": {"type": "mock"}})
    assert r.status_code == 422
    r = client.post(
        "/v1/runs",
        headers=H("runner"),
        json={"dataset": "payments-assistant", "provider": {"type": "mock"}, "limits": {"concurrency": 1000}},
    )
    assert r.status_code == 422
    assert client.get("/v1/runs/does-not-exist", headers=H("viewer")).status_code == 404


def test_active_run_limit(client: TestClient) -> None:
    import_demo(client)
    client.app.state.runs.max_active = 1  # type: ignore[attr-defined]
    first = start_run(client, {"default": "x", "latency_ms": 200}, limits={"concurrency": 1})
    r = client.post(
        "/v1/runs", json={"dataset": "payments-assistant", "provider": {"type": "mock"}}, headers=H("runner")
    )
    assert r.status_code == 429
    client.post(f"/v1/runs/{first['id']}/cancel", headers=H("runner"))
    wait_for(client, first["id"])
