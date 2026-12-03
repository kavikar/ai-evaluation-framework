"""Execution engine: concurrency, timeouts, retries, rate limits, cancellation, resume, failure taxonomy."""

from __future__ import annotations

import asyncio
from typing import Any

import pytest
from sqlalchemy import text

from aere.domain.models import (
    CaseStatus,
    ExecutionLimits,
    FailureCategory,
    ProviderConfig,
    ProviderErrorKind,
    ProviderResponse,
    RunConfig,
    RunStatus,
    TokenUsage,
)
from aere.engine.runner import RunConfigError, Runner
from aere.metrics.pricing import ModelPrice, PricingTable
from aere.providers.base import Provider, ProviderError, ProviderRequest
from aere.services import Services
from tests.conftest import GOOD, mock_config, small_doc

pytestmark = pytest.mark.anyio


def import_small(svc: Services, **kw: Any) -> None:
    svc.import_dataset(small_doc(**kw), actor="test")


class Scripted(Provider):
    """Test double whose behaviour per case is a coroutine function."""

    name = "scripted"

    def __init__(self, behaviour: dict[str, Any], default: Any = None) -> None:
        super().__init__(ProviderConfig(type="mock"))
        self.behaviour = behaviour
        self.default = default
        self.calls: list[tuple[str, int]] = []
        self.in_flight = 0
        self.max_in_flight = 0
        self.closed = False

    async def generate(self, request: ProviderRequest) -> ProviderResponse:
        self.calls.append((request.case_id, request.attempt))
        self.in_flight += 1
        self.max_in_flight = max(self.max_in_flight, self.in_flight)
        try:
            fn = self.behaviour.get(request.case_id, self.default)
            out = await fn(request) if fn else request.messages[-1].content
            return out if isinstance(out, ProviderResponse) else ProviderResponse(output=str(out))
        finally:
            self.in_flight -= 1

    async def aclose(self) -> None:
        self.closed = True


def runner_with(svc: Services, provider: Provider, sleeps: list[float] | None = None, **kw: Any) -> Runner:
    async def fake_sleep(s: float) -> None:
        if sleeps is not None:
            sleeps.append(s)

    return Runner(svc.repo, svc.registry, provider_factory=lambda cfg, **_: provider, sleep=fake_sleep, **kw)


async def test_happy_path_persists_results_and_snapshot(services: Services) -> None:
    import_small(services)
    run = await services.runner.run(mock_config(**GOOD), actor="tester")
    assert run.status == RunStatus.COMPLETED and run.completed_cases == 3
    results = services.repo.get_results(run.id)
    assert {r.status for r in results} == {CaseStatus.PASSED}
    snap = run.config
    assert snap["case_ids"] == ["a", "b", "c"]
    assert snap["evaluator_versions"] == {"contains_all": "1.0.0", "json_schema": "1.0.0", "not_contains": "1.0.0"}
    assert snap["aere_version"] and snap["run_config"]["seed"] == 0
    assert all(r.estimated_cost_usd == 0.0 for r in results)


async def test_quality_failure_vs_errors(services: Services) -> None:
    import_small(services)
    cfg = mock_config(responses={"a": "goodbye", "b": {"error": "server"}, "c": {"error": "auth"}})
    cfg.limits.max_attempts = 1
    run = await services.runner.run(cfg, actor="t")
    by = {r.case_id: r for r in services.repo.get_results(run.id)}
    assert (by["a"].status, by["a"].failure_category) == (CaseStatus.FAILED, FailureCategory.QUALITY)
    assert (by["b"].status, by["b"].failure_category) == (CaseStatus.ERROR, FailureCategory.APPLICATION)
    assert (by["c"].status, by["c"].failure_category) == (CaseStatus.ERROR, FailureCategory.INFRASTRUCTURE)
    assert by["b"].error and by["b"].error.kind == "server"


async def test_concurrency_limit_is_respected(sqlite_services: Services) -> None:
    doc = small_doc(cases=[{"id": f"c{i}", "input": f"q{i}"} for i in range(20)])
    sqlite_services.import_dataset(doc, actor="t")

    async def slow(_: ProviderRequest) -> str:
        await asyncio.sleep(0.01)
        return "x"

    p = Scripted({}, default=slow)
    cfg = mock_config()
    cfg.limits.concurrency = 3
    run = await runner_with(sqlite_services, p).run(cfg, actor="t")
    assert run.status == RunStatus.COMPLETED
    assert p.max_in_flight == 3
    assert len(p.calls) == 20 and p.closed


