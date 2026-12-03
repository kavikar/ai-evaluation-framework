"""``aere`` command-line interface.

Exit codes (stable, for CI):
  0  success / gate PASS
  1  gate FAIL (quality)
  2  usage or configuration error (bad arguments, invalid dataset, unknown run)
  3  gate ERROR / evaluation could not be trusted (infrastructure, incomplete run)
  130 interrupted (Ctrl-C); the run is resumable
"""

from __future__ import annotations

import argparse
import asyncio
import contextlib
import getpass
import json
import os
import signal
import sys
from pathlib import Path
from typing import Any

import yaml
from pydantic import ValidationError

from aere import __version__
from aere.compare.compare import IncompatibleRunsError
from aere.datasets.loader import DatasetParseError, dump, load_file
from aere.domain.models import CaseResult, CaseStatus, JudgeConfig, ProviderConfig, RunConfig, RunStatus
from aere.engine.runner import RunConfigError
from aere.gates.policy import ExitCode, GatePolicy
from aere.integrations.promptfoo import PromptfooError
from aere.judges.calibration import CalibrationError
from aere.observability.logging import configure as configure_logging
from aere.reporting.reports import json_report, junit_report, markdown_report
from aere.services import InvalidDatasetError, Services
from aere.storage.repository import ConflictError, NotFoundError


class UsageError(Exception):
    pass


def _actor(args: argparse.Namespace) -> str:
    return getattr(args, "actor", None) or os.environ.get("AERE_ACTOR") or f"cli:{getpass.getuser()}"


def _out(args: argparse.Namespace, data: Any, human: str) -> None:
    if getattr(args, "json", False):
        print(json.dumps(data, indent=2, default=str))
    else:
        print(human)


def _write(path: str | None, text: str) -> None:
    if path:
        Path(path).parent.mkdir(parents=True, exist_ok=True)
        Path(path).write_text(text, encoding="utf-8")
    else:
        sys.stdout.write(text)


# --------------------------------------------------------------------- dataset
def cmd_dataset_import(svc: Services, args: argparse.Namespace) -> int:
    doc = load_file(args.path, name=args.name)
    version, created, report = svc.import_dataset(doc, actor=_actor(args), note=args.note)
    for w in report.warnings:
        print(f"warning: {w.case_id or '-'}: {w.message}", file=sys.stderr)
    verb = "imported" if created else "unchanged (identical content)"
    _out(
        args,
        version.model_dump(mode="json") | {"created": created},
        f"{doc.name} v{version.version} {verb}: {version.case_count} cases, hash {version.content_hash[:12]}",
    )
    return 0


def cmd_dataset_validate(svc: Services, args: argparse.Namespace) -> int:
    if Path(args.target).is_file():
        doc = load_file(args.target, name=args.name)
    else:
        _, doc = svc.repo.get_dataset(args.target, args.version)
    report = svc.validate(doc)
    lines = [f"{doc.name}: {report.case_count} cases, {len(report.errors)} errors, {len(report.warnings)} warnings"]
    lines += [f"  {i.level}: {i.case_id or '-'}: {i.message}" for i in report.issues]
    _out(args, report.model_dump(mode="json"), "\n".join(lines))
    return 0 if report.ok else int(ExitCode.USAGE)


def cmd_dataset_list(svc: Services, args: argparse.Namespace) -> int:
    rows = svc.repo.list_datasets()
    _out(
        args,
        rows,
        "\n".join(f"{r['name']:30} v{r['latest_version']}  {r['description']}" for r in rows) or "no datasets",
    )
    return 0


def cmd_dataset_versions(svc: Services, args: argparse.Namespace) -> int:
    vs = svc.repo.list_versions(args.name)
    _out(
        args,
        [v.model_dump(mode="json") for v in vs],
        "\n".join(
            f"v{v.version}  {v.content_hash[:12]}  {v.case_count:5} cases  "
            f"{v.created_at:%Y-%m-%d %H:%M}  {v.created_by or ''}  {v.note or ''}"
            for v in vs
        ),
    )
    return 0


def cmd_dataset_export(svc: Services, args: argparse.Namespace) -> int:
    _, doc = svc.repo.get_dataset(args.name, args.version)
    _write(args.output, dump(doc, args.format))
    return 0


