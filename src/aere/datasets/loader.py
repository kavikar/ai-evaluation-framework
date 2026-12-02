"""Parse dataset files (JSON, JSONL, YAML, CSV) into a ``DatasetDocument``.

Supported layouts:

* JSON / YAML: either a full document ``{name, description, default_evaluators, cases: [...]}``
  or a bare list of cases (then ``name`` must be given by the caller).
* JSONL: one case object per line. Blank lines and lines starting with ``//`` are ignored.
* CSV: columns ``id,input`` plus optional ``expected_output, facts, forbidden, regex,
  required_tools, forbidden_tools, tags, category, severity, review_status``.
  List columns use ``|`` as the separator.
"""

from __future__ import annotations

import csv
import io
import json
from pathlib import Path
from typing import Any

import yaml
from pydantic import ValidationError

from aere.domain.models import DatasetDocument

SUPPORTED_FORMATS = ("json", "jsonl", "yaml", "csv")
MAX_DATASET_BYTES = 20 * 1024 * 1024


class DatasetParseError(ValueError):
    """Raised with a human-readable message that points at the problem."""


def detect_format(filename: str) -> str:
    suffix = Path(filename).suffix.lower().lstrip(".")
    if suffix == "yml":
        return "yaml"
    if suffix in SUPPORTED_FORMATS:
        return suffix
    raise DatasetParseError(f"cannot infer format from '{filename}'; use one of: {', '.join(SUPPORTED_FORMATS)}")


def load_file(path: str | Path, name: str | None = None) -> DatasetDocument:
    p = Path(path)
    if not p.is_file():
        raise DatasetParseError(f"file not found: {p}")
    if p.stat().st_size > MAX_DATASET_BYTES:
        raise DatasetParseError(f"file is larger than {MAX_DATASET_BYTES} bytes")
    return parse(p.read_text(encoding="utf-8"), detect_format(p.name), name=name or _name_from(p))


def _name_from(p: Path) -> str:
    return p.stem.lower().replace(" ", "-")


def parse(text: str, fmt: str, name: str | None = None) -> DatasetDocument:
    if len(text.encode()) > MAX_DATASET_BYTES:
        raise DatasetParseError(f"dataset is larger than {MAX_DATASET_BYTES} bytes")
    fmt = fmt.lower()
    if fmt == "json":
        raw: Any = _json(text)
    elif fmt == "yaml":
        try:
            raw = yaml.safe_load(text)
        except yaml.YAMLError as exc:
            raise DatasetParseError(f"invalid YAML: {exc}") from exc
    elif fmt == "jsonl":
        raw = _jsonl(text)
    elif fmt == "csv":
        raw = _csv(text)
    else:
        raise DatasetParseError(f"unsupported format '{fmt}'")
    return _to_document(raw, name)


def _json(text: str) -> Any:
    try:
        return json.loads(text)
    except json.JSONDecodeError as exc:
        raise DatasetParseError(f"invalid JSON at line {exc.lineno}: {exc.msg}") from exc


def _jsonl(text: str) -> list[Any]:
    cases = []
    for lineno, line in enumerate(text.splitlines(), start=1):
        stripped = line.strip()
        if not stripped or stripped.startswith("//"):
            continue
        try:
            cases.append(json.loads(stripped))
        except json.JSONDecodeError as exc:
            raise DatasetParseError(f"invalid JSON on line {lineno}: {exc.msg}") from exc
    return cases


def _split(value: str | None) -> list[str]:
    if not value:
        return []
    return [v.strip() for v in value.split("|") if v.strip()]


def _csv(text: str) -> list[dict[str, Any]]:
    reader = csv.DictReader(io.StringIO(text))
    if not reader.fieldnames or "id" not in reader.fieldnames or "input" not in reader.fieldnames:
        raise DatasetParseError("CSV needs at least the columns 'id' and 'input'")
    cases: list[dict[str, Any]] = []
    for row in reader:
        expected: dict[str, Any] = {}
        if row.get("expected_output"):
            expected["output"] = row["expected_output"]
        for col in ("facts", "forbidden", "required_tools", "forbidden_tools"):
            if row.get(col):
                expected[col] = _split(row[col])
        if row.get("regex"):
            expected["regex"] = row["regex"]
        case: dict[str, Any] = {"id": row["id"], "input": row["input"], "expected": expected}
        if row.get("tags"):
            case["tags"] = _split(row["tags"])
        for col in ("category", "severity", "review_status"):
            if row.get(col):
                case[col] = row[col]
        cases.append(case)
    return cases


def _to_document(raw: Any, name: str | None) -> DatasetDocument:
    if isinstance(raw, list):
        if not name:
            raise DatasetParseError("a bare list of cases needs a dataset name")
        raw = {"name": name, "cases": raw}
    elif isinstance(raw, dict):
        raw = dict(raw)
        if name and not raw.get("name"):
            raw["name"] = name
    else:
        raise DatasetParseError("dataset must be a list of cases or an object with 'cases'")
    try:
        return DatasetDocument.model_validate(raw)
    except ValidationError as exc:
        raise DatasetParseError(format_validation_error(exc, raw)) from exc


def format_validation_error(exc: ValidationError, raw: Any) -> str:
    lines = [f"{exc.error_count()} validation error(s):"]
    for err in exc.errors()[:20]:
        loc = list(err["loc"])
        where = ".".join(str(x) for x in loc)
        # Show the case id instead of only the index when possible.
        if len(loc) >= 2 and loc[0] == "cases" and isinstance(loc[1], int):
            try:
                cid = raw["cases"][loc[1]].get("id")
                where = f"case[{loc[1]}] (id={cid!r}) " + ".".join(str(x) for x in loc[2:])
            except (KeyError, IndexError, AttributeError, TypeError):
                pass
        lines.append(f"  - {where}: {err['msg']}")
    if exc.error_count() > 20:
        lines.append(f"  ... and {exc.error_count() - 20} more")
    return "\n".join(lines)


def dump(doc: DatasetDocument, fmt: str) -> str:
    """Export a dataset. CSV is not supported for export because it is lossy."""
    data = doc.model_dump(mode="json", exclude_defaults=True)
    data["name"] = doc.name
    data["cases"] = [c.model_dump(mode="json", exclude_defaults=True) for c in doc.cases]
    if fmt == "json":
        return json.dumps(data, indent=2, ensure_ascii=False) + "\n"
    if fmt == "yaml":
        return yaml.safe_dump(data, sort_keys=False, allow_unicode=True)
    if fmt == "jsonl":
        return "".join(json.dumps(c, ensure_ascii=False) + "\n" for c in data["cases"])
    raise DatasetParseError(f"export format must be json, yaml or jsonl, not '{fmt}'")