async def test_timeout_then_retry_succeeds(sqlite_services: Services) -> None:
    import_small(sqlite_services)

    async def slow_first(r: ProviderRequest) -> str:
        if r.attempt == 1:
            await asyncio.sleep(1)
        return "hello"

    p = Scripted({"a": slow_first}, default=lambda r: asyncio.sleep(0, result='{"x": 1}'))
    cfg = mock_config()
    cfg.limits.timeout_seconds = 0.05
    sleeps: list[float] = []
    run = await runner_with(sqlite_services, p, sleeps).run(cfg, actor="t")
    a = next(r for r in sqlite_services.repo.get_results(run.id) if r.case_id == "a")
    assert a.status == CaseStatus.PASSED and a.attempts == 2
    assert len(sleeps) == 1 and 0 < sleeps[0] <= cfg.limits.backoff_max_seconds


async def test_timeout_exhausted_is_application_error(sqlite_services: Services) -> None:
    import_small(sqlite_services)

    async def hang(_: ProviderRequest) -> str:
        await asyncio.sleep(5)
        return ""

    cfg = mock_config()
    cfg.limits.timeout_seconds = 0.02
    cfg.limits.max_attempts = 2
    run = await runner_with(sqlite_services, Scripted({}, default=hang)).run(cfg, actor="t")
    results = sqlite_services.repo.get_results(run.id)
    assert all(r.status == CaseStatus.ERROR and r.failure_category == FailureCategory.APPLICATION for r in results)
    assert all(r.attempts == 2 and r.error and r.error.kind == "timeout" for r in results)


async def test_retry_after_is_honoured_and_non_retryable_is_not_retried(sqlite_services: Services) -> None:
    import_small(sqlite_services)

    async def limited(r: ProviderRequest) -> str:
        if r.attempt < 3:
            raise ProviderError(ProviderErrorKind.RATE_LIMIT, "429", status_code=429, retry_after=1.5)
        return "hello"

    async def bad_request(_: ProviderRequest) -> str:
        raise ProviderError(ProviderErrorKind.BAD_REQUEST, "400", status_code=400)

    p = Scripted({"a": limited, "b": bad_request}, default=lambda r: asyncio.sleep(0, result="fine"))
    sleeps: list[float] = []
    run = await runner_with(sqlite_services, p, sleeps).run(mock_config(), actor="t")
    by = {r.case_id: r for r in sqlite_services.repo.get_results(run.id)}
    assert by["a"].status == CaseStatus.PASSED and by["a"].attempts == 3
    assert sleeps == [1.5, 1.5]
    assert by["b"].attempts == 1 and by["b"].failure_category == FailureCategory.APPLICATION
    assert [c for c in p.calls if c[0] == "b"] == [("b", 1)]


async def test_rate_limit_exhausted_is_infrastructure(sqlite_services: Services) -> None:
    import_small(sqlite_services)
    cfg = mock_config(fail_first_attempts={"a": 10, "b": 10, "c": 10})
    cfg.limits.max_attempts = 2
    run = await runner_with(sqlite_services, _mock(cfg)).run(cfg, actor="t")
    assert {r.failure_category for r in sqlite_services.repo.get_results(run.id)} == {FailureCategory.INFRASTRUCTURE}


def _mock(cfg: RunConfig) -> Provider:
    from aere.providers.mock import MockProvider

    return MockProvider(cfg.provider)


async def test_requests_per_second_spaces_calls(sqlite_services: Services) -> None:
    sqlite_services.import_dataset(small_doc(cases=[{"id": f"c{i}", "input": "q"} for i in range(5)]), actor="t")
    cfg = mock_config()
    cfg.limits.requests_per_second = 50  # 20 ms apart -> >= 80 ms for 5 calls
    loop = asyncio.get_running_loop()
    t0 = loop.time()
    await sqlite_services.runner.run(cfg, actor="t")
    assert loop.time() - t0 >= 0.075


async def test_adapter_bug_is_recorded_as_infrastructure_error(sqlite_services: Services) -> None:
    import_small(sqlite_services)

    async def bug(_: ProviderRequest) -> str:
        raise KeyError("oops")

    run = await runner_with(sqlite_services, Scripted({"a": bug}, default=lambda r: asyncio.sleep(0, result="x"))).run(
        mock_config(), actor="t"
    )
    a = next(r for r in sqlite_services.repo.get_results(run.id) if r.case_id == "a")
    assert a.status == CaseStatus.ERROR and a.failure_category == FailureCategory.INFRASTRUCTURE
    assert a.error and a.error.kind == "internal" and "KeyError" in a.error.message
    assert run.status == RunStatus.COMPLETED