# ------------------------------------------------------------------------- run
def _load_provider(args: argparse.Namespace) -> ProviderConfig:
    if args.provider_config:
        data = yaml.safe_load(Path(args.provider_config).read_text(encoding="utf-8")) or {}
        cfg = ProviderConfig.model_validate(data)
    else:
        cfg = ProviderConfig(type=args.provider)
    updates: dict[str, Any] = {}
    if args.model:
        updates["model"] = args.model
    if args.base_url:
        updates["base_url"] = args.base_url
    if args.api_key_env:
        updates["api_key_env"] = args.api_key_env
    if args.mock_script:
        updates["options"] = {**cfg.options, "script_file": str(Path(args.mock_script).resolve())}
    return cfg.model_copy(update=updates)


def _judge_from_data(data: dict[str, Any], base: Path) -> JudgeConfig:
    script = (data.get("provider") or {}).get("options", {}).get("script_file")
    if script:  # resolve relative to the config file
        data["provider"]["options"]["script_file"] = str((base / script).resolve())
    return JudgeConfig.model_validate(data)


def _load_judge(path: str | None) -> JudgeConfig | None:
    if not path:
        return None
    data = yaml.safe_load(Path(path).read_text(encoding="utf-8")) or {}
    data.pop("name", None)  # judge configs may double as calibration candidates
    return _judge_from_data(data, Path(path).parent)


def _progress(quiet: bool) -> Any:
    def fn(done: int, total: int, r: CaseResult) -> None:
        if quiet:
            return
        mark = {CaseStatus.PASSED: ".", CaseStatus.FAILED: "F", CaseStatus.ERROR: "E"}.get(r.status, "?")
        print(f"[{done}/{total}] {mark} {r.case_id}", file=sys.stderr)

    return fn


async def _execute(svc: Services, coro_factory: Any) -> Any:
    cancel = asyncio.Event()
    loop = asyncio.get_running_loop()
    # SIGTERM (e.g. a cancelled CI job): graceful cancel; finished results are kept, the rest marked cancelled.
    # Ctrl-C (SIGINT): the run is marked interrupted and can be resumed with --resume.
    with contextlib.suppress(NotImplementedError, RuntimeError):  # pragma: no cover - Windows
        loop.add_signal_handler(signal.SIGTERM, cancel.set)
    return await coro_factory(cancel)


def cmd_run(svc: Services, args: argparse.Namespace) -> int:
    if args.resume:
        run = svc.repo.get_run(args.resume)
        if run.status == RunStatus.COMPLETED:
            raise UsageError(f"run {run.id} is already completed")
        info = asyncio.run(
            _execute(svc, lambda c: svc.runner.execute(run.id, progress=_progress(args.quiet), cancel=c))
        )
    else:
        if not args.dataset:
            raise UsageError("--dataset is required (or use --resume RUN_ID)")
        config = RunConfig(
            dataset=args.dataset,
            dataset_version=args.dataset_version,
            provider=_load_provider(args),
            evaluators=args.evaluator or [],
            judge=_load_judge(args.judge_config),
            seed=args.seed,
            tags=args.tag or [],
            labels=dict(kv.split("=", 1) for kv in (args.label or [])),
            limits={
                k: v
                for k, v in {
                    "concurrency": args.concurrency,
                    "timeout_seconds": args.timeout,
                    "max_attempts": args.max_attempts,
                    "requests_per_second": args.rps,
                    "max_estimated_cost_usd": args.max_cost,
                }.items()
                if v is not None
            },
        )
        info = asyncio.run(
            _execute(
                svc, lambda c: svc.runner.run(config, actor=_actor(args), progress=_progress(args.quiet), cancel=c)
            )
        )

    run, _results, m = svc.run_bundle(info.id)
    summary = (
        f"run {run.id}  status={run.status.value}  passed={m.passed} failed={m.failed} "
        f"errors={m.errored} cancelled={m.cancelled}  success_rate="
        f"{'n/a' if m.task_success_rate is None else f'{m.task_success_rate:.1%}'}"
    )
    _out(args, {"run": run.model_dump(mode="json"), "metrics": m.model_dump(mode="json")}, summary)
    if args.baseline_name and run.status == RunStatus.COMPLETED:
        svc.repo.approve_baseline(args.baseline_name, run.id, actor=_actor(args), note="set by aere run --set-baseline")
    # `aere run` itself only fails on run-level problems; quality verdicts are `aere gate`'s job.
    return 0 if run.status in (RunStatus.COMPLETED, RunStatus.CANCELLED) else int(ExitCode.ERROR)


