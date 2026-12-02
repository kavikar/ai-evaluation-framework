"""Asynchronous evaluation runner (ADR-0002).

One ``Runner`` executes runs. It is safe to run several runs concurrently in one event loop.
"""

from __future__ import annotations

import asyncio
import logging
import random
import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import Any

from aere import __version__
from aere.datasets.hashing import case_hash
from aere.domain.models import (
    CaseResult,
    CaseStatus,
    DatasetDocument,
    ErrorInfo,
    EvaluatorResult,
    FailureCategory,
    ProviderErrorKind,
    ProviderResponse,
    ReviewStatus,
    RunConfig,
    RunInfo,
    RunStatus,
    TestCase,
    utcnow,
)
from aere.engine.classification import classify_evaluation, classify_provider_error
from aere.evaluators.base import EvalContext
from aere.evaluators.registry import EvaluatorRegistry, resolve_evaluators
from aere.judges.judge import Judge
from aere.metrics.pricing import PricingTable
from aere.providers.base import Provider, ProviderError, ProviderRequest
from aere.providers.registry import create_provider
from aere.storage.repository import Repository

log = logging.getLogger("aere.engine")

ProgressFn = Callable[[int, int, CaseResult], None]
SleepFn = Callable[[float], Awaitable[None]]
DEFAULT_OUTPUT_TOKEN_GUESS = 512
JUDGE_TEMPLATE_TOKENS = 1500
JUDGE_OUTPUT_TOKENS = 300


class RunConfigError(ValueError):
    """The run cannot start: bad configuration, unknown evaluator, cost limit, etc."""


@dataclass
class _Prepared:
    doc: DatasetDocument
    cases: list[TestCase]


class RateLimiter:
    """Spaces request *starts* at least ``1/rps`` seconds apart."""

    def __init__(self, rps: float | None) -> None:
        self._interval = 1.0 / rps if rps else 0.0
        self._lock = asyncio.Lock()
        self._next = 0.0

    async def wait(self) -> None:
        if not self._interval:
            return
        async with self._lock:
            now = time.monotonic()
            delay = self._next - now
            self._next = max(now, self._next) + self._interval
        if delay > 0:
            await asyncio.sleep(delay)


