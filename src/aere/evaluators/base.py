"""Evaluator interface.

An evaluator inspects one case and one response and returns a verdict. It must be
deterministic for a given input unless its metadata says otherwise.
"""

from __future__ import annotations

import abc
from dataclasses import dataclass, field
from typing import Any, ClassVar

from aere.domain.models import EvaluatorResult, ProviderResponse, TestCase


class EvaluatorConfigError(ValueError):
    """The evaluator cannot run with the given parameters or case data."""


@dataclass(frozen=True)
class EvaluatorInfo:
    """Documentation every evaluator must provide (spec section 7)."""

    name: str
    version: str
    kind: str  # deterministic | semantic | model_assisted | human
    definition: str
    calculation: str
    required_inputs: tuple[str, ...]
    limitations: str
    interpretation: str
    params: dict[str, str] = field(default_factory=dict)


@dataclass
class EvalContext:
    case: TestCase
    response: ProviderResponse
    params: dict[str, Any]


class Evaluator(abc.ABC):
    info: ClassVar[EvaluatorInfo]

    def evaluate(self, ctx: EvalContext) -> EvaluatorResult:
        """Run ``check`` and wrap the outcome. Exceptions become evaluator errors, never passes."""
        try:
            passed, score, reason, evidence = self.check(ctx)
        except EvaluatorConfigError as exc:
            return self._error(f"configuration error: {exc}")
        except Exception as exc:  # noqa: BLE001 - recorded as an evaluator failure, not swallowed
            return self._error(f"{type(exc).__name__}: {exc}")
        return EvaluatorResult(
            evaluator=self.info.name,
            evaluator_version=self.info.version,
            passed=passed,
            score=score,
            reason=reason,
            evidence=evidence,
        )

    def _error(self, message: str) -> EvaluatorResult:
        return EvaluatorResult(
            evaluator=self.info.name, evaluator_version=self.info.version, passed=None, error=message
        )

    @abc.abstractmethod
    def check(self, ctx: EvalContext) -> tuple[bool, float, str, dict[str, Any]]:
        """Return (passed, score in [0,1], short reason, evidence)."""