def cmd_runs(svc: Services, args: argparse.Namespace) -> int:
    runs = svc.repo.list_runs(dataset=args.dataset, limit=args.limit)
    _out(
        args,
        [r.model_dump(mode="json") for r in runs],
        "\n".join(
            f"{r.id}  {r.created_at:%Y-%m-%d %H:%M}  {r.status.value:11} {r.dataset_name} v{r.dataset_version}  "
            f"{r.completed_cases}/{r.total_cases}  {r.config.get('run_config', {}).get('provider', {}).get('type', '')}"
            for r in runs
        )
        or "no runs",
    )
    return 0


def cmd_status(svc: Services, args: argparse.Namespace) -> int:
    run, _, m = svc.run_bundle(args.run_id)
    _out(
        args,
        {"run": run.model_dump(mode="json"), "metrics": m.model_dump(mode="json")},
        f"{run.id} {run.status.value} {run.completed_cases}/{run.total_cases}"
        + (f"  error: {run.error}" if run.error else ""),
    )
    return 0


# ----------------------------------------------------------------- comparison
def cmd_compare(svc: Services, args: argparse.Namespace) -> int:
    cmp = svc.compare(args.baseline, args.candidate, allow_dataset_change=args.allow_dataset_change)
    lines = [
        f"compared {cmp.compared_cases} cases  "
        f"(baseline {cmp.baseline_run_id[:8]} -> candidate {cmp.candidate_run_id[:8]})"
    ]
    for name, d in cmp.metrics.items():
        if d.baseline is None and d.candidate is None:
            continue

        def f(v: float | None) -> str:
            return "n/a" if v is None else f"{v:.4g}"

        lines.append(f"  {name:32} {f(d.baseline):>10} -> {f(d.candidate):>10}  delta {f(d.delta)}")
    lines.append("transitions: " + ", ".join(f"{k}={v}" for k, v in cmp.transitions.items() if v))
    lines += [f"  NEWLY FAILING {c.case_id} ({c.severity}, {c.candidate_status})" for c in cmp.newly_failing]
    lines += [f"  recovered     {c.case_id}" for c in cmp.recovered]
    lines += [f"warning: {w}" for w in cmp.warnings]
    _out(args, cmp.model_dump(mode="json"), "\n".join(lines))
    return 0


def cmd_gate(svc: Services, args: argparse.Namespace) -> int:
    policy = GatePolicy.load(args.policy)
    result, run, results, metrics, cmp = svc.gate(args.run, policy, args.baseline)
    if args.junit:
        _write(args.junit, junit_report(run, metrics, results))
    if args.json_out:
        _write(args.json_out, json_report(run, metrics, results, gate=result, comparison=cmp))
    md = markdown_report(run, metrics, results, gate=result, comparison=cmp)
    if args.markdown:
        _write(args.markdown, md)
    summary_file = os.environ.get("GITHUB_STEP_SUMMARY")
    if summary_file and args.github_summary:
        with open(summary_file, "a", encoding="utf-8") as fh:
            fh.write(md)
    lines = [result.summary] + [
        f"  [{c.outcome if isinstance(c.outcome, str) else c.outcome.value}] {c.message}" for c in result.checks
    ]
    _out(args, result.model_dump(mode="json"), "\n".join(lines))
    return result.exit_code


def cmd_report(svc: Services, args: argparse.Namespace) -> int:
    run, results, metrics = svc.run_bundle(args.run)
    text = {"json": json_report, "junit": junit_report, "markdown": markdown_report}[args.format](run, metrics, results)
    _write(args.output, text)
    return 0


def cmd_baseline(svc: Services, args: argparse.Namespace) -> int:
    if args.baseline_cmd == "approve":
        svc.repo.approve_baseline(args.name, args.run, actor=_actor(args), note=args.note)
        print(f"baseline '{args.name}' -> run {args.run}")
    elif args.baseline_cmd == "show":
        b = svc.repo.get_baseline(args.name)
        _out(args, b, f"{b['name']} -> {b['run_id']} (approved by {b['approved_by']} at {b['approved_at']})")
    else:
        rows = svc.repo.list_baselines()
        _out(args, rows, "\n".join(f"{r['name']:20} {r['run_id']}  {r['approved_by']}" for r in rows) or "no baselines")
    return 0


