"""Native adapter for the Google Gemini API (generateContent, REST, no SDK).

Reference checked 2026-12-03: POST {base}/models/{model}:generateContent, key in ``x-goog-api-key``,
``generationConfig.responseMimeType`` + ``responseJsonSchema`` for structured output.

Options (``ProviderConfig.options``):
``structured_output``: ``json_schema`` (default: responseMimeType + responseJsonSchema),
    ``mime_only`` (JSON mode without a schema) or ``off``.
``thinking``: dict passed through as ``generationConfig.thinkingConfig`` (e.g. ``{thinkingLevel: LOW}``).
    Not sent by default: valid fields differ between Gemini generations.
``safety_settings``: list passed through as ``safetySettings``.
``tools``: list of function declarations passed as ``tools: [{functionDeclarations: [...]}]``.
"""

from __future__ import annotations

from typing import Any

import httpx

from aere.domain.models import ProviderConfig, ProviderErrorKind, ProviderResponse, TokenUsage, ToolCall
from aere.providers.base import Capabilities, Provider, ProviderError, ProviderRequest
from aere.providers.http_common import checked_url, make_client, post_json, read_secret

DEFAULT_BASE_URL = "https://generativelanguage.googleapis.com/v1beta"
_BLOCKED_FINISH = {"SAFETY", "BLOCKLIST", "PROHIBITED_CONTENT", "SPII", "RECITATION", "IMAGE_SAFETY"}

# JSON Schema keywords Gemini's responseJsonSchema documents as supported. Others are stripped
# (Pydantic emits e.g. "default" and "title"-like extras that the API may reject).
_SUPPORTED_SCHEMA_KEYS = {
    "$id",
    "$defs",
    "$ref",
    "$anchor",
    "type",
    "format",
    "title",
    "description",
    "enum",
    "items",
    "prefixItems",
    "minItems",
    "maxItems",
    "minimum",
    "maximum",
    "anyOf",
    "oneOf",
    "properties",
    "additionalProperties",
    "required",
    "propertyOrdering",
}


def sanitize_schema(node: Any) -> Any:
    """Keep only supported keywords, recursively. Property names under properties/$defs are kept as-is."""
    if isinstance(node, list):
        return [sanitize_schema(n) for n in node]
    if not isinstance(node, dict):
        return node
    out: dict[str, Any] = {}
    for key, value in node.items():
        if key not in _SUPPORTED_SCHEMA_KEYS:
            continue
        if key in ("properties", "$defs") and isinstance(value, dict):
            out[key] = {name: sanitize_schema(sub) for name, sub in value.items()}
        else:
            out[key] = sanitize_schema(value)
    return out


class GeminiProvider(Provider):
    name = "gemini"

    def __init__(self, config: ProviderConfig, transport: httpx.AsyncBaseTransport | None = None) -> None:
        super().__init__(config)
        if not config.model:
            raise ProviderError(ProviderErrorKind.CONFIG, "gemini provider needs 'model'")
        model = config.model.removeprefix("models/")
        base = (config.base_url or DEFAULT_BASE_URL).rstrip("/")
        self._url = checked_url(f"{base}/models/{model}:generateContent")
        self._key = read_secret(config.api_key_env or "GEMINI_API_KEY", required=True)
        self._client = make_client(transport)
        mode = config.options.get("structured_output", "json_schema")
        if mode not in ("json_schema", "mime_only", "off"):
            raise ProviderError(ProviderErrorKind.CONFIG, f"unknown structured_output mode '{mode}'")
        self._structured = mode

    @property
    def capabilities(self) -> Capabilities:
        return Capabilities(tool_calls=True, token_usage=True, seed=True)

    def build_payload(self, request: ProviderRequest) -> dict[str, Any]:
        system_parts: list[str] = [m.content for m in request.messages if m.role == "system"]
        if request.context:
            docs = "\n\n".join(f"[doc {i + 1}]\n{c}" for i, c in enumerate(request.context))
            system_parts.append(f"Reference documents:\n{docs}")
        contents = [
            {"role": "model" if m.role == "assistant" else "user", "parts": [{"text": m.content}]}
            for m in request.messages
            if m.role != "system"
        ]
        gen: dict[str, Any] = {}
        cfg = self.config
        if cfg.temperature is not None:
            gen["temperature"] = cfg.temperature
        if cfg.max_tokens is not None:
            gen["maxOutputTokens"] = cfg.max_tokens
        gen["seed"] = cfg.seed if cfg.seed is not None else request.seed
        if request.response_schema is not None and self._structured != "off":
            gen["responseMimeType"] = "application/json"
            if self._structured == "json_schema":
                gen["responseJsonSchema"] = sanitize_schema(request.response_schema)
        if cfg.options.get("thinking"):
            gen["thinkingConfig"] = dict(cfg.options["thinking"])
        payload: dict[str, Any] = {"contents": contents, "generationConfig": gen}
        if system_parts:
            payload["systemInstruction"] = {"parts": [{"text": "\n\n".join(system_parts)}]}
        if cfg.options.get("safety_settings"):
            payload["safetySettings"] = list(cfg.options["safety_settings"])
        if cfg.options.get("tools"):
            payload["tools"] = [{"functionDeclarations": list(cfg.options["tools"])}]
        return payload

    async def generate(self, request: ProviderRequest) -> ProviderResponse:
        headers = {"content-type": "application/json", "x-goog-api-key": self._key or "", **self.config.headers}
        data = await post_json(self._client, self._url, self.build_payload(request), headers)
        return self.parse(data)

    @staticmethod
    def parse(data: dict[str, Any]) -> ProviderResponse:
        block = (data.get("promptFeedback") or {}).get("blockReason")
        if block:
            raise ProviderError(ProviderErrorKind.CONTENT_FILTERED, f"prompt blocked: {block}")
        candidates = data.get("candidates") or []
        if not candidates:
            raise ProviderError(ProviderErrorKind.BAD_RESPONSE, "response has no candidates")
        cand = candidates[0]
        finish = cand.get("finishReason")
        if finish in _BLOCKED_FINISH:
            raise ProviderError(ProviderErrorKind.CONTENT_FILTERED, f"answer blocked: finishReason={finish}")
        parts = (cand.get("content") or {}).get("parts") or []
        texts = [p["text"] for p in parts if isinstance(p.get("text"), str) and not p.get("thought")]
        calls = [
            ToolCall(name=p["functionCall"].get("name", ""), arguments=p["functionCall"].get("args") or {})
            for p in parts
            if isinstance(p.get("functionCall"), dict)
        ]
        if not texts and not calls:
            raise ProviderError(ProviderErrorKind.BAD_RESPONSE, f"candidate has no text (finishReason={finish})")
        usage = data.get("usageMetadata") or {}
        out_tokens = usage.get("candidatesTokenCount")
        if usage.get("thoughtsTokenCount") is not None:  # thinking tokens are billed as output
            out_tokens = (out_tokens or 0) + usage["thoughtsTokenCount"]
        return ProviderResponse(
            output="".join(texts),
            tool_calls=calls,
            usage=TokenUsage(input_tokens=usage.get("promptTokenCount"), output_tokens=out_tokens),
            model=data.get("modelVersion"),
            raw={"finishReason": finish, "responseId": data.get("responseId")},
        )

    async def aclose(self) -> None:
        await self._client.aclose()