async def test_cancel_marks_unfinished_cases_and_resume_completes(sqlite_services: Services) -> None:
    sqlite_services.import_dataset(
        small_doc(cases=[{"id": f"c{i}", "input": "q", "expected": {"facts": ["q"]}} for i in range(10)]), actor="t"
    )
    started = asyncio.Event()

    async def slow(r: ProviderRequest) -> str:
        if r.case_id != "c0":
            started.set()
            await asyncio.sleep(10)
        return "q"

    cancel = asyncio.Event()
    cfg = mock_config()
    cfg.limits.concurrency = 2
    runner = runner_with(sqlite_services, Scripted({}, default=slow))
    run_task = asyncio.create_task(runner.run(cfg, actor="t", cancel=cancel))
    await started.wait()
    await asyncio.sleep(0.05)
    cancel.set()
    run = await asyncio.wait_for(run_task, 5)
    assert run.status == RunStatus.CANCELLED
    results = sqlite_services.repo.get_results(run.id)
    assert len(results) == 10
    statuses = {r.case_id: r.status for r in results}
    assert statuses["c0"] == CaseStatus.PASSED
    assert sum(s == CaseStatus.CANCELLED for s in statuses.values()) == 9
    audit = sqlite_services.repo.list_audit()
    assert any(a["action"] == "run.cancelled" for a in audit)

    # Resume executes only the unfinished cases.
    fast = Scripted({}, default=lambda r: asyncio.sleep(0, result="q"))
    resumed = await runner_with(sqlite_services, fast).execute(run.id)
    assert resumed.status == RunStatus.COMPLETED and resumed.completed_cases == 10
    assert sorted(c for c, _ in fast.calls) == sorted(f"c{i}" for i in range(1, 10))
    assert all(r.status == CaseStatus.PASSED for r in sqlite_services.repo.get_results(run.id))


async def test_process_interruption_leaves_run_resumable(sqlite_services: Services) -> None:
    sqlite_services.import_dataset(small_doc(cases=[{"id": f"c{i}", "input": "q"} for i in range(4)]), actor="t")

    async def hang(r: ProviderRequest) -> str:
        if r.case_id == "c0":
            return "q"
        await asyncio.sleep(10)
        return "q"

    cfg = mock_config()
    cfg.limits.concurrency = 1
    task = asyncio.create_task(runner_with(sqlite_services, Scripted({}, default=hang)).run(cfg, actor="t"))
    await asyncio.sleep(0.1)
    task.cancel()  # what Ctrl-C / server shutdown does
    with pytest.raises(asyncio.CancelledError):
        await task
    run = sqlite_services.repo.list_runs()[0]
    assert run.status == RunStatus.INTERRUPTED and run.completed_cases == 1
    resumed = await sqlite_services.runner.execute(run.id)
    assert resumed.status == RunStatus.COMPLETED and resumed.completed_cases == 4


async def test_mark_interrupted_on_startup(sqlite_services: Services) -> None:
    import_small(sqlite_services)
    run = await sqlite_services.runner.prepare(mock_config(), actor="t")
    sqlite_services.repo.set_run_status(run.id, RunStatus.RUNNING)
    assert sqlite_services.repo.mark_interrupted_runs() == 1
    assert sqlite_services.repo.get_run(run.id).status == RunStatus.INTERRUPTED


async def test_tag_filter_and_rejected_cases(sqlite_services: Services) -> None:
    doc = small_doc()
    raw = doc.model_dump()
    raw["cases"][1]["review_status"] = "rejected"
    sqlite_services.import_dataset(type(doc).model_validate(raw), actor="t")
    run = await sqlite_services.runner.prepare(mock_config(), actor="t")
    assert run.config["case_ids"] == ["a", "c"]
    cfg = mock_config()
    cfg.tags = ["security"]
    assert (await sqlite_services.runner.prepare(cfg, actor="t")).config["case_ids"] == ["c"]
    cfg.tags = ["nothing"]
    with pytest.raises(RunConfigError, match="no cases selected"):
        await sqlite_services.runner.prepare(cfg, actor="t")


