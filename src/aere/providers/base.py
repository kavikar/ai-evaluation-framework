"""Provider interface. A provider turns a test case into a response from the system under test."""

from __future__ import annotations

import abc
from dataclasses import dataclass, field
from typing import Any

from aere.domain.models import (
    ErrorInfo,
    Message,
    ProviderConfig,
    ProviderErrorKind,
    ProviderResponse,
)

RETRYABLE_KINDS = frozenset(
    {ProviderErrorKind.TIMEOUT, ProviderErrorKind.RATE_LIMIT, ProviderErrorKind.NETWORK, ProviderErrorKind.SERVER}
)


class ProviderError(Exception):
    """Normalized provider failure. Adapters must raise only this (or let the runner time out)."""

    def __init__(
        self,
        kind: ProviderErrorKind,
        message: str,
        *,
        status_code: int | None = None,
        retry_after: float | None = None,
    ) -> None:
        super().__init__(message)
        self.kind = kind
        self.message = message
        self.status_code = status_code
        self.retry_after = retry_after

    @property
    def retryable(self) -> bool:
        return self.kind in RETRYABLE_KINDS

    def to_info(self) -> ErrorInfo:
        return ErrorInfo(
            kind=self.kind.value, message=self.message, status_code=self.status_code, retryable=self.retryable
        )


@dataclass(frozen=True)
class ProviderRequest:
    case_id: str
    messages: list[Message]
    context: list[str] = field(default_factory=list)
    attempt: int = 1
    seed: int = 0
    # Structured output: a JSON schema the response must follow, and its name (e.g. a judge's "ReasonScore").
    response_schema: dict[str, Any] | None = None
    schema_name: str | None = None


@dataclass(frozen=True)
class Capabilities:
    tool_calls: bool = False
    token_usage: bool = False
    seed: bool = False
    streaming: bool = False


class Provider(abc.ABC):
    name: str = "provider"

    def __init__(self, config: ProviderConfig) -> None:
        self.config = config

    @property
    def capabilities(self) -> Capabilities:
        return Capabilities()

    @abc.abstractmethod
    async def generate(self, request: ProviderRequest) -> ProviderResponse:
        """Return a response or raise ``ProviderError``."""

    def describe(self) -> str:
        return f"{self.name}:{self.config.model or '-'}"

    async def aclose(self) -> None:  # noqa: B027 - optional hook
        """Release network resources."""


def classify_http_status(status: int) -> ProviderErrorKind:
    if status in (401, 403):
        return ProviderErrorKind.AUTH
    if status == 429:
        return ProviderErrorKind.RATE_LIMIT
    if status == 408:
        return ProviderErrorKind.TIMEOUT
    if status >= 500:
        return ProviderErrorKind.SERVER
    return ProviderErrorKind.BAD_REQUEST


def parse_retry_after(value: str | None) -> float | None:
    if not value:
        return None
    try:
        return max(0.0, float(value))
    except ValueError:
        return None  # HTTP-date form is not supported; fall back to backoff
