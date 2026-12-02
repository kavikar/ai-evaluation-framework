from __future__ import annotations

import pytest

from aere.datasets.hashing import case_hash, content_hash
from aere.datasets.loader import DatasetParseError, dump, load_file, parse
from aere.datasets.validation import validate_document
from aere.domain.models import DatasetDocument, ReviewStatus, TestCase
from aere.evaluators.registry import default_registry
from tests.conftest import EXAMPLES, small_doc

KNOWN = default_registry().names()


def test_example_dataset_loads_and_is_valid() -> None:
    doc = load_file(EXAMPLES / "dataset.yaml")
    report = validate_document(doc, KNOWN)
    assert report.ok, report.errors
    assert len(doc.cases) == 16


@pytest.mark.parametrize(
    "fmt,text",
    [
        ("json", '{"name": "d", "cases": [{"id": "x", "input": "hi", "expected": {"facts": ["hi"]}}]}'),
        ("jsonl", '{"id": "x", "input": "hi", "expected": {"facts": ["hi"]}}\n\n// comment\n'),
        ("yaml", "name: d\ncases:\n  - id: x\n    input: hi\n    expected: {facts: [hi]}\n"),
        ("csv", "id,input,facts,tags,severity\nx,hi,hi|hello,smoke|a,high\n"),
    ],
)
def test_all_formats_parse(fmt: str, text: str) -> None:
    doc = parse(text, fmt, name="d")
    assert doc.name == "d"
    assert doc.cases[0].id == "x"
    assert "hi" in doc.cases[0].expected.facts


def test_csv_list_columns_and_severity() -> None:
    doc = parse("id,input,facts,tags,severity\nx,hi,a|b,t1|t2,critical\n", "csv", name="d")
    c = doc.cases[0]
    assert c.expected.facts == ["a", "b"] and c.tags == ["t1", "t2"] and c.severity.value == "critical"


def test_parse_errors_point_at_case() -> None:
    with pytest.raises(DatasetParseError, match=r"id='bad'"):
        parse('{"name": "d", "cases": [{"id": "bad"}]}', "json")
    with pytest.raises(DatasetParseError, match="line 2"):
        parse('{"id": "a", "input": "x"}\n{broken\n', "jsonl", name="d")
    with pytest.raises(DatasetParseError, match="'id' and 'input'"):
        parse("foo,bar\n1,2\n", "csv", name="d")


def test_yaml_is_safe_loaded() -> None:
    with pytest.raises(DatasetParseError):
        parse("!!python/object/apply:os.system ['echo hi']\n", "yaml", name="d")


def test_validation_catches_semantic_problems() -> None:
    doc = DatasetDocument.model_validate(
        {
            "name": "d",
            "cases": [
                {"id": "a", "input": "Hello  World", "expected": {"regex": "("}},
                {"id": "a", "input": "hello world", "expected": {"required_tools": ["t"], "forbidden_tools": ["t"]}},
                {"id": "b", "input": "x", "evaluators": ["nope"]},
                {"id": "c", "input": "y", "expected": {"json_schema": {"type": "not-a-type"}}},
                {"id": "d", "input": "z"},
            ],
        }
    )
    report = validate_document(doc, KNOWN)
    msgs = " | ".join(i.message for i in report.issues)
    assert "duplicate case id" in msgs
    assert "invalid regex" in msgs
    assert "both required and forbidden" in msgs
    assert "unknown evaluator 'nope'" in msgs
    assert "invalid JSON schema" in msgs
    assert "identical normalized input" in msgs  # warning
    assert "cannot fail" in msgs  # warning for case d
    assert not report.ok


def test_synthetic_cases_default_to_draft_and_warn() -> None:
    c = TestCase.model_validate(
        {"id": "s", "input": "q", "expected": {"facts": ["x"]}, "provenance": {"source": "synthetic"}}
    )
    assert c.review_status == ReviewStatus.DRAFT
    approved = TestCase.model_validate({**c.model_dump(), "review_status": "approved"})
    assert approved.review_status == ReviewStatus.APPROVED
    report = validate_document(DatasetDocument(name="d", cases=[c]), KNOWN)
    assert any("not verified ground truth" in i.message for i in report.warnings)


def test_case_needs_exactly_one_input_form() -> None:
    with pytest.raises(ValueError, match="needs 'input' or 'messages'"):
        TestCase.model_validate({"id": "x"})
    with pytest.raises(ValueError, match="not both"):
        TestCase.model_validate({"id": "x", "input": "a", "messages": [{"role": "user", "content": "b"}]})


def test_hashes_are_stable_and_ignore_review_status() -> None:
    doc = small_doc()
    assert content_hash(doc) == content_hash(small_doc())
    c = doc.cases[0]
    assert case_hash(c) == case_hash(c.model_copy(update={"review_status": ReviewStatus.DRAFT}))
    assert case_hash(c) != case_hash(c.model_copy(update={"input": "different"}))


@pytest.mark.parametrize("fmt", ["json", "yaml", "jsonl"])
def test_export_round_trip(fmt: str) -> None:
    doc = load_file(EXAMPLES / "dataset.yaml")
    again = parse(dump(doc, fmt), fmt, name=doc.name)
    assert [c.model_dump() for c in again.cases] == [c.model_dump() for c in doc.cases]