def cmd_evaluators(svc: Services, args: argparse.Namespace) -> int:
    infos = svc.registry.infos()
    _out(
        args,
        [i.__dict__ for i in infos],
        "\n".join(f"{i.name} v{i.version} ({i.kind})\n  {i.definition}\n  limits: {i.limitations}" for i in infos),
    )
    return 0


def cmd_promptfoo(svc: Services, args: argparse.Namespace) -> int:
    from aere.integrations import promptfoo as pf

    if args.promptfoo_cmd == "export":
        info, doc = svc.repo.get_dataset(args.dataset, args.dataset_version)
        prompts: dict[str, str] = {}
        for item in args.prompt or []:
            label, _, path = item.partition("=")
            if not path:
                raise UsageError("--prompt must be LABEL=FILE")
            prompts[label] = Path(path).read_text(encoding="utf-8")
        report = pf.export_config(doc, info, _load_provider(args), args.output, prompts or None)
        for cid, checks in report.skipped_checks.items():
            print(f"note: {cid}: not exported: {', '.join(checks)}", file=sys.stderr)
        if report.skipped_cases:
            print(
                f"warning: {len(report.skipped_cases)} cases had no exportable checks and were skipped: "
                f"{', '.join(report.skipped_cases)}",
                file=sys.stderr,
            )
        _out(
            args,
            {
                "config": str(report.config_path),
                "exported_cases": report.exported_cases,
                "skipped_cases": report.skipped_cases,
                "skipped_checks": report.skipped_checks,
            },
            f"wrote {report.config_path} ({report.exported_cases} cases). Run it with:\n"
            + "".join(f"  export {k}={v}\n" for k, v in pf.PROMPTFOO_SAFE_ENV.items())
            + f"  export PROMPTFOO_PYTHON={sys.executable}\n"
            f"  (cd {args.output} && npx promptfoo@0.126.0 eval -c promptfooconfig.yaml -o results.json --no-cache)",
        )
        return 0
    runs = pf.import_results(
        svc.repo, args.results, actor=_actor(args), dataset=args.dataset, manifest_path=args.manifest
    )
    _out(
        args,
        [r.model_dump(mode="json") for r in runs],
        "\n".join(f"imported run {r.id}  prompt={r.config.get('prompt_label')}  cases={r.total_cases}" for r in runs),
    )
    return 0


def _load_candidate(path: str) -> Any:
    """A candidate file is a JudgeConfig YAML with an optional ``name`` (default: file stem)."""
    from aere.judges.calibration import Candidate

    data = yaml.safe_load(Path(path).read_text(encoding="utf-8")) or {}
    name = data.pop("name", None) or Path(path).stem
    return Candidate(name=name, judge=_judge_from_data(data, Path(path).parent))


def cmd_judge_calibrate(svc: Services, args: argparse.Namespace) -> int:
    from aere.judges import calibration as cal

    cset = cal.CalibrationSet.load(args.set)
    policy = cal.SelectionPolicy.model_validate(yaml.safe_load(Path(args.policy).read_text())) if args.policy else None
    candidates = [_load_candidate(p) for p in args.candidate]
    report = asyncio.run(
        cal.calibrate(
            cset,
            candidates,
            svc.registry,
            policy=policy,
            pricing=svc.runner.pricing,
            include_draft=args.include_draft,
            probes=not args.no_probes,
            concurrency=args.concurrency,
            max_cost_usd=args.max_cost,
        )
    )
    md = cal.markdown(report)
    if args.output:
        _write(args.output, report.model_dump_json(indent=2))
    if args.markdown:
        _write(args.markdown, md)
    svc.repo.record(
        _actor(args),
        "judge.calibrated",
        cset.name,
        {
            "version": cset.version,
            "labels_used": report.labels_used,
            "recommended": report.recommended,
            "candidates": {r.name: {"kappa": r.kappa, "eligible": r.eligible} for r in report.candidates},
        },
    )
    _out(args, report.model_dump(mode="json", exclude={"candidates": {"__all__": {"judgments"}}}), md)
    return 0 if report.recommended else int(ExitCode.FAIL)


