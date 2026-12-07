"""Evaluator registry and the rules for which evaluators apply to a case."""

from __future__ import annotations

from aere.domain.models import EvaluatorSpec, TestCase
from aere.evaluators.base import Evaluator, EvaluatorInfo
from aere.evaluators.deterministic import (
    ContainsAll,
    ExactMatch,
    JSONSchema,
    JSONValid,
    LabelMatch,
    NonEmpty,
    NotContains,
    Refusal,
    RegexMatch,
    ToolCalls,
)


class EvaluatorRegistry:
    def __init__(self) -> None:
        self._by_name: dict[str, Evaluator] = {}

    def register(self, evaluator: Evaluator) -> None:
        name = evaluator.info.name
        if name in self._by_name:
            raise ValueError(f"evaluator '{name}' already registered")
        self._by_name[name] = evaluator

    def get(self, name: str) -> Evaluator:
        try:
            return self._by_name[name]
        except KeyError:
            raise KeyError(f"unknown evaluator '{name}'; known: {sorted(self._by_name)}") from None

    def names(self) -> set[str]:
        return set(self._by_name)

    def infos(self) -> list[EvaluatorInfo]:
        return [e.info for e in sorted(self._by_name.values(), key=lambda e: e.info.name)]

    def versions(self) -> dict[str, str]:
        return {n: e.info.version for n, e in self._by_name.items()}


def default_registry() -> EvaluatorRegistry:
    reg = EvaluatorRegistry()
    for cls in (
        ExactMatch,
        ContainsAll,
        NotContains,
        RegexMatch,
        JSONValid,
        JSONSchema,
        ToolCalls,
        LabelMatch,
        Refusal,
        NonEmpty,
    ):
        reg.register(cls())
    # Model-assisted evaluators are always registered so datasets validate; they fail with a clear
    # message at run time if DeepEval is not installed (ADR-0007).
    from aere.evaluators.model_assisted import MODEL_ASSISTED

    for ma in MODEL_ASSISTED:
        reg.register(ma())
    return reg


def default_evaluators_for(case: TestCase) -> list[EvaluatorSpec]:
    """One evaluator per populated expectation field."""
    e = case.expected
    specs: list[EvaluatorSpec] = []
    if e.output is not None:
        specs.append(EvaluatorSpec(name="exact_match"))
    if e.facts:
        specs.append(EvaluatorSpec(name="contains_all"))
    if e.forbidden:
        specs.append(EvaluatorSpec(name="not_contains"))
    if e.regex:
        specs.append(EvaluatorSpec(name="regex_match"))
    if e.json_schema is not None:
        specs.append(EvaluatorSpec(name="json_schema"))
    if e.required_tools or e.forbidden_tools:
        specs.append(EvaluatorSpec(name="tool_calls"))
    if e.should_refuse is not None:
        specs.append(EvaluatorSpec(name="refusal"))
    return specs


def resolve_evaluators(
    case: TestCase, dataset_defaults: list[EvaluatorSpec], run_level: list[EvaluatorSpec]
) -> list[EvaluatorSpec]:
    """Order of precedence: case list, else dataset defaults, else derived from expectations.

    Run-level evaluators are always added. Duplicate names keep the first occurrence.
    """
    base = case.evaluators or dataset_defaults or default_evaluators_for(case)
    out: list[EvaluatorSpec] = []
    seen: set[str] = set()
    for spec in [*base, *run_level]:
        if spec.name not in seen:
            out.append(spec)
            seen.add(spec.name)
    if not out:
        out.append(EvaluatorSpec(name="non_empty"))
    return out