class Runner:
    def __init__(
        self,
        repo: Repository,
        registry: EvaluatorRegistry,
        *,
        pricing: PricingTable | None = None,
        provider_factory: Callable[..., Provider] = create_provider,
        sleep: SleepFn = asyncio.sleep,
    ) -> None:
        self.repo = repo
        self.registry = registry
        self.pricing = pricing or PricingTable()
        self.provider_factory = provider_factory
        self._sleep = sleep

    # ------------------------------------------------------------ preparation
    def _select_cases(self, doc: DatasetDocument, config: RunConfig) -> list[TestCase]:
        cases = [c for c in doc.cases if c.review_status != ReviewStatus.REJECTED]
        if config.tags:
            wanted = set(config.tags)
            cases = [c for c in cases if wanted & set(c.tags)]
        return cases

    def _check_evaluators(self, doc: DatasetDocument, cases: list[TestCase], config: RunConfig) -> dict[str, str]:
        used: dict[str, str] = {}
        for c in cases:
            for spec in resolve_evaluators(c, doc.default_evaluators, config.evaluators):
                if spec.name not in self.registry.names():
                    raise RunConfigError(f"case '{c.id}' uses unknown evaluator '{spec.name}'")
                used[spec.name] = self.registry.get(spec.name).info.version
        return dict(sorted(used.items()))

    def _judge_calls(self, doc: DatasetDocument, case: TestCase, config: RunConfig) -> int:
        """Expected judge calls for one case (for the cost estimate and the judge requirement)."""
        from aere.evaluators.model_assisted import EXPECTED_JUDGE_CALLS

        calls = 0
        for spec in resolve_evaluators(case, doc.default_evaluators, config.evaluators):
            if self.registry.get(spec.name).requires_judge:
                calls += EXPECTED_JUDGE_CALLS.get(spec.name, 4)
        return calls * (config.judge.repeats if config.judge else 1)

    def estimate_cost(
        self, cases: list[TestCase], config: RunConfig, doc: DatasetDocument | None = None
    ) -> float | None:
        """Rough pre-run estimate for the system under test plus judge calls, one attempt each.

        System under test: prompt chars/4 in, max_tokens (or 512) out per case.
        Judge: per expected call, (prompt + response + context) chars/4 + 1,500 template tokens in, 300 out.
        """
        out_guess = config.provider.max_tokens or DEFAULT_OUTPUT_TOKEN_GUESS
        total = 0.0
        for c in cases:
            prompt = " ".join(m.content for m in c.as_messages()) + " ".join(c.context)
            if config.provider.type != "mock":
                est = self.pricing.estimate(config.provider.model, len(prompt) // 4 + 1, out_guess)
                if est is None:
                    return None
                total += est
            if doc is not None and config.judge is not None and config.judge.provider.type != "mock":
                calls = self._judge_calls(doc, c, config)
                if calls:
                    judge_in = len(prompt) // 4 + out_guess + JUDGE_TEMPLATE_TOKENS
                    jest = self.pricing.estimate(config.judge.provider.model, judge_in, JUDGE_OUTPUT_TOKENS)
                    if jest is None:
                        return None
                    total += calls * jest
        return total

    async def prepare(self, config: RunConfig, *, actor: str) -> RunInfo:
        """Validate the config and create the run row. Raises ``RunConfigError``."""
        try:
            version, doc = await asyncio.to_thread(self.repo.get_dataset, config.dataset, config.dataset_version)
        except LookupError as exc:
            raise RunConfigError(str(exc)) from exc
        cases = self._select_cases(doc, config)
        if not cases:
            raise RunConfigError("no cases selected (check tags filter and review status)")
        if len(cases) > config.limits.max_cases:
            raise RunConfigError(f"{len(cases)} cases exceeds limits.max_cases={config.limits.max_cases}")
        evaluator_versions = self._check_evaluators(doc, cases, config)
        judge_needed = any(self._judge_calls(doc, c, config) for c in cases)
        if judge_needed and config.judge is None:
            raise RunConfigError("model-assisted evaluators are used but the run has no 'judge' configuration")

        estimate = self.estimate_cost(cases, config, doc)
        limit = config.limits.max_estimated_cost_usd
        if limit is not None:
            if estimate is None:
                raise RunConfigError(
                    f"max_estimated_cost_usd is set but model '{config.provider.model}' has no price; "
                    "add it to the pricing file"
                )
            if estimate > limit:
                raise RunConfigError(f"estimated cost ${estimate:.4f} exceeds limit ${limit:.4f}")

        # Fail fast on provider configuration (missing key, blocked host) before creating a run.
        try:
            provider = self.provider_factory(config.provider)
        except ProviderError as exc:
            raise RunConfigError(f"provider configuration error: {exc.message}") from exc
        caps = provider.capabilities
        await provider.aclose()
        if judge_needed and config.judge is not None:
            try:
                await self.provider_factory(config.judge.provider).aclose()
            except ProviderError as exc:
                raise RunConfigError(f"judge provider configuration error: {exc.message}") from exc

        snapshot: dict[str, Any] = {
            "run_config": config.model_dump(mode="json"),
            "aere_version": __version__,
            "evaluator_versions": evaluator_versions,
            "case_ids": [c.id for c in cases],
            "provider_capabilities": caps.__dict__,
            "pre_run_cost_estimate_usd": estimate,
            "judge_fingerprint": config.judge.fingerprint() if judge_needed and config.judge else None,
        }
        return await asyncio.to_thread(
            lambda: self.repo.create_run(version=version, config=snapshot, total_cases=len(cases), actor=actor)
        )

    # -------------------------------------------------------------- execution
    async def run(
        self,
        config: RunConfig,
        *,
        actor: str,
        progress: ProgressFn | None = None,
        cancel: asyncio.Event | None = None,
    ) -> RunInfo:
        run = await self.prepare(config, actor=actor)
        return await self.execute(run.id, progress=progress, cancel=cancel)

    async def execute(
        self, run_id: str, *, progress: ProgressFn | None = None, cancel: asyncio.Event | None = None
    ) -> RunInfo:
        """Execute every case of ``run_id`` that has no final result yet (also used for resume)."""
        run = await asyncio.to_thread(self.repo.get_run, run_id)
        config = RunConfig.model_validate(run.config["run_config"])
        _, doc = await asyncio.to_thread(self.repo.get_dataset_by_version_id, run.dataset_version_id)
        by_id = {c.id: c for c in doc.cases}
        done = await asyncio.to_thread(self.repo.finished_case_ids, run_id)
        pending = [by_id[cid] for cid in run.config["case_ids"] if cid not in done and cid in by_id]

        judge_provider: Provider | None = None
        try:
            provider = self.provider_factory(config.provider)
            if config.judge is not None and run.config.get("judge_fingerprint"):
                judge_provider = self.provider_factory(config.judge.provider)
        except ProviderError as exc:
            await asyncio.to_thread(self.repo.set_run_status, run_id, RunStatus.FAILED, error=exc.message)
            return await asyncio.to_thread(self.repo.get_run, run_id)

        await asyncio.to_thread(self.repo.set_run_status, run_id, RunStatus.RUNNING)
        log.info("run started", extra={"run_id": run_id, "dataset": run.dataset_name, "provider": provider.describe()})

        sem = asyncio.Semaphore(config.limits.concurrency)
        limiter = RateLimiter(config.limits.requests_per_second)
        counter = {"done": len(done)}
        total = run.total_cases
        cancel = cancel or asyncio.Event()

        async def one(case: TestCase) -> None:
            async with sem:
                if cancel.is_set():
                    return
                result = await self._execute_case(run_id, case, doc, config, provider, limiter, judge_provider)
                await asyncio.to_thread(self.repo.save_result, result)
                counter["done"] += 1
                if progress:
                    progress(counter["done"], total, result)

        tasks = [asyncio.create_task(one(c), name=f"aere-case-{c.id}") for c in pending]
        watcher = asyncio.create_task(cancel.wait())
        final = RunStatus.COMPLETED
        try:
            remaining: set[asyncio.Task[Any]] = set(tasks)
            while remaining:
                finished, _ = await asyncio.wait(remaining | {watcher}, return_when=asyncio.FIRST_COMPLETED)
                failed = next((t for t in finished if t is not watcher and t.exception() is not None), None)
                if failed is not None:  # e.g. database failure: stop the run, do not hide it
                    raise failed.exception()  # type: ignore[misc]
                if watcher in finished:
                    final = RunStatus.CANCELLED
                    break
                remaining -= finished
        except asyncio.CancelledError:
            # The process is shutting down (Ctrl-C, server stop). Leave the run resumable.
            await _cancel_all(tasks)
            await asyncio.shield(
                asyncio.to_thread(
                    self.repo.set_run_status,
                    run_id,
                    RunStatus.INTERRUPTED,
                    error="interrupted; resume with `aere run --resume`",
                )
            )
            raise
        except Exception as exc:
            await _cancel_all(tasks)
            log.exception("run failed", extra={"run_id": run_id})
            await asyncio.to_thread(
                self.repo.set_run_status, run_id, RunStatus.FAILED, error=f"{type(exc).__name__}: {exc}"
            )
            raise
        finally:
            watcher.cancel()
            await _cancel_all(tasks)
            await provider.aclose()
            if judge_provider is not None:
                await judge_provider.aclose()

        if final == RunStatus.CANCELLED:
            await asyncio.to_thread(self._mark_unfinished_cancelled, run_id, pending)
            await asyncio.to_thread(self.repo.record, run.created_by or "system", "run.cancelled", run_id)
        await asyncio.to_thread(self.repo.set_run_status, run_id, final)
        log.info("run finished", extra={"run_id": run_id, "status": final.value})
        return await asyncio.to_thread(self.repo.get_run, run_id)

    def _mark_unfinished_cancelled(self, run_id: str, pending: list[TestCase]) -> None:
        finished = self.repo.finished_case_ids(run_id)
        for c in pending:
            if c.id not in finished:
                self.repo.save_result(
                    CaseResult(
                        run_id=run_id,
                        case_id=c.id,
                        case_hash=case_hash(c),
                        status=CaseStatus.CANCELLED,
                        severity=c.severity,
                        tags=c.tags,
                    )
                )

    async def _call_with_retries(
        self, provider: Provider, case: TestCase, config: RunConfig, limiter: RateLimiter, run_id: str
    ) -> tuple[ProviderResponse | None, ProviderError | None, int, float | None]:
        limits = config.limits
        rng = random.Random(f"{config.seed}:{case.id}")  # deterministic jitter  # noqa: S311
        last: ProviderError | None = None
        for attempt in range(1, limits.max_attempts + 1):
            await limiter.wait()
            req = ProviderRequest(
                case_id=case.id, messages=case.as_messages(), context=case.context, attempt=attempt, seed=config.seed
            )
            t0 = time.perf_counter()
            try:
                async with asyncio.timeout(limits.timeout_seconds):
                    resp = await provider.generate(req)
                return resp, None, attempt, (time.perf_counter() - t0) * 1000
            except TimeoutError:
                last = ProviderError(ProviderErrorKind.TIMEOUT, f"no response within {limits.timeout_seconds}s")
            except ProviderError as exc:
                last = exc
            log.info(
                "attempt failed",
                extra={"run_id": run_id, "case_id": case.id, "attempt": attempt, "error_kind": last.kind.value},
            )
            if not last.retryable or attempt == limits.max_attempts:
                break
            backoff = min(limits.backoff_max_seconds, limits.backoff_base_seconds * 2 ** (attempt - 1))
            delay = last.retry_after if last.retry_after is not None else backoff * (0.5 + rng.random() / 2)
            await self._sleep(min(delay, limits.backoff_max_seconds))
        return None, last, attempt, None

    async def _execute_case(
        self,
        run_id: str,
        case: TestCase,
        doc: DatasetDocument,
        config: RunConfig,
        provider: Provider,
        limiter: RateLimiter,
        judge_provider: Provider | None = None,
    ) -> CaseResult:
        started = utcnow()
        base = {
            "run_id": run_id,
            "case_id": case.id,
            "case_hash": case_hash(case),
            "severity": case.severity,
            "tags": case.tags,
            "started_at": started,
        }
        try:
            resp, err, attempts, latency = await self._call_with_retries(provider, case, config, limiter, run_id)
        except Exception as exc:  # adapter bug: record it, do not hide it
            log.exception("provider raised unexpected exception", extra={"run_id": run_id, "case_id": case.id})
            return CaseResult(
                **base,
                status=CaseStatus.ERROR,
                failure_category=FailureCategory.INFRASTRUCTURE,
                error=ErrorInfo(kind="internal", message=f"{type(exc).__name__}: {exc}"),
                attempts=1,
                finished_at=utcnow(),
            )
        if resp is None:
            assert err is not None
            return CaseResult(
                **base,
                status=CaseStatus.ERROR,
                failure_category=classify_provider_error(err.kind),
                error=err.to_info(),
                attempts=attempts,
                finished_at=utcnow(),
            )

        specs = resolve_evaluators(case, doc.default_evaluators, config.evaluators)
        ev_results: list[EvaluatorResult] = []
        for spec in specs:
            ev = self.registry.get(spec.name)
            judge = None
            if ev.requires_judge and judge_provider is not None and config.judge is not None:
                judge = Judge(judge_provider, config.judge, case.id, seed=config.seed, pricing=self.pricing)
            ev_results.append(
                await ev.aevaluate(EvalContext(case=case, response=resp, params=spec.params, judge=judge))
            )
        status, category = classify_evaluation(ev_results)

        cost = (
            0.0
            if config.provider.type == "mock"
            else self.pricing.estimate(config.provider.model, resp.usage.input_tokens, resp.usage.output_tokens)
        )
        return CaseResult(
            **base,
            status=status,
            failure_category=category,
            output=resp.output,
            tool_calls=resp.tool_calls,
            evaluator_results=ev_results,
            latency_ms=latency,
            attempts=attempts,
            input_tokens=resp.usage.input_tokens,
            output_tokens=resp.usage.output_tokens,
            estimated_cost_usd=cost,
            finished_at=utcnow(),
        )


async def _cancel_all(tasks: list[asyncio.Task[Any]]) -> None:
    """Cancel unfinished tasks and wait for them, so no exception is left unretrieved."""
    for t in tasks:
        if not t.done():
            t.cancel()
    await asyncio.gather(*tasks, return_exceptions=True)
