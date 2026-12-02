"""Cost estimation from token counts.

Prices change. AERE ships **no** built-in prices for paid models, so it cannot silently use
stale numbers. Supply a pricing file (``AERE_PRICING_FILE`` or ``--pricing``)::

    models:
      gpt-4o-mini: {input_per_million_usd: 0.15, output_per_million_usd: 0.60}

Every cost AERE reports is an *estimate*: tokens x configured price.
"""

from __future__ import annotations

import os
from pathlib import Path

import yaml
from pydantic import BaseModel, Field


class ModelPrice(BaseModel):
    input_per_million_usd: float = Field(ge=0)
    output_per_million_usd: float = Field(ge=0)


class PricingTable(BaseModel):
    models: dict[str, ModelPrice] = Field(default_factory=dict)

    def estimate(self, model: str | None, input_tokens: int | None, output_tokens: int | None) -> float | None:
        """Return the estimated USD cost, or None when the model has no configured price."""
        price = self.models.get(model) if model else None
        if price is None or (input_tokens is None and output_tokens is None):
            return None
        return (
            (input_tokens or 0) * price.input_per_million_usd + (output_tokens or 0) * price.output_per_million_usd
        ) / 1e6

    @classmethod
    def load(cls, path: str | Path | None = None) -> PricingTable:
        path = path or os.environ.get("AERE_PRICING_FILE")
        if not path:
            return cls()
        data = yaml.safe_load(Path(path).read_text(encoding="utf-8")) or {}
        return cls.model_validate(data)
