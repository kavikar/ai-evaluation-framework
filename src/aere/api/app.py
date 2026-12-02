"""REST API. Thin layer over ``aere.services``; OpenAPI docs at /docs and /openapi.json."""

from __future__ import annotations

import asyncio
import logging
import os
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import Annotated, Any, Literal

from fastapi import Depends, FastAPI, HTTPException, Query, Request, status
from fastapi.responses import JSONResponse, PlainTextResponse, Response
from pydantic import BaseModel, Field, ValidationError

from aere import __version__
from aere.api.auth import AuthSettings, Principal, Role, require
from aere.compare.compare import Comparison, IncompatibleRunsError
from aere.datasets.loader import MAX_DATASET_BYTES, DatasetParseError, parse
from aere.datasets.validation import ValidationReport
from aere.domain.models import (
    CaseResult,
    DatasetDocument,
    DatasetVersionInfo,
    RunConfig,
    RunInfo,
    RunStatus,
    TestCase,
)
from aere.engine.runner import RunConfigError
from aere.gates.policy import GatePolicy, GateResult
from aere.metrics.aggregate import RunMetrics
from aere.reporting.reports import json_report, junit_report, markdown_report
from aere.services import InvalidDatasetError, Services
from aere.storage.repository import ConflictError, NotFoundError

log = logging.getLogger("aere.api")


def _services(request: Request) -> Services:
    s: Services = request.app.state.svc
    return s


# Module level on purpose: with postponed annotations FastAPI resolves these names in module globals.
SvcDep = Annotated[Services, Depends(_services)]
Viewer = Annotated[Principal, Depends(require(Role.VIEWER))]
Runner_ = Annotated[Principal, Depends(require(Role.RUNNER))]
Admin = Annotated[Principal, Depends(require(Role.ADMIN))]


class RunManager:
    """Tracks in-process run tasks (ADR-0002)."""

    def __init__(self, services: Services, max_active: int) -> None:
        self.svc = services
        self.max_active = max_active
        self.tasks: dict[str, tuple[asyncio.Task[Any], asyncio.Event]] = {}

    def active(self) -> int:
        return sum(1 for t, _ in self.tasks.values() if not t.done())

    def start(self, run_id: str) -> None:
        cancel = asyncio.Event()
        task = asyncio.create_task(self._run(run_id, cancel), name=f"aere-run-{run_id}")
        self.tasks[run_id] = (task, cancel)

    async def _run(self, run_id: str, cancel: asyncio.Event) -> None:
        try:
            await self.svc.runner.execute(run_id, cancel=cancel)
        except asyncio.CancelledError:
            raise
        except Exception:  # already recorded as FAILED on the run by the runner
            log.exception("background run failed", extra={"run_id": run_id})

    def cancel(self, run_id: str) -> bool:
        entry = self.tasks.get(run_id)
        if entry is None or entry[0].done():
            return False
        entry[1].set()
        return True

    async def shutdown(self) -> None:
        tasks = [t for t, _ in self.tasks.values() if not t.done()]
        for t in tasks:
            t.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)


# ------------------------------------------------------------------ schemas
class DatasetUpload(BaseModel):
    format: Literal["json", "jsonl", "yaml", "csv"]
    content: str = Field(max_length=MAX_DATASET_BYTES)
    name: str | None = None
    note: str | None = None


class DatasetImportResponse(BaseModel):
    version: DatasetVersionInfo
    created: bool
    validation: ValidationReport


class RunDetail(BaseModel):
    run: RunInfo
    metrics: RunMetrics


class CompareRequest(BaseModel):
    baseline: str = Field(description="run id or baseline:<name>")
    candidate: str
    allow_dataset_change: bool = False


class GateRequest(BaseModel):
    run_id: str
    policy: GatePolicy
    baseline: str | None = None


class BaselineRequest(BaseModel):
    name: str = Field(pattern=r"^[A-Za-z0-9_.\-]{1,100}$")
    run_id: str
    note: str | None = None


