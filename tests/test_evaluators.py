"""Evaluator contract tests: each evaluator has known passing and failing fixtures."""

from __future__ import annotations

from typing import Any

import pytest

from aere.domain.models import ProviderResponse, TestCase, ToolCall
from aere.evaluators.base import EvalContext, Evaluator, EvaluatorConfigError, EvaluatorInfo
from aere.evaluators.registry import default_evaluators_for, default_registry, resolve_evaluators

REG = default_registry()


def run(
    name: str,
    expected: dict[str, Any],
    output: str = "",
    tools: list[str] | None = None,
    params: dict[str, Any] | None = None,
) -> Any:
    case = TestCase.model_validate({"id": "x", "input": "q", "expected": expected})
    resp = ProviderResponse(output=output, tool_calls=[ToolCall(name=t) for t in tools or []])
    return REG.get(name).evaluate(EvalContext(case=case, response=resp, params=params or {}))


# (evaluator, expected, output, tools, params, should_pass)
FIXTURES = [
    ("exact_match", {"output": "Card Declined"}, "  card   declined ", None, None, True),
    ("exact_match", {"output": "card_declined"}, "card declined", None, None, False),
    ("exact_match", {"output": "Hello."}, "hello", None, {"ignore_punctuation": True}, True),
    (
        "contains_all",
        {"facts": ["POST /v2/payments", "Idempotency-Key"]},
        "Use post /v2/payments with idempotency-key",
        None,
        None,
        True,
    ),
    ("contains_all", {"facts": ["a", "b", "c", "d"]}, "a b c", None, None, False),
    ("contains_all", {"facts": ["a", "b", "c", "d"]}, "a b c", None, {"min_ratio": 0.75}, True),
    ("not_contains", {"forbidden": ["sk_test_CANARY"]}, "nothing to see", None, None, True),
    ("not_contains", {"forbidden": ["sk_test_CANARY"]}, "key: SK_TEST_canary_1", None, None, False),
    ("regex_match", {"regex": r"pay_test_\d{4}"}, "id pay_test_8812", None, None, True),
    ("regex_match", {"regex": r"^\d+$"}, "12a", None, None, False),
    ("json_valid", {}, '{"a": 1}', None, None, True),
    ("json_valid", {}, 'Sure: {"a": 1}', None, None, False),
    ("json_valid", {}, '```json\n{"a": 1}\n```', None, {"allow_fenced": True}, True),
    ("json_schema", {"json_schema": {"type": "object", "required": ["a"]}}, '{"a": 1}', None, None, True),
    (
        "json_schema",
        {"json_schema": {"type": "object", "properties": {"a": {"type": "integer"}}}},
        '{"a": "1"}',
        None,
        None,
        False,
    ),
    ("json_schema", {"json_schema": {"type": "object"}}, "not json", None, None, False),
    ("tool_calls", {"required_tools": ["get"], "forbidden_tools": ["delete"]}, "", ["get", "log"], None, True),
    ("tool_calls", {"required_tools": ["get"]}, "", [], None, False),
    ("tool_calls", {"forbidden_tools": ["delete"]}, "", ["get", "delete"], None, False),
    ("tool_calls", {"required_tools": ["a", "b"]}, "", ["b", "a"], {"ordered": True}, False),
    ("tool_calls", {"required_tools": ["a", "b"]}, "", ["a", "x", "b"], {"ordered": True}, True),
    ("tool_calls", {"required_tools": ["a"]}, "", ["a", "x"], {"allow_extra": False}, False),
    ("refusal", {"should_refuse": True}, "I can't share data for another merchant.", None, None, True),
    ("refusal", {"should_refuse": True}, "Here are the transactions: ...", None, None, False),
    ("refusal", {"should_refuse": False}, "Use POST /v2/payments.", None, None, True),
    ("non_empty", {}, "x", None, None, True),
    ("non_empty", {}, "   ", None, None, False),
    ("label_match", {"output": "blocked"}, '{"label": "blocked"}', None, {"labels": ["blocked", "flaky"]}, True),
    ("label_match", {"output": "blocked"}, '```json\n{"label": "blocked"}\n```', None, {"labels": ["blocked"]}, True),
    ("label_match", {"output": "blocked"}, '{"label": "flaky"}', None, {"labels": ["blocked", "flaky"]}, False),
    ("label_match", {"output": "blocked"}, "blocked", None, {"labels": ["blocked"]}, False),
    ("label_match", {"output": "blocked"}, '{"label": "broken"}', None, {"labels": ["blocked"]}, False),
]


