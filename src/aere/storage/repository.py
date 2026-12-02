"""Persistence for datasets, runs, results, baselines and audit events.

All methods are synchronous and short. The async runner calls them through
``asyncio.to_thread`` (ADR-0002).
"""

from __future__ import annotations

import uuid
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import datetime
from typing import Any

from sqlalchemy import Engine, func, select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session, sessionmaker

from aere.datasets.hashing import content_hash
from aere.domain.models import (
    CaseResult,
    CaseStatus,
    DatasetDocument,
    DatasetVersionInfo,
    RunInfo,
    RunStatus,
    utcnow,
)
from aere.security.redaction import redact
from aere.storage.tables import (
    AuditEventRow,
    BaselineRow,
    CaseResultRow,
    DatasetRow,
    DatasetVersionRow,
    RunRow,
)


class NotFoundError(LookupError):
    pass


class ConflictError(RuntimeError):
    pass


def _aware(dt: datetime | None) -> datetime | None:
    # SQLite drops tzinfo; every timestamp AERE writes is UTC.
    if dt is not None and dt.tzinfo is None:
        from datetime import UTC

        return dt.replace(tzinfo=UTC)
    return dt


class Repository:
    def __init__(self, engine: Engine, *, store_raw_outputs: bool = True) -> None:
        self.engine = engine
        self._sessions = sessionmaker(engine, expire_on_commit=False)
        self.store_raw_outputs = store_raw_outputs

    @contextmanager
    def session(self) -> Iterator[Session]:
        with self._sessions.begin() as s:
            yield s

    # ------------------------------------------------------------------ audit
    def audit(self, s: Session, actor: str, action: str, target: str, details: dict[str, Any] | None = None) -> None:
        s.add(AuditEventRow(at=utcnow(), actor=actor, action=action, target=target, details=redact(details or {})))

    def list_audit(self, limit: int = 100) -> list[dict[str, Any]]:
        with self.session() as s:
            rows = s.scalars(select(AuditEventRow).order_by(AuditEventRow.id.desc()).limit(limit)).all()
            return [
                {"at": _aware(r.at), "actor": r.actor, "action": r.action, "target": r.target, "details": r.details}
                for r in rows
            ]

    # --------------------------------------------------------------- datasets
    def save_dataset(
        self, doc: DatasetDocument, *, actor: str, note: str | None = None
    ) -> tuple[DatasetVersionInfo, bool]:
        """Store ``doc`` as a new version. Returns (version, created). Identical content is not duplicated."""
        h = content_hash(doc)
        with self.session() as s:
            ds = s.get(DatasetRow, doc.name)
            if ds is None:
                s.add(DatasetRow(name=doc.name, description=doc.description, created_at=utcnow()))
                s.flush()
            elif doc.description and ds.description != doc.description:
                ds.description = doc.description
            existing = s.scalars(
                select(DatasetVersionRow)
                .where(DatasetVersionRow.dataset_name == doc.name, DatasetVersionRow.content_hash == h)
                .order_by(DatasetVersionRow.version.desc())
            ).first()
            if existing is not None:
                return self._version_info(existing), False
            latest = s.scalar(
                select(func.max(DatasetVersionRow.version)).where(DatasetVersionRow.dataset_name == doc.name)
            )
            row = DatasetVersionRow(
                id=str(uuid.uuid4()),
                dataset_name=doc.name,
                version=(latest or 0) + 1,
                content_hash=h,
                document=doc.model_dump(mode="json"),
                case_count=len(doc.cases),
                created_at=utcnow(),
                created_by=actor,
                note=note,
            )
            s.add(row)
            self.audit(
                s,
                actor,
                "dataset.version_created",
                f"{doc.name}@{row.version}",
                {"content_hash": h, "cases": len(doc.cases), "note": note},
            )
            try:
                s.flush()
            except IntegrityError as exc:  # concurrent import of the same dataset
                raise ConflictError(f"concurrent update of dataset '{doc.name}', retry") from exc
            return self._version_info(row), True

    @staticmethod
    def _version_info(r: DatasetVersionRow) -> DatasetVersionInfo:
        return DatasetVersionInfo(
            id=r.id,
            dataset_name=r.dataset_name,
            version=r.version,
            content_hash=r.content_hash,
            case_count=r.case_count,
            created_at=_aware(r.created_at) or r.created_at,
            created_by=r.created_by,
            note=r.note,
        )

    def list_datasets(self) -> list[dict[str, Any]]:
        with self.session() as s:
            latest = (
                select(DatasetVersionRow.dataset_name, func.max(DatasetVersionRow.version).label("v"))
                .group_by(DatasetVersionRow.dataset_name)
                .subquery()
            )
            rows = s.execute(
                select(DatasetRow, latest.c.v)
                .join(latest, latest.c.dataset_name == DatasetRow.name)
                .order_by(DatasetRow.name)
            ).all()
            return [{"name": d.name, "description": d.description, "latest_version": v} for d, v in rows]

    def list_versions(self, name: str) -> list[DatasetVersionInfo]:
        with self.session() as s:
            rows = s.scalars(
                select(DatasetVersionRow)
                .where(DatasetVersionRow.dataset_name == name)
                .order_by(DatasetVersionRow.version)
            ).all()
            if not rows:
                raise NotFoundError(f"dataset '{name}' not found")
            return [self._version_info(r) for r in rows]

    def get_dataset(self, name: str, version: int | None = None) -> tuple[DatasetVersionInfo, DatasetDocument]:
        with self.session() as s:
            q = select(DatasetVersionRow).where(DatasetVersionRow.dataset_name == name)
            q = (
                q.where(DatasetVersionRow.version == version)
                if version
                else q.order_by(DatasetVersionRow.version.desc())
            )
            row = s.scalars(q).first()
            if row is None:
                raise NotFoundError(f"dataset '{name}'" + (f" version {version}" if version else "") + " not found")
            return self._version_info(row), DatasetDocument.model_validate(row.document)

    def get_dataset_by_version_id(self, version_id: str) -> tuple[DatasetVersionInfo, DatasetDocument]:
        with self.session() as s:
            row = s.get(DatasetVersionRow, version_id)
            if row is None:
                raise NotFoundError(f"dataset version {version_id} not found")
            return self._version_info(row), DatasetDocument.model_validate(row.document)

    # ------------------------------------------------------------------- runs
    def create_run(
        self, *, version: DatasetVersionInfo, config: dict[str, Any], total_cases: int, actor: str
    ) -> RunInfo:
        row = RunRow(
            id=str(uuid.uuid4()),
            status=RunStatus.PENDING.value,
            dataset_version_id=version.id,
            dataset_name=version.dataset_name,
            dataset_version=version.version,
            dataset_content_hash=version.content_hash,
            config=redact(config),
            total_cases=total_cases,
            created_at=utcnow(),
            created_by=actor,
        )
        with self.session() as s:
            s.add(row)
        return self._run_info(row, 0)

    def set_run_status(self, run_id: str, status: RunStatus, *, error: str | None = None) -> None:
        values: dict[str, Any] = {"status": status.value}
        now = utcnow()
        if status == RunStatus.PENDING:
            values["finished_at"] = None
            values["error"] = None
        elif status == RunStatus.RUNNING:
            values["started_at"] = now
            values["finished_at"] = None
            values["error"] = None
        elif status in (RunStatus.COMPLETED, RunStatus.CANCELLED, RunStatus.FAILED, RunStatus.INTERRUPTED):
            values["finished_at"] = now
        if error is not None:
            values["error"] = error
        with self.session() as s:
            res = s.execute(update(RunRow).where(RunRow.id == run_id).values(**values))
            if res.rowcount == 0:  # type: ignore[attr-defined]
                raise NotFoundError(f"run {run_id} not found")

    def mark_interrupted_runs(self) -> int:
        """Runs still marked running/pending belong to a process that died (ADR-0002)."""
        with self.session() as s:
            res = s.execute(
                update(RunRow)
                .where(RunRow.status.in_([RunStatus.RUNNING.value, RunStatus.PENDING.value]))
                .values(
                    status=RunStatus.INTERRUPTED.value,
                    finished_at=utcnow(),
                    error="process stopped during run; resumable",
                )
            )
            return int(res.rowcount)  # type: ignore[attr-defined]

    def _run_info(self, r: RunRow, completed: int) -> RunInfo:
        return RunInfo(
            id=r.id,
            status=RunStatus(r.status),
            dataset_name=r.dataset_name,
            dataset_version=r.dataset_version,
            dataset_version_id=r.dataset_version_id,
            dataset_content_hash=r.dataset_content_hash,
            config=r.config,
            total_cases=r.total_cases,
            completed_cases=completed,
            created_at=_aware(r.created_at) or r.created_at,
            started_at=_aware(r.started_at),
            finished_at=_aware(r.finished_at),
            created_by=r.created_by,
            error=r.error,
        )

    def get_run(self, run_id: str) -> RunInfo:
        with self.session() as s:
            row = s.get(RunRow, run_id)
            if row is None:
                raise NotFoundError(f"run {run_id} not found")
            done = s.scalar(
                select(func.count())
                .select_from(CaseResultRow)
                .where(CaseResultRow.run_id == run_id, CaseResultRow.status != CaseStatus.CANCELLED.value)
            )
            return self._run_info(row, int(done or 0))

    def list_runs(
        self, *, dataset: str | None = None, status: str | None = None, limit: int = 50, offset: int = 0
    ) -> list[RunInfo]:
        with self.session() as s:
            q = select(RunRow).order_by(RunRow.created_at.desc()).limit(limit).offset(offset)
            if dataset:
                q = q.where(RunRow.dataset_name == dataset)
            if status:
                q = q.where(RunRow.status == status)
            rows = s.scalars(q).all()
            counts = (
                dict(
                    s.execute(
                        select(CaseResultRow.run_id, func.count())
                        .where(
                            CaseResultRow.run_id.in_([r.id for r in rows]),
                            CaseResultRow.status != CaseStatus.CANCELLED.value,
                        )
                        .group_by(CaseResultRow.run_id)
                    ).all()
                )
                if rows
                else {}
            )
            return [self._run_info(r, int(counts.get(r.id, 0))) for r in rows]

    # ---------------------------------------------------------------- results
    def save_result(self, result: CaseResult) -> None:
        """Insert or replace a case result (replace supports resuming a cancelled case)."""
        data = result.model_dump(mode="json")
        with self.session() as s:
            existing = s.scalars(
                select(CaseResultRow).where(
                    CaseResultRow.run_id == result.run_id, CaseResultRow.case_id == result.case_id
                )
            ).first()
            row = existing or CaseResultRow(run_id=result.run_id, case_id=result.case_id)
            row.case_hash = result.case_hash
            row.status = result.status.value
            row.failure_category = result.failure_category.value if result.failure_category else None
            row.severity = result.severity.value
            row.tags = list(result.tags)
            row.output = result.output if self.store_raw_outputs else None
            row.tool_calls = data["tool_calls"]
            row.error = redact(data["error"]) if data["error"] else None
            row.evaluator_results = redact(data["evaluator_results"])
            row.latency_ms = result.latency_ms
            row.attempts = result.attempts
            row.input_tokens = result.input_tokens
            row.output_tokens = result.output_tokens
            row.estimated_cost_usd = result.estimated_cost_usd
            row.started_at = result.started_at
            row.finished_at = result.finished_at
            if existing is None:
                s.add(row)

    def get_results(self, run_id: str) -> list[CaseResult]:
        with self.session() as s:
            rows = s.scalars(
                select(CaseResultRow).where(CaseResultRow.run_id == run_id).order_by(CaseResultRow.id)
            ).all()
            return [
                CaseResult(
                    run_id=r.run_id,
                    case_id=r.case_id,
                    case_hash=r.case_hash,
                    status=CaseStatus(r.status),
                    failure_category=r.failure_category,
                    severity=r.severity,
                    tags=r.tags,
                    output=r.output,
                    tool_calls=r.tool_calls,
                    error=r.error,
                    evaluator_results=r.evaluator_results,
                    latency_ms=r.latency_ms,
                    attempts=r.attempts,
                    input_tokens=r.input_tokens,
                    output_tokens=r.output_tokens,
                    estimated_cost_usd=r.estimated_cost_usd,
                    started_at=_aware(r.started_at) or r.started_at,
                    finished_at=_aware(r.finished_at) or r.finished_at,
                )
                for r in rows
            ]

    def finished_case_ids(self, run_id: str) -> set[str]:
        """Cases with a final result. Cancelled cases are not final and are re-run on resume."""
        with self.session() as s:
            return set(
                s.scalars(
                    select(CaseResultRow.case_id).where(
                        CaseResultRow.run_id == run_id, CaseResultRow.status != CaseStatus.CANCELLED.value
                    )
                ).all()
            )

    # -------------------------------------------------------------- baselines
    def approve_baseline(self, name: str, run_id: str, *, actor: str, note: str | None = None) -> None:
        run = self.get_run(run_id)
        if run.status != RunStatus.COMPLETED:
            raise ConflictError(f"only completed runs can be baselines; run {run_id} is {run.status.value}")
        with self.session() as s:
            prev = s.get(BaselineRow, name)
            previous_run = prev.run_id if prev else None
            if prev is None:
                s.add(BaselineRow(name=name, run_id=run_id, approved_by=actor, approved_at=utcnow(), note=note))
            else:
                prev.run_id, prev.approved_by, prev.approved_at, prev.note = run_id, actor, utcnow(), note
            self.audit(
                s, actor, "baseline.approved", name, {"run_id": run_id, "previous_run_id": previous_run, "note": note}
            )

    def get_baseline(self, name: str) -> dict[str, Any]:
        with self.session() as s:
            row = s.get(BaselineRow, name)
            if row is None:
                raise NotFoundError(f"baseline '{name}' not found")
            return {
                "name": row.name,
                "run_id": row.run_id,
                "approved_by": row.approved_by,
                "approved_at": _aware(row.approved_at),
                "note": row.note,
            }

    def list_baselines(self) -> list[dict[str, Any]]:
        with self.session() as s:
            return [
                {"name": r.name, "run_id": r.run_id, "approved_by": r.approved_by, "approved_at": _aware(r.approved_at)}
                for r in s.scalars(select(BaselineRow).order_by(BaselineRow.name)).all()
            ]

    def record(self, actor: str, action: str, target: str, details: dict[str, Any] | None = None) -> None:
        with self.session() as s:
            self.audit(s, actor, action, target, details)