async def test_prepare_rejects_bad_config(sqlite_services: Services, monkeypatch: pytest.MonkeyPatch) -> None:
    import_small(sqlite_services)
    with pytest.raises(RunConfigError, match="not found"):
        await sqlite_services.runner.prepare(mock_config("missing"), actor="t")
    cfg = RunConfig.model_validate({**mock_config().model_dump(), "evaluators": ["nope"]})
    with pytest.raises(RunConfigError, match="unknown evaluator"):
        await sqlite_services.runner.prepare(cfg, actor="t")
    monkeypatch.delenv("NO_SUCH_KEY", raising=False)
    live = RunConfig(
        dataset="demo", provider=ProviderConfig(type="openai_compatible", model="m", api_key_env="NO_SUCH_KEY")
    )
    with pytest.raises(RunConfigError, match="NO_SUCH_KEY is not set"):
        await sqlite_services.runner.prepare(live, actor="t")
    limited = mock_config()
    limited.limits = ExecutionLimits(max_cases=2)
    with pytest.raises(RunConfigError, match="max_cases"):
        await sqlite_services.runner.prepare(limited, actor="t")
    assert sqlite_services.repo.list_runs() == []  # nothing created on failure


async def test_cost_guard_blocks_before_any_call(sqlite_services: Services, monkeypatch: pytest.MonkeyPatch) -> None:
    import_small(sqlite_services)
    monkeypatch.setenv("FAKE_KEY", "x")
    cfg = RunConfig(
        dataset="demo",
        provider=ProviderConfig(type="openai_compatible", model="priced", api_key_env="FAKE_KEY", max_tokens=1000),
        limits=ExecutionLimits(max_estimated_cost_usd=0.001),
    )
    priced = PricingTable(models={"priced": ModelPrice(input_per_million_usd=1, output_per_million_usd=10)})
    runner = Runner(sqlite_services.repo, sqlite_services.registry, pricing=priced)
    with pytest.raises(RunConfigError, match="exceeds limit"):  # 3 cases x 1000 tokens x $10/M = $0.03
        await runner.prepare(cfg, actor="t")
    unpriced = cfg.model_copy(update={"provider": cfg.provider.model_copy(update={"model": "unknown"})})
    with pytest.raises(RunConfigError, match="has no price"):
        await runner.prepare(unpriced, actor="t")


async def test_cost_is_estimated_from_reported_tokens(sqlite_services: Services) -> None:
    import_small(sqlite_services)

    async def answer(_: ProviderRequest) -> ProviderResponse:
        return ProviderResponse(output="hello", usage=TokenUsage(input_tokens=1000, output_tokens=500))

    priced = PricingTable(models={"m": ModelPrice(input_per_million_usd=2, output_per_million_usd=8)})
    p = Scripted({}, default=answer)
    p.config = ProviderConfig(type="openai_compatible", model="m")
    runner = Runner(sqlite_services.repo, sqlite_services.registry, pricing=priced, provider_factory=lambda c, **_: p)
    cfg = RunConfig(dataset="demo", provider=ProviderConfig(type="openai_compatible", model="m"))
    run = await runner.run(cfg, actor="t")
    costs = [r.estimated_cost_usd for r in sqlite_services.repo.get_results(run.id)]
    assert costs == [pytest.approx(0.006)] * 3  # (1000*2 + 500*8) / 1e6


async def test_secrets_never_reach_the_database(sqlite_services: Services, monkeypatch: pytest.MonkeyPatch) -> None:
    import_small(sqlite_services)
    secret = "sk-supersecretvalue1234567890"
    monkeypatch.setenv("MY_KEY", secret)

    async def leaky(_: ProviderRequest) -> str:
        raise ProviderError(ProviderErrorKind.AUTH, f"bad key {secret}")

    cfg = RunConfig(
        dataset="demo",
        provider=ProviderConfig(
            type="openai_compatible", model="m", api_key_env="MY_KEY", headers={"Authorization": f"Bearer {secret}"}
        ),
    )
    run = await runner_with(sqlite_services, Scripted({}, default=leaky)).run(cfg, actor="t")
    with sqlite_services.repo.engine.connect() as c:
        dump = " ".join(
            str(value)
            for table in ("runs", "case_results", "audit_events")
            for row in c.execute(text(f"SELECT * FROM {table}"))  # noqa: S608
            for value in row
        )
    assert secret not in dump
    assert "MY_KEY" in dump  # the reference, not the value
    assert sqlite_services.repo.get_run(run.id).status == RunStatus.COMPLETED


async def test_store_raw_outputs_can_be_disabled(tmp_path: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("AERE_STORE_RAW_OUTPUTS", "false")
    svc = Services.create(database_url=f"sqlite:///{tmp_path / 'x.db'}")
    import_small(svc)
    run = await svc.runner.run(mock_config(**GOOD), actor="t")
    results = svc.repo.get_results(run.id)
    assert all(r.output is None for r in results) and all(r.status == CaseStatus.PASSED for r in results)
    svc.repo.engine.dispose()