def cmd_judge_labels(svc: Services, args: argparse.Namespace) -> int:
    """Interactive review of draft labels. Approve, flip or reject each one; saves after every answer."""
    from aere.judges import calibration as cal

    cset = cal.CalibrationSet.load(args.set)
    header = "".join(
        line for line in Path(args.set).read_text(encoding="utf-8").splitlines(True) if line.startswith("#")
    )
    if args.stats or not sys.stdin.isatty():
        _out(
            args,
            cset.label_counts(),
            "\n".join(
                f"{status:9} " + ", ".join(f"{k}={v}" for k, v in c.items())
                for status, c in cset.label_counts().items()
            ),
        )
        if not args.stats:
            print("review needs an interactive terminal", file=sys.stderr)
            return int(ExitCode.USAGE)
        return 0
    reviewer = args.reviewer or _actor(args)
    todo = [i for i in cset.items if i.label_status == "draft"]
    print(f"{len(todo)} draft labels. Keys: [a]pprove  [f]lip label and approve  [r]eject item  [s]kip  [q]uit")
    for n, item in enumerate(todo, 1):
        print(f"\n--- {n}/{len(todo)}  {item.id}  tags={item.tags}")
        for i, doc in enumerate(item.context, 1):
            print(f"[doc {i}] {doc}")
        print(f"QUESTION: {item.input}\nANSWER:   {item.response}")
        if item.reference:
            print(f"REFERENCE: {item.reference}")
        print(f"DRAFT LABEL: {item.label.upper()}  ({item.labeler}) because: {item.label_reason}")
        while True:
            choice = input("> ").strip().lower()[:1]
            if choice in ("a", "f", "r", "s", "q"):
                break
        if choice == "q":
            break
        if choice == "s":
            continue
        if choice == "f":
            item.label = "pass" if item.label == "fail" else "fail"
            item.label_reason = input("why? > ").strip() or item.label_reason
        item.label_status = "rejected" if choice == "r" else "approved"
        item.labeler = reviewer
        cset.save(args.set, header)
    print(f"saved {args.set}: {cset.label_counts()}")
    return 0


def cmd_api_key_hash(args: argparse.Namespace) -> int:
    from aere.api.auth import hash_key

    key = sys.stdin.readline().strip() if not sys.stdin.isatty() else getpass.getpass("API key: ")
    if len(key) < 24:
        print("error: use a key of at least 24 random characters", file=sys.stderr)
        return int(ExitCode.USAGE)
    print(hash_key(key))
    return 0


def cmd_serve(args: argparse.Namespace) -> int:
    import uvicorn

    if args.db:
        os.environ["AERE_DATABASE_URL"] = args.db
    uvicorn.run("aere.api.app:get_app", factory=True, host=args.host, port=args.port, log_level="info")
    return 0


def cmd_db_upgrade(svc: Services, args: argparse.Namespace) -> int:
    print("database is at the latest schema")  # Services.create already migrated
    return 0


