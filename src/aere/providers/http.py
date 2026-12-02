"""Generic adapter for a custom REST AI application.

Options (``ProviderConfig.options``):

``request_template``: JSON object sent as the body. String values may contain the
    placeholders ``{input}``, ``{case_id}`` and ``{seed}``. The special value ``"$messages"``
    is replaced by the list of messages and ``"$context"`` by the context list.
    Default: ``{"input": "{input}"}``.
``output_path``: dotted path to the answer text in the response JSON (default ``output``).
``tool_calls_path``: dotted path to a list of ``{name, arguments}`` (optional).
``input_tokens_path`` / ``output_tokens_path``: dotted paths to token counts (optional).
``api_key_header``: header that carries the secret from ``api_key_env``
    (default ``authorization`` with a ``Bearer`` prefix).
"""

from __future__ import annotations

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

_MISSING = object()


def get_path(data: Any, path: str) -> Any:
    cur = data
    for part in path.split("."):
        if isinstance(cur, dict) and part in cur:
            cur = cur[part]
        elif isinstance(cur, list) and part.isdigit() and int(part) < len(cur):
            cur = cur[int(part)]
        else:
            return _MISSING
    return cur


class HTTPProvider(Provider):
    name = "http"

    def __init__(self, config: ProviderConfig, transport: httpx.AsyncBaseTransport | None = None) -> None:
        super().__init__(config)
        self._url = checked_url(config.base_url)
        self._key = read_secret(config.api_key_env, required=bool(config.api_key_env))
        self._client = make_client(transport)
        opts = config.options
        self._template: dict[str, Any] = opts.get("request_template", {"input": "{input}"})
        self._output_path: str = opts.get("output_path", "output")
        self._tool_calls_path: str | None = opts.get("tool_calls_path")
        self._in_tok: str | None = opts.get("input_tokens_path")
        self._out_tok: str | None = opts.get("output_tokens_path")
        self._key_header: str = opts.get("api_key_header", "authorization")

    @property
    def capabilities(self) -> Capabilities:
        return Capabilities(tool_calls=bool(self._tool_calls_path), token_usage=bool(self._in_tok or self._out_tok))

    def render(self, request: ProviderRequest) -> dict[str, Any]:
        last_user = next((m.content for m in reversed(request.messages) if m.role == "user"), "")
        values = {"input": last_user, "case_id": request.case_id, "seed": str(request.seed)}

        def fill(node: Any) -> Any:
            if node == "$messages":
                return [m.model_dump() for m in request.messages]
            if node == "$context":
                return list(request.context)
            if isinstance(node, str):
                # str.replace, not str.format: user input may contain braces.
                for k, v in values.items():
                    node = node.replace("{" + k + "}", v)
                return node
            if isinstance(node, dict):
                return {k: fill(v) for k, v in node.items()}
            if isinstance(node, list):
                return [fill(v) for v in node]
            return node

        rendered = fill(self._template)
        if not isinstance(rendered, dict):
            raise ProviderError(ProviderErrorKind.CONFIG, "request_template must be a JSON object")
        return rendered

    async def generate(self, request: ProviderRequest) -> ProviderResponse:
        headers = {"content-type": "application/json", **self.config.headers}
        if self._key:
            headers[self._key_header] = f"Bearer {self._key}" if self._key_header == "authorization" else self._key
        data = await post_json(self._client, self._url, self.render(request), headers)

        output = get_path(data, self._output_path)
        if output is _MISSING:
            raise ProviderError(ProviderErrorKind.BAD_RESPONSE, f"response has no '{self._output_path}'")
        calls: list[ToolCall] = []
        if self._tool_calls_path:
            raw_calls = get_path(data, self._tool_calls_path)
            if isinstance(raw_calls, list):
                try:
                    calls = [ToolCall.model_validate(c) for c in raw_calls]
                except ValueError as exc:
                    raise ProviderError(ProviderErrorKind.BAD_RESPONSE, f"invalid tool calls: {exc}") from exc

        def tok(path: str | None) -> int | None:
            if not path:
                return None
            v = get_path(data, path)
            return v if isinstance(v, int) else None

        return ProviderResponse(
            output=output if isinstance(output, str) else str(output),
            tool_calls=calls,
            usage=TokenUsage(input_tokens=tok(self._in_tok), output_tokens=tok(self._out_tok)),
            model=self.config.model,
            raw=data,
        )

    async def aclose(self) -> None:
        await self._client.aclose()
