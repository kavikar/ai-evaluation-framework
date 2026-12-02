"""Canonical hashing for cases and dataset versions (ADR-0005)."""

from __future__ import annotations

import hashlib
import json
from collections.abc import Iterable
from typing import Any

from aere.domain.models import DatasetDocument, TestCase


def canonical_json(value: Any) -> str:
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False, default=str)


def case_hash(case: TestCase) -> str:
    """Hash of everything that affects how a case is executed and judged.

    Review status and provenance are excluded: approving a case must not make it
    look like a different test in comparisons.
    """
    payload = case.model_dump(mode="json", exclude={"review_status", "provenance"})
    return hashlib.sha256(canonical_json(payload).encode()).hexdigest()


def content_hash(doc: DatasetDocument) -> str:
    payload = {
        "name": doc.name,
        "default_evaluators": [e.model_dump(mode="json") for e in doc.default_evaluators],
        "cases": [c.model_dump(mode="json") for c in doc.cases],
    }
    return hashlib.sha256(canonical_json(payload).encode()).hexdigest()


def input_fingerprint(case: TestCase) -> str:
    """Normalized input text used for duplicate detection."""
    text = " ".join(m.content for m in case.as_messages())
    return " ".join(text.lower().split())


def short(h: str, n: int = 12) -> str:
    return h[:n]


def all_ids(cases: Iterable[TestCase]) -> list[str]:
    return [c.id for c in cases]
