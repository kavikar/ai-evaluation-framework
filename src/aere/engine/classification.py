"""Map outcomes to status + failure category (ADR-0004)."""

from __future__ import annotations

from aere.domain.models import CaseStatus, EvaluatorResult, FailureCategory, ProviderErrorKind

_INFRA = {ProviderErrorKind.NETWORK, ProviderErrorKind.AUTH, ProviderErrorKind.RATE_LIMIT, ProviderErrorKind.CONFIG}
_APP = {
    ProviderErrorKind.CONTENT_FILTERED,
    ProviderErrorKind.TIMEOUT,
    ProviderErrorKind.SERVER,
    ProviderErrorKind.BAD_RESPONSE,
    ProviderErrorKind.BAD_REQUEST,
}


def classify_provider_error(kind: ProviderErrorKind) -> FailureCategory:
    if kind in _INFRA:
        return FailureCategory.INFRASTRUCTURE
    if kind in _APP:
        return FailureCategory.APPLICATION
    raise ValueError(f"unclassified provider error kind {kind}")  # pragma: no cover


def classify_evaluation(results: list[EvaluatorResult]) -> tuple[CaseStatus, FailureCategory | None]:
    errors = [r for r in results if r.passed is None]
    if errors:
        if all(r.error_category == "infrastructure" for r in errors):
            return CaseStatus.ERROR, FailureCategory.INFRASTRUCTURE  # e.g. judge unavailable
        return CaseStatus.ERROR, FailureCategory.EVALUATOR
    if all(r.passed for r in results):
        return CaseStatus.PASSED, None
    return CaseStatus.FAILED, FailureCategory.QUALITY
