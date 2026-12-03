"""Adapter for OpenAI-compatible Chat Completions APIs (OpenAI, vLLM, LM Studio, Ollama's /v1, ...)."""

from __future__ import annotations

import json
from typing import Any

import httpx

from aere.domain.models import (
    ProviderConfig,
    ProviderErrorKind,
    ProviderResponse,
    TokenUsage,
    ToolCall,
)
from aere.providers.base import Capabilities, Provider, ProviderError, ProviderRequest
from aere.providers.http_common import checked_url, make_client, post_json, read_secret


class OpenAICompatibleProvider(Provider):
    name = "openai_compatible"

    def __init__(self, config: ProviderConfig, transport: httpx.AsyncBaseTransport | None = None) -> None:
        super().__init__(config)
        if not config.model:
            raise ProviderError(ProviderErrorKind.CONFIG, "openai_compatible provider needs 'model'")
        base = (config.base_url or "https://api.openai.com/v1").rstrip("/")
        self._url = checked_url(f"{base}/chat/completions")
        # Local servers (Ollama, vLLM) often need no key.
        self._key = read_secret(
            config.api_key_env, required=bool(config.options.get("require_api_key", config.api_key_env))
        )
        self._client = make_client(transport)
        self._tools: list[dict[str, Any]] = list(config.options.get("tools", []))

    @property
    def capabilities(self) -> Capabilities:
        return Capabilities(tool_calls=True, token_usage=True, seed=True)

    def build_payload(self, request: ProviderRequest) -> dict[str, Any]:
        messages = [m.model_dump() for m in request.messages]
        if request.context:
            ctx = "\n\n".join(f"[doc {i + 1}]\n{c}" for i, c in enumerate(request.context))
            messages.insert(0, {"role": "system", "content": f"Reference documents:\n{ctx}"})
        payload: dict[str, Any] = {"model": self.config.model, "messages": messages}
        if self.config.temperature is not None:
            payload["temperature"] = self.config.temperature
        if self.config.max_tokens is not None:
            payload["max_tokens"] = self.config.max_tokens
        seed = self.config.seed if self.config.seed is not None else request.seed
        payload["seed"] = seed
        if self._tools:
            payload["tools"] = self._tools
        if request.response_schema is not None:
            payload["response_format"] = {
                "type": "json_schema",
                "json_schema": {"name": request.schema_name or "response", "schema": request.response_schema},
            }
        return payload

    async def generate(self, request: ProviderRequest) -> ProviderResponse:
        headers = {"content-type": "application/json", **self.config.headers}
        if self._key:
            headers["authorization"] = f"Bearer {self._key}"
        data = await post_json(self._client, self._url, self.build_payload(request), headers)
        return self.parse(data)

    @staticmethod
    def parse(data: dict[str, Any]) -> ProviderResponse:
        try:
            message = data["choices"][0]["message"]
        except (KeyError, IndexError, TypeError) as exc:
            raise ProviderError(ProviderErrorKind.BAD_RESPONSE, "response has no choices[0].message") from exc
        calls = []
        for tc in message.get("tool_calls") or []:
            fn = tc.get("function", {})
            args_raw = fn.get("arguments") or "{}"
            try:
                args = json.loads(args_raw) if isinstance(args_raw, str) else dict(args_raw)
            except (ValueError, TypeError):
                args = {"_unparsed": args_raw}
            calls.append(ToolCall(name=fn.get("name", ""), arguments=args))
        usage = data.get("usage") or {}
        return ProviderResponse(
            output=message.get("content") or "",
            tool_calls=calls,
            usage=TokenUsage(input_tokens=usage.get("prompt_tokens"), output_tokens=usage.get("completion_tokens")),
            model=data.get("model"),
            raw=data,
        )

    async def aclose(self) -> None:
        await self._client.aclose()