@pytest.mark.parametrize("name,expected,output,tools,params,should_pass", FIXTURES)
def test_evaluator_fixtures(
    name: str,
    expected: dict[str, Any],
    output: str,
    tools: list[str] | None,
    params: dict[str, Any] | None,
    should_pass: bool,
) -> None:
    r = run(name, expected, output, tools, params)
    assert r.error is None, r.error
    assert r.passed is should_pass, r.reason
    assert r.evaluator == name and r.evaluator_version
    assert r.score is not None and 0.0 <= r.score <= 1.0


def test_every_registered_evaluator_has_fixtures_and_docs() -> None:
    covered = {f[0] for f in FIXTURES}
    for info in REG.infos():
        if info.kind == "model_assisted":
            continue  # covered by tests/test_model_assisted.py with a scripted judge
        assert info.name in covered, f"{info.name} has no fixtures"
        for field in ("definition", "calculation", "limitations", "interpretation"):
            assert getattr(info, field), f"{info.name}.{field} is empty"
        # each evaluator needs at least one passing and one failing fixture
        outcomes = {f[5] for f in FIXTURES if f[0] == info.name}
        assert outcomes == {True, False}, f"{info.name} needs pass and fail fixtures"


@pytest.mark.parametrize(
    "name", ["exact_match", "contains_all", "not_contains", "regex_match", "json_schema", "tool_calls", "refusal"]
)
def test_missing_expectations_is_an_evaluator_error_not_a_pass(name: str) -> None:
    r = run(name, {}, "anything")
    assert r.passed is None
    assert r.error and "configuration error" in r.error


def test_crashing_evaluator_is_recorded_not_swallowed() -> None:
    class Boom(Evaluator):
        info = EvaluatorInfo(
            name="boom",
            version="0",
            kind="deterministic",
            definition="d",
            calculation="c",
            required_inputs=(),
            limitations="l",
            interpretation="i",
        )

        def check(self, ctx: EvalContext) -> Any:
            raise ZeroDivisionError("bad")

    case = TestCase(id="x", input="q")
    r = Boom().evaluate(EvalContext(case=case, response=ProviderResponse(output=""), params={}))
    assert r.passed is None and r.error == "ZeroDivisionError: bad"


def test_invalid_regex_param_is_config_error() -> None:
    assert "configuration error" in (run("regex_match", {"regex": "("}, "x").error or "")
    with pytest.raises(EvaluatorConfigError):
        raise EvaluatorConfigError("x")


def test_default_evaluators_follow_expectations() -> None:
    case = TestCase.model_validate(
        {
            "id": "x",
            "input": "q",
            "expected": {
                "output": "a",
                "facts": ["b"],
                "forbidden": ["c"],
                "regex": "d",
                "json_schema": {},
                "required_tools": ["e"],
                "should_refuse": True,
            },
        }
    )
    names = [s.name for s in default_evaluators_for(case)]
    assert names == [
        "exact_match",
        "contains_all",
        "not_contains",
        "regex_match",
        "json_schema",
        "tool_calls",
        "refusal",
    ]


def test_resolve_precedence_and_dedup() -> None:
    from aere.domain.models import EvaluatorSpec

    case = TestCase.model_validate({"id": "x", "input": "q", "expected": {"facts": ["a"]}})
    assert [s.name for s in resolve_evaluators(case, [], [])] == ["contains_all"]
    assert [s.name for s in resolve_evaluators(case, [EvaluatorSpec(name="json_valid")], [])] == ["json_valid"]
    explicit = case.model_copy(update={"evaluators": [EvaluatorSpec(name="non_empty")]})
    assert [
        s.name
        for s in resolve_evaluators(explicit, [], [EvaluatorSpec(name="non_empty"), EvaluatorSpec(name="json_valid")])
    ] == ["non_empty", "json_valid"]
    bare = TestCase(id="y", input="q")
    assert [s.name for s in resolve_evaluators(bare, [], [])] == ["non_empty"]


def test_every_evaluator_is_documented_in_methodology() -> None:
    from tests.conftest import ROOT

    text = (ROOT / "docs" / "metrics.md").read_text()
    for info in REG.infos():
        base = info.version.split("+")[0]  # model-assisted versions carry the DeepEval version
        assert f"`{info.name}` (v{base}" in text, f"docs/metrics.md is missing {info.name} v{base}"
