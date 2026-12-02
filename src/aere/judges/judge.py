"""A judge is a model called through AERE's own provider adapters (allowlist, timeouts, redaction apply)."""

from __future__ import annotations

import asyncio
from dataclasses import dataclass, field
from typing import Any

from aere.domain.models import JudgeConfig, Message, ProviderErrorKind
from aere.metrics.pricing import PricingTable
from aere.providers.base import Provider, ProviderError, ProviderRequest


@dataclass
class JudgeUsage:
    calls: int = 0
    input_tokens: int = 0
    output_tokens: int = 0
    estimated_cost_usd: float | None = 0.0

    def as_dict(self) -> dict[str, Any]:
        return {
            "judge_calls": self.calls,
            "judge_input_tokens": self.input_tokens,
            "judge_output_tokens": self.output_tokens,
            "judge_estimated_cost_usd": self.estimated_cost_usd,
        }


@dataclass
class Judge:
    provider: Provider
    config: JudgeConfig
    case_id: str
    seed: int = 0
    pricing: PricingTable | None = None
    usage: JudgeUsage = field(default_factory=JudgeUsage)

    @property
    def fingerprint(self) -> str:
        return self.config.fingerprint()

    async def complete(self, prompt: str, schema_name: str | None = None, schema: dict[str, Any] | None = None) -> str:
        """One judge call. Raises ``ProviderError`` (timeouts are normalised)."""
        req = ProviderRequest(
            case_id=f"judge:{self.case_id}",
            messages=[Message(role="user", content=prompt)],
            seed=self.seed,
            response_schema=schema,
            schema_name=schema_name,
        )
        try:
            async with asyncio.timeout(self.config.timeout_seconds):
                resp = await self.provider.generate(req)
        except TimeoutError as exc:
            raise ProviderError(
                ProviderErrorKind.TIMEOUT, f"judge did not answer in {self.config.timeout_seconds}s"
            ) from exc
        u = self.usage
        u.calls += 1
        u.input_tokens += resp.usage.input_tokens or 0
        u.output_tokens += resp.usage.output_tokens or 0
        if self.config.provider.type != "mock":
            cost = (self.pricing or PricingTable()).estimate(
                self.config.provider.model, resp.usage.input_tokens, resp.usage.output_tokens
            )
            u.estimated_cost_usd = None if cost is None or u.estimated_cost_usd is None else u.estimated_cost_usd + cost
        return resp.output