# ---------------------------------------------------------------------- parser
def build_parser() -> argparse.ArgumentParser:
    def global_opts(parser: argparse.ArgumentParser, suppress: bool) -> None:
        d: dict[str, Any] = {"default": argparse.SUPPRESS} if suppress else {}
        parser.add_argument("--db", help="database URL (default: $AERE_DATABASE_URL or sqlite:///.aere/aere.db)", **d)
        parser.add_argument("--pricing", help="pricing YAML for cost estimates (default: $AERE_PRICING_FILE)", **d)
        parser.add_argument("--actor", help="name recorded in audit events", **d)
        parser.add_argument("--json", action="store_true", help="machine-readable output", **d)
        parser.add_argument("--log-level", **d)

    # Global options are accepted before or after the subcommand.
    common = argparse.ArgumentParser(add_help=False)
    global_opts(common, suppress=True)
    p = argparse.ArgumentParser(prog="aere", description="AI Evaluation & Reliability Engine")
    p.add_argument("--version", action="version", version=f"aere {__version__}")
    global_opts(p, suppress=False)
    sub = p.add_subparsers(dest="cmd", required=True)

    ds = sub.add_parser("dataset", parents=[common], help="manage datasets").add_subparsers(
        dest="dataset_cmd", required=True
    )
    x = ds.add_parser("import", parents=[common], help="import a JSON/JSONL/YAML/CSV file as a new version")
    x.add_argument("path")
    x.add_argument("--name", help="dataset name (default: from file or filename)")
    x.add_argument("--note")
    x.set_defaults(fn=cmd_dataset_import)
    x = ds.add_parser("validate", parents=[common], help="validate a file or a stored dataset")
    x.add_argument("target", help="file path or dataset name")
    x.add_argument("--name")
    x.add_argument("--version", type=int)
    x.set_defaults(fn=cmd_dataset_validate)
    ds.add_parser("list", parents=[common]).set_defaults(fn=cmd_dataset_list)
    x = ds.add_parser("versions", parents=[common])
    x.add_argument("name")
    x.set_defaults(fn=cmd_dataset_versions)
    x = ds.add_parser("export", parents=[common])
    x.add_argument("name")
    x.add_argument("--version", type=int)
    x.add_argument("--format", choices=["json", "yaml", "jsonl"], default="yaml")
    x.add_argument("-o", "--output")
    x.set_defaults(fn=cmd_dataset_export)

    r = sub.add_parser("run", parents=[common], help="execute an evaluation run")
    r.add_argument("--dataset", "--suite", dest="dataset")
    r.add_argument("--dataset-version", type=int)
    r.add_argument("--provider", default="mock", choices=["mock", "openai_compatible", "http", "gemini"])
    r.add_argument("--provider-config", help="YAML file with a ProviderConfig")
    r.add_argument("--model")
    r.add_argument("--base-url")
    r.add_argument("--api-key-env", help="name of the env var that holds the API key")
    r.add_argument("--mock-script", help="YAML file with scripted mock responses")
    r.add_argument("--evaluator", action="append", help="extra evaluator for every case (repeatable)")
    r.add_argument("--judge-config", help="YAML JudgeConfig for model-assisted evaluators (llm_rubric, faithfulness)")
    r.add_argument("--tag", action="append", help="only cases with this tag (repeatable)")
    r.add_argument("--label", action="append", help="run metadata key=value (repeatable)")
    r.add_argument("--seed", type=int, default=0)
    r.add_argument("--concurrency", type=int)
    r.add_argument("--timeout", type=float)
    r.add_argument("--max-attempts", type=int)
    r.add_argument("--rps", type=float, help="max requests per second")
    r.add_argument("--max-cost", type=float, help="refuse to start if estimated cost (USD) is higher")
    r.add_argument("--resume", metavar="RUN_ID", help="resume an interrupted or cancelled run")
    r.add_argument("--set-baseline", dest="baseline_name", help="approve the finished run as this baseline")
    r.add_argument("-q", "--quiet", action="store_true")
    r.set_defaults(fn=cmd_run)

    x = sub.add_parser("runs", parents=[common], help="list runs")
    x.add_argument("--dataset")
    x.add_argument("--limit", type=int, default=20)
    x.set_defaults(fn=cmd_runs)
    x = sub.add_parser("status", parents=[common], help="show one run")
    x.add_argument("run_id")
    x.set_defaults(fn=cmd_status)

    x = sub.add_parser("compare", parents=[common], help="compare a candidate run with a baseline")
    x.add_argument("--baseline", required=True, help="run id or baseline:<name>")
    x.add_argument("--candidate", required=True)
    x.add_argument("--allow-dataset-change", action="store_true")
    x.set_defaults(fn=cmd_compare)

    x = sub.add_parser("gate", parents=[common], help="evaluate a quality-gate policy")
    x.add_argument("--run", required=True)
    x.add_argument("--policy", required=True)
    x.add_argument("--baseline", help="run id or baseline:<name>, for regression rules")
    x.add_argument("--junit", help="also write JUnit XML here")
    x.add_argument("--json-out", help="also write the JSON report here")
    x.add_argument("--markdown", help="also write the Markdown summary here")
    x.add_argument("--github-summary", action="store_true", help="append Markdown to $GITHUB_STEP_SUMMARY")
    x.set_defaults(fn=cmd_gate)

    x = sub.add_parser("report", parents=[common], help="export a run report")
    x.add_argument("--run", required=True)
    x.add_argument("--format", choices=["json", "junit", "markdown"], default="json")
    x.add_argument("-o", "--output")
    x.set_defaults(fn=cmd_report)

    b = sub.add_parser("baseline", parents=[common], help="manage approved baselines").add_subparsers(
        dest="baseline_cmd", required=True
    )
    x = b.add_parser("approve", parents=[common])
    x.add_argument("--name", required=True)
    x.add_argument("--run", required=True)
    x.add_argument("--note")
    x = b.add_parser("show", parents=[common])
    x.add_argument("name")
    b.add_parser("list", parents=[common])
    for name in ("approve", "show", "list"):
        b.choices[name].set_defaults(fn=cmd_baseline)

    pfp = sub.add_parser("promptfoo", parents=[common], help="Promptfoo bridge (prompt comparison)")
    pfs = pfp.add_subparsers(dest="promptfoo_cmd", required=True)
    x = pfs.add_parser("export", parents=[common], help="write a Promptfoo config for a dataset")
    x.add_argument("--dataset", required=True)
    x.add_argument("--dataset-version", type=int)
    x.add_argument("--provider", default="mock", choices=["mock", "openai_compatible", "http", "gemini"])
    x.add_argument("--provider-config")
    x.add_argument("--model")
    x.add_argument("--base-url")
    x.add_argument("--api-key-env")
    x.add_argument("--mock-script")
    x.add_argument("--prompt", action="append", help="LABEL=FILE prompt template using {{input}} (repeatable)")
    x.add_argument("-o", "--output", required=True, help="output directory")
    x.set_defaults(fn=cmd_promptfoo)
    x = pfs.add_parser("import", parents=[common], help="import Promptfoo results.json as AERE runs")
    x.add_argument("results")
    x.add_argument("--dataset", help="default: from the export manifest")
    x.add_argument("--manifest", help="default: aere_export.json next to the results file")
    x.set_defaults(fn=cmd_promptfoo)

    jp = sub.add_parser("judge", parents=[common], help="judge model selection (calibration against human labels)")
    js = jp.add_subparsers(dest="judge_cmd", required=True)
    x = js.add_parser("calibrate", parents=[common], help="score candidate judges against a labelled calibration set")
    x.add_argument("--set", required=True, help="calibration set YAML")
    x.add_argument("--candidate", action="append", required=True, help="judge config YAML (repeatable)")
    x.add_argument("--policy", help="selection policy YAML (default: built-in starting values)")
    x.add_argument("--include-draft", action="store_true", help="also use unreviewed labels (dry run, never valid)")
    x.add_argument("--no-probes", action="store_true", help="skip injection/verbosity probes")
    x.add_argument("--concurrency", type=int, default=4)
    x.add_argument("--max-cost", type=float, help="spending cap in USD (required for live judges)")
    x.add_argument("-o", "--output", help="write full JSON report here")
    x.add_argument("--markdown", help="write Markdown summary here")
    x.set_defaults(fn=cmd_judge_calibrate)
    x = js.add_parser("review-labels", parents=[common], help="review draft labels interactively")
    x.add_argument("--set", required=True)
    x.add_argument("--reviewer", help="name recorded as labeler (default: --actor / user)")
    x.add_argument("--stats", action="store_true", help="only print label counts")
    x.set_defaults(fn=cmd_judge_labels)

    sub.add_parser("evaluators", parents=[common], help="list evaluators with definitions and limits").set_defaults(
        fn=cmd_evaluators
    )
    sub.add_parser("db-upgrade", parents=[common], help="apply database migrations").set_defaults(fn=cmd_db_upgrade)
    sub.add_parser(
        "api-key-hash", parents=[common], help="read an API key on stdin, print its SHA-256 for AERE_API_KEYS"
    ).set_defaults(fn=cmd_api_key_hash, no_services=True)
    x = sub.add_parser("serve", parents=[common], help="run the REST API (uvicorn)")
    x.add_argument("--host", default="127.0.0.1")
    x.add_argument("--port", type=int, default=8000)
    x.set_defaults(fn=cmd_serve, no_services=True)
    return p


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    configure_logging(args.log_level)
    try:
        if getattr(args, "no_services", False):
            return int(args.fn(args))
        svc = Services.create(database_url=args.db, pricing_file=args.pricing)
        try:
            return int(args.fn(svc, args))
        finally:
            svc.repo.engine.dispose()
    except KeyboardInterrupt:
        print("interrupted; resume with: aere run --resume <run-id>", file=sys.stderr)
        return 130
    except InvalidDatasetError as exc:
        print("error: dataset is invalid:", file=sys.stderr)
        for i in exc.report.errors:
            print(f"  {i.case_id or '-'}: {i.message}", file=sys.stderr)
        return int(ExitCode.USAGE)
    except (
        DatasetParseError,
        RunConfigError,
        UsageError,
        PromptfooError,
        CalibrationError,
        NotFoundError,
        IncompatibleRunsError,
        ConflictError,
        ValidationError,
        FileNotFoundError,
        yaml.YAMLError,
    ) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return int(ExitCode.USAGE)


if __name__ == "__main__":  # pragma: no cover
    sys.exit(main())
