"""Use cases shared by the CLI and the API. Neither interface contains business logic."""

from __future__ import annotations

import os
from dataclasses import dataclass

from aere.compare.compare import Comparison, IncompatibleRunsError, compare_runs
from aere.datasets.validation import ValidationReport, validate_document
from aere.domain.models import CaseResult, DatasetDocument, DatasetVersionInfo, RunInfo
from aere.engine.runner import Runner
from aere.evaluators.registry import EvaluatorRegistry, default_registry
from aere.gates.policy import GatePolicy, GateResult, evaluate_gate
from aere.metrics.aggregate import RunMetrics, compute
from aere.metrics.pricing import PricingTable
from aere.storage.db import make_engine, upgrade
from aere.storage.repository import NotFoundError, Repository


class InvalidDatasetError(ValueError):
    def __init__(self, report: ValidationReport) -> None:
        super().__init__("; ".join(f"{i.case_id or '-'}: {i.message}" for i in report.errors))
        self.report = report


def _env_bool(name: str, default: bool) -> bool:
    raw = os.environ.get(name)
    return default if raw is None else raw.strip().lower() in ("1", "true", "yes", "on")


@dataclass
class Services:
    repo: Repository
    registry: EvaluatorRegistry
    runner: Runner

    @classmethod
    def create(cls, database_url: str | None = None, pricing_file: str | None = None, migrate: bool = True) -> Services:
        engine = make_engine(database_url)
        if migrate:
            upgrade(engine)
        repo = Repository(engine, store_raw_outputs=_env_bool("AERE_STORE_RAW_OUTPUTS", True))
        registry = default_registry()
        runner = Runner(repo, registry, pricing=PricingTable.load(pricing_file))
        return cls(repo=repo, registry=registry, runner=runner)

    # ---------------------------------------------------------------- datasets
    def validate(self, doc: DatasetDocument) -> ValidationReport:
        return validate_document(doc, self.registry.names())

    def import_dataset(
        self, doc: DatasetDocument, *, actor: str, note: str | None = None
    ) -> tuple[DatasetVersionInfo, bool, ValidationReport]:
        report = self.validate(doc)
        if not report.ok:
            raise InvalidDatasetError(report)
        version, created = self.repo.save_dataset(doc, actor=actor, note=note)
        return version, created, report

    # ---------------------------------------------------------------- results
    def run_bundle(self, run_id: str) -> tuple[RunInfo, list[CaseResult], RunMetrics]:
        run = self.repo.get_run(run_id)
        results = self.repo.get_results(run_id)
        return run, results, compute(results)

    def resolve_run_ref(self, ref: str) -> str:
        """Accept a run id or ``baseline:<name>``."""
        if ref.startswith("baseline:"):
            return str(self.repo.get_baseline(ref.split(":", 1)[1])["run_id"])
        return ref

    def compare(self, baseline_ref: str, candidate_id: str, *, allow_dataset_change: bool = False) -> Comparison:
        b_id = self.resolve_run_ref(baseline_ref)
        b_run, b_res, _ = self.run_bundle(b_id)
        c_run, c_res, _ = self.run_bundle(candidate_id)
        return compare_runs(b_run, b_res, c_run, c_res, allow_dataset_change=allow_dataset_change)

    def gate(
        self, run_id: str, policy: GatePolicy, baseline_ref: str | None = None
    ) -> tuple[GateResult, RunInfo, list[CaseResult], RunMetrics, Comparison | None]:
        run, results, metrics = self.run_bundle(run_id)
        comparison: Comparison | None = None
        comparison_error: str | None = None
        if baseline_ref:
            try:
                comparison = self.compare(
                    baseline_ref,
                    run_id,
                    allow_dataset_change=bool(policy.regression and policy.regression.allow_dataset_change),
                )
            except (IncompatibleRunsError, NotFoundError) as exc:
                comparison_error = f"cannot compare with baseline: {exc}"
        result = evaluate_gate(policy, run, metrics, comparison, comparison_error)
        return result, run, results, metrics, comparison