def create_app(services: Services | None = None, auth: AuthSettings | None = None) -> FastAPI:
    auth_settings = auth or AuthSettings.from_env()  # fail at startup, not on first request

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        svc = services or Services.create()
        n = svc.repo.mark_interrupted_runs()
        if n:
            log.warning("marked %d runs from a previous process as interrupted", n)
        app.state.svc = svc
        app.state.runs = RunManager(svc, int(os.environ.get("AERE_MAX_ACTIVE_RUNS", "4")))
        yield
        await app.state.runs.shutdown()
        if services is None:  # we created it, we close it
            svc.repo.engine.dispose()

    app = FastAPI(
        title="AERE — AI Evaluation & Reliability Engine",
        version=__version__,
        lifespan=lifespan,
        description="Versioned datasets, evaluation runs, comparisons and quality gates. "
        "Authenticate with the `X-API-Key` header.",
    )
    app.state.auth = auth_settings

    @app.exception_handler(NotFoundError)
    async def _nf(_: Request, exc: NotFoundError) -> JSONResponse:
        return JSONResponse({"detail": str(exc)}, status_code=404)

    @app.exception_handler(ConflictError)
    async def _cf(_: Request, exc: ConflictError) -> JSONResponse:
        return JSONResponse({"detail": str(exc)}, status_code=409)

    @app.exception_handler(IncompatibleRunsError)
    async def _inc(_: Request, exc: IncompatibleRunsError) -> JSONResponse:
        return JSONResponse({"detail": str(exc), "error": "incompatible_runs"}, status_code=422)

    # ----------------------------------------------------------- meta
    @app.get("/health", tags=["meta"])
    async def health(s: SvcDep) -> dict[str, Any]:
        try:
            await asyncio.to_thread(s.repo.list_baselines)
            db = "ok"
        except Exception as exc:  # noqa: BLE001 - reported to caller
            db = f"error: {type(exc).__name__}"
        return {"status": "ok" if db == "ok" else "degraded", "version": __version__, "database": db}

    @app.get("/v1/evaluators", tags=["meta"])
    async def evaluators(s: SvcDep, _: Viewer) -> list[dict[str, Any]]:
        return [i.__dict__ for i in s.registry.infos()]

    # ------------------------------------------------------- datasets
    def _parse_upload(body: DatasetUpload) -> DatasetDocument:
        try:
            return parse(body.content, body.format, name=body.name)
        except DatasetParseError as exc:
            raise HTTPException(422, str(exc)) from exc

    @app.get("/v1/datasets", tags=["datasets"])
    async def list_datasets(s: SvcDep, _: Viewer) -> list[dict[str, Any]]:
        return await asyncio.to_thread(s.repo.list_datasets)

    @app.post("/v1/datasets/validate", tags=["datasets"])
    async def validate_dataset(body: DatasetUpload, s: SvcDep, _: Viewer) -> ValidationReport:
        return s.validate(_parse_upload(body))

    @app.post("/v1/datasets", status_code=201, tags=["datasets"])
    async def import_dataset(body: DatasetUpload, s: SvcDep, p: Runner_, response: Response) -> DatasetImportResponse:
        doc = _parse_upload(body)
        try:
            version, created, report = await asyncio.to_thread(
                lambda: s.import_dataset(doc, actor=f"api:{p.name}", note=body.note)
            )
        except InvalidDatasetError as exc:
            raise HTTPException(422, {"message": "dataset is invalid", "validation": exc.report.model_dump()}) from exc
        if not created:
            response.status_code = 200
        return DatasetImportResponse(version=version, created=created, validation=report)

    @app.get("/v1/datasets/{name}/versions", tags=["datasets"])
    async def dataset_versions(name: str, s: SvcDep, _: Viewer) -> list[DatasetVersionInfo]:
        return await asyncio.to_thread(s.repo.list_versions, name)

    @app.get("/v1/datasets/{name}", tags=["datasets"])
    async def get_dataset(name: str, s: SvcDep, _: Viewer, version: int | None = None) -> dict[str, Any]:
        info, doc = await asyncio.to_thread(s.repo.get_dataset, name, version)
        return {"version": info.model_dump(mode="json"), "document": doc.model_dump(mode="json")}

    async def _new_version(s: Services, name: str, p: Principal, change: Any, note: str) -> DatasetImportResponse:
        _, doc = await asyncio.to_thread(s.repo.get_dataset, name, None)
        new_doc = change(doc)
        try:
            version, created, report = await asyncio.to_thread(
                lambda: s.import_dataset(new_doc, actor=f"api:{p.name}", note=note)
            )
        except InvalidDatasetError as exc:
            raise HTTPException(
                422, {"message": "edit makes dataset invalid", "validation": exc.report.model_dump()}
            ) from exc
        return DatasetImportResponse(version=version, created=created, validation=report)

    @app.put("/v1/datasets/{name}/cases/{case_id}", tags=["datasets"])
    async def upsert_case(name: str, case_id: str, case: TestCase, s: SvcDep, p: Admin) -> DatasetImportResponse:
        """Add or replace one case. Creates a new dataset version (copy-on-write)."""
        if case.id != case_id:
            raise HTTPException(422, "case id in body must match the URL")

        def change(doc: DatasetDocument) -> DatasetDocument:
            cases = [c for c in doc.cases if c.id != case_id]
            idx = next((i for i, c in enumerate(doc.cases) if c.id == case_id), len(cases))
            cases.insert(idx, case)
            return doc.model_copy(update={"cases": cases})

        return await _new_version(s, name, p, change, f"upsert case {case_id}")

    @app.delete("/v1/datasets/{name}/cases/{case_id}", tags=["datasets"])
    async def delete_case(name: str, case_id: str, s: SvcDep, p: Admin) -> DatasetImportResponse:
        def change(doc: DatasetDocument) -> DatasetDocument:
            if not any(c.id == case_id for c in doc.cases):
                raise NotFoundError(f"case '{case_id}' not in dataset '{name}'")
            return doc.model_copy(update={"cases": [c for c in doc.cases if c.id != case_id]})

        return await _new_version(s, name, p, change, f"delete case {case_id}")

    # ----------------------------------------------------------- runs
    @app.post("/v1/runs", status_code=202, tags=["runs"])
    async def create_run(config: RunConfig, request: Request, s: SvcDep, p: Runner_) -> RunInfo:
        """Validate and start a run in the background. Poll GET /v1/runs/{id}."""
        if "script_file" in config.provider.options:
            # Server-side file paths are not accepted over the API (threat model T7).
            raise HTTPException(422, "provider.options.script_file is not allowed via the API; inline the script")
        manager: RunManager = request.app.state.runs
        if manager.active() >= manager.max_active:
            raise HTTPException(
                status.HTTP_429_TOO_MANY_REQUESTS, f"{manager.active()} runs active; limit is {manager.max_active}"
            )
        try:
            run = await s.runner.prepare(config, actor=f"api:{p.name}")
        except RunConfigError as exc:
            raise HTTPException(422, str(exc)) from exc
        manager.start(run.id)
        return run

    @app.get("/v1/runs", tags=["runs"])
    async def list_runs(
        s: SvcDep,
        _: Viewer,
        dataset: str | None = None,
        run_status: Annotated[RunStatus | None, Query(alias="status")] = None,
        limit: Annotated[int, Query(ge=1, le=500)] = 50,
        offset: Annotated[int, Query(ge=0)] = 0,
    ) -> list[RunInfo]:
        return await asyncio.to_thread(
            lambda: s.repo.list_runs(
                dataset=dataset, status=run_status.value if run_status else None, limit=limit, offset=offset
            )
        )

    @app.get("/v1/runs/{run_id}", tags=["runs"])
    async def get_run(run_id: str, s: SvcDep, _: Viewer) -> RunDetail:
        run, _r, m = await asyncio.to_thread(s.run_bundle, run_id)
        return RunDetail(run=run, metrics=m)

    @app.get("/v1/runs/{run_id}/results", tags=["runs"])
    async def get_results(run_id: str, s: SvcDep, _: Viewer) -> list[CaseResult]:
        await asyncio.to_thread(s.repo.get_run, run_id)
        return await asyncio.to_thread(s.repo.get_results, run_id)

    @app.post("/v1/runs/{run_id}/cancel", status_code=202, tags=["runs"])
    async def cancel_run(run_id: str, request: Request, s: SvcDep, p: Runner_) -> dict[str, Any]:
        run = await asyncio.to_thread(s.repo.get_run, run_id)
        if not request.app.state.runs.cancel(run_id):
            raise HTTPException(409, f"run is not active in this process (status: {run.status.value})")
        return {"run_id": run_id, "cancel_requested_by": p.name}

    @app.post("/v1/runs/{run_id}/resume", status_code=202, tags=["runs"])
    async def resume_run(run_id: str, request: Request, s: SvcDep, _: Runner_) -> RunInfo:
        run = await asyncio.to_thread(s.repo.get_run, run_id)
        if run.status not in (RunStatus.INTERRUPTED, RunStatus.CANCELLED, RunStatus.FAILED):
            raise HTTPException(
                409, f"only interrupted, cancelled or failed runs can be resumed (status: {run.status.value})"
            )
        manager: RunManager = request.app.state.runs
        if manager.active() >= manager.max_active:
            raise HTTPException(429, "too many active runs")
        # Set pending before returning so pollers never see the old terminal status.
        await asyncio.to_thread(s.repo.set_run_status, run_id, RunStatus.PENDING)
        manager.start(run_id)
        return await asyncio.to_thread(s.repo.get_run, run_id)

    @app.get("/v1/runs/{run_id}/report", tags=["reports"])
    async def report(
        run_id: str, s: SvcDep, _: Viewer, format: Literal["json", "junit", "markdown"] = "json"
    ) -> Response:
        run, results, metrics = await asyncio.to_thread(s.run_bundle, run_id)
        if format == "junit":
            return Response(junit_report(run, metrics, results), media_type="application/xml")
        if format == "markdown":
            return PlainTextResponse(markdown_report(run, metrics, results), media_type="text/markdown")
        return Response(json_report(run, metrics, results), media_type="application/json")

    # ------------------------------------------------ compare / gates
    @app.post("/v1/compare", tags=["comparison"])
    async def compare(body: CompareRequest, s: SvcDep, _: Viewer) -> Comparison:
        return await asyncio.to_thread(
            lambda: s.compare(body.baseline, body.candidate, allow_dataset_change=body.allow_dataset_change)
        )

    @app.post("/v1/gates/evaluate", tags=["gates"])
    async def gate(body: GateRequest, s: SvcDep, _: Runner_) -> GateResult:
        result, *_rest = await asyncio.to_thread(s.gate, body.run_id, body.policy, body.baseline)
        return result

    @app.get("/v1/baselines", tags=["baselines"])
    async def list_baselines(s: SvcDep, _: Viewer) -> list[dict[str, Any]]:
        return await asyncio.to_thread(s.repo.list_baselines)

    @app.get("/v1/baselines/{name}", tags=["baselines"])
    async def get_baseline(name: str, s: SvcDep, _: Viewer) -> dict[str, Any]:
        return await asyncio.to_thread(s.repo.get_baseline, name)

    @app.post("/v1/baselines", status_code=201, tags=["baselines"])
    async def approve_baseline(body: BaselineRequest, s: SvcDep, p: Admin) -> dict[str, Any]:
        await asyncio.to_thread(
            lambda: s.repo.approve_baseline(body.name, body.run_id, actor=f"api:{p.name}", note=body.note)
        )
        return await asyncio.to_thread(s.repo.get_baseline, body.name)

    @app.get("/v1/audit", tags=["audit"])
    async def audit(s: SvcDep, _: Admin, limit: int = Query(100, ge=1, le=1000)) -> list[dict[str, Any]]:
        return await asyncio.to_thread(s.repo.list_audit, limit)

    @app.exception_handler(ValidationError)
    async def _ve(_: Request, exc: ValidationError) -> JSONResponse:
        return JSONResponse({"detail": exc.errors(include_url=False)}, status_code=422)

    return app


def get_app() -> FastAPI:
    """Factory for ``uvicorn --factory aere.api.app:get_app``."""
    return create_app()
