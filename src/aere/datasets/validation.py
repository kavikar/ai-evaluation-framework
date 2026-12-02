"""Semantic checks that go beyond schema validation."""

from __future__ import annotations

import re
from collections import defaultdict

import jsonschema
from pydantic import BaseModel

from aere.datasets.hashing import input_fingerprint
from aere.domain.models import DatasetDocument, ProvenanceSource, ReviewStatus


class Issue(BaseModel):
    level: str  # "error" | "warning"
    case_id: str | None
    message: str


class ValidationReport(BaseModel):
    dataset: str
    case_count: int
    issues: list[Issue]

    @property
    def errors(self) -> list[Issue]:
        return [i for i in self.issues if i.level == "error"]

    @property
    def warnings(self) -> list[Issue]:
        return [i for i in self.issues if i.level == "warning"]

    @property
    def ok(self) -> bool:
        return not self.errors


def validate_document(doc: DatasetDocument, known_evaluators: set[str]) -> ValidationReport:
    issues: list[Issue] = []

    if not doc.cases:
        issues.append(Issue(level="error", case_id=None, message="dataset has no cases"))

    seen_ids: dict[str, int] = defaultdict(int)
    for c in doc.cases:
        seen_ids[c.id] += 1
    for cid, n in seen_ids.items():
        if n > 1:
            issues.append(Issue(level="error", case_id=cid, message=f"duplicate case id ({n} times)"))

    by_input: dict[str, list[str]] = defaultdict(list)
    for c in doc.cases:
        by_input[input_fingerprint(c)].append(c.id)
    for ids in by_input.values():
        if len(ids) > 1:
            issues.append(
                Issue(
                    level="warning",
                    case_id=ids[0],
                    message=f"cases have identical normalized input: {', '.join(ids)}",
                )
            )

    for spec in doc.default_evaluators:
        if spec.name not in known_evaluators:
            issues.append(Issue(level="error", case_id=None, message=f"unknown evaluator '{spec.name}'"))

    for c in doc.cases:
        for spec in c.evaluators:
            if spec.name not in known_evaluators:
                issues.append(Issue(level="error", case_id=c.id, message=f"unknown evaluator '{spec.name}'"))
        if c.expected.regex is not None:
            try:
                re.compile(c.expected.regex)
            except re.error as exc:
                issues.append(Issue(level="error", case_id=c.id, message=f"invalid regex: {exc}"))
        if c.expected.json_schema is not None:
            try:
                jsonschema.Draft202012Validator.check_schema(c.expected.json_schema)
            except jsonschema.SchemaError as exc:
                issues.append(Issue(level="error", case_id=c.id, message=f"invalid JSON schema: {exc.message}"))
        overlap = set(c.expected.required_tools) & set(c.expected.forbidden_tools)
        if overlap:
            issues.append(
                Issue(level="error", case_id=c.id, message=f"tools both required and forbidden: {sorted(overlap)}")
            )
        if c.expected.is_empty() and not c.evaluators and not doc.default_evaluators:
            issues.append(
                Issue(
                    level="warning", case_id=c.id, message="case has no expectations and no evaluators; it cannot fail"
                )
            )
        if c.provenance.source == ProvenanceSource.SYNTHETIC and c.review_status != ReviewStatus.APPROVED:
            issues.append(
                Issue(
                    level="warning",
                    case_id=c.id,
                    message="synthetic case is not approved; its expectations are not verified ground truth",
                )
            )
        if c.review_status == ReviewStatus.REJECTED:
            issues.append(Issue(level="warning", case_id=c.id, message="case is rejected and will be skipped by runs"))

    return ValidationReport(dataset=doc.name, case_count=len(doc.cases), issues=issues)
