"""Create providers from configuration."""

from __future__ import annotations

import httpx

from aere.domain.models import ProviderConfig
from aere.providers.base import Provider
from aere.providers.gemini import GeminiProvider
from aere.providers.http import HTTPProvider
from aere.providers.mock import MockProvider
from aere.providers.openai_compat import OpenAICompatibleProvider

PROVIDER_TYPES = ("mock", "openai_compatible", "http", "gemini")


def create_provider(config: ProviderConfig, transport: httpx.AsyncBaseTransport | None = None) -> Provider:
    if config.type == "mock":
        return MockProvider(config)
    if config.type == "openai_compatible":
        return OpenAICompatibleProvider(config, transport=transport)
    if config.type == "http":
        return HTTPProvider(config, transport=transport)
    if config.type == "gemini":
        return GeminiProvider(config, transport=transport)
    raise ValueError(f"unknown provider type '{config.type}'")  # pragma: no cover - Literal guards this
