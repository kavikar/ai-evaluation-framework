"""Structured JSON logging. Field names match future OpenTelemetry attributes (Phase 5)."""

from __future__ import annotations

import json
import logging
import os
import sys
from typing import Any

from aere.security.redaction import redact

_FIELDS = (
    "run_id",
    "case_id",
    "dataset",
    "provider",
    "status",
    "failure_category",
    "attempt",
    "latency_ms",
    "error_kind",
)


class JSONFormatter(logging.Formatter):
    def format(self, record: logging.LogRecord) -> str:
        data: dict[str, Any] = {
            "ts": self.formatTime(record, "%Y-%m-%dT%H:%M:%S%z"),
            "level": record.levelname.lower(),
            "logger": record.name,
            "msg": record.getMessage(),
        }
        for f in _FIELDS:
            if hasattr(record, f):
                data[f] = getattr(record, f)
        if record.exc_info:
            data["exc"] = self.formatException(record.exc_info)
        return json.dumps(redact(data), default=str)


def configure(level: str | None = None, json_output: bool | None = None) -> None:
    level = level or os.environ.get("AERE_LOG_LEVEL", "WARNING")
    use_json = json_output if json_output is not None else os.environ.get("AERE_LOG_FORMAT", "json") == "json"
    handler = logging.StreamHandler(sys.stderr)
    handler.setFormatter(JSONFormatter() if use_json else logging.Formatter("%(levelname)s %(name)s: %(message)s"))
    root = logging.getLogger("aere")
    root.handlers[:] = [handler]
    root.setLevel(level.upper())
    root.propagate = False
