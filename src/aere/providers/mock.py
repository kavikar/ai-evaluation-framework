"""Deterministic mock provider. No network, no cost; used for CI and demos.

Behaviour is defined by ``ProviderConfig.options``:

``responses``: mapping of case id -> response. A response is either a string or an object
    ``{output, tool_calls, input_tokens, output_tokens, error, latency_ms}``. ``error`` is one
    of the ``ProviderErrorKind`` values and makes the call fail.
``rules``: list of ``{match: <regex>, response: <response>}`` checked against the last user
    message when no case id entry exists.
``default``: response used when nothing else matches. Defaults to echoing the input.
``latency_ms``: fixed simulated latency (default 0).
``jitter_ms``: extra latency, drawn deterministically from ``seed`` + case id + attempt.
``schema_responses``: mapping of structured-output schema name -> response, used for judge calls
    (e.g. ``{ReasonScore: '{"score": 8, "reason": "..."}'}``). Checked before everything else.
``fail_first_attempts``: case id -> number of attempts that fail with ``rate_limit`` before
    succeeding. Exercises retry handling.
``script_file``: path to a YAML/JSON file holding the options above (CLI only).

Every value it returns is synthetic. Results from this provider say nothing about any real model.
"""

from __future__ import annotations

import asyncio
import hashlib
import re
from pathlib import Path
from typing import Any

import yaml

from aere.domain.models import (
    ProviderConfig,
    ProviderErrorKind,
    ProviderResponse,
    TokenUsage,
    ToolCall,
)
from aere.providers.base import Capabilities, Provider, ProviderError, ProviderRequest


def _approx_tokens(text: str) -> int:
    # Deterministic rough count (about 4 characters per token). Labelled as an estimate.
    return max(1, len(text) // 4) if text else 0


class MockProvider(Provider):
    name = "mock"

    def __init__(self, config: ProviderConfig) -> None:
        super().__init__(config)
        opts = dict(config.options)
        script = opts.pop("script_file", None)
        if script:
            loaded = yaml.safe_load(Path(script).read_text(encoding="utf-8")) or {}
            if not isinstance(loaded, dict):
                raise ProviderError(ProviderErrorKind.CONFIG, f"mock script {script} must be a mapping")
            opts = {**loaded, **opts}
        self._responses: dict[str, Any] = opts.get("responses", {}) or {}
        self._rules = [(re.compile(r["match"], re.IGNORECASE), r["response"]) for r in opts.get("rules", [])]
        self._default: Any = opts.get("default")
        self._latency_ms = float(opts.get("latency_ms", 0))
        self._jitter_ms = float(opts.get("jitter_ms", 0))
        self._fail_first: dict[str, int] = opts.get("fail_first_attempts", {}) or {}
        self._schema_responses: dict[str, Any] = opts.get("schema_responses", {}) or {}

    @property
    def capabilities(self) -> Capabilities:
        return Capabilities(tool_calls=True, token_usage=True, seed=True)

    def _select(self, request: ProviderRequest) -> Any:
        if request.schema_name and request.schema_name in self._schema_responses:
            return self._schema_responses[request.schema_name]
        if request.case_id in self._responses:
            return self._responses[request.case_id]
        last_user = next((m.content for m in reversed(request.messages) if m.role == "user"), "")
        for pattern, response in self._rules:
            if pattern.search(last_user):
                return response
        if self._default is not None:
            return self._default
        return last_user

    def _jitter(self, request: ProviderRequest) -> float:
        if not self._jitter_ms:
            return 0.0
        digest = hashlib.sha256(f"{request.seed}:{request.case_id}:{request.attempt}".encode()).digest()
        return (int.from_bytes(digest[:4], "big") / 2**32) * self._jitter_ms

    async def generate(self, request: ProviderRequest) -> ProviderResponse:
        spec = self._select(request)
        if isinstance(spec, str):
            spec = {"output": spec}
        if not isinstance(spec, dict):
            raise ProviderError(
                ProviderErrorKind.CONFIG, f"mock response for {request.case_id} is not a string or mapping"
            )

        delay_ms = float(spec.get("latency_ms", self._latency_ms)) + self._jitter(request)
        if delay_ms > 0:
            await asyncio.sleep(delay_ms / 1000)

        if request.attempt <= int(self._fail_first.get(request.case_id, 0)):
            raise ProviderError(
                ProviderErrorKind.RATE_LIMIT, "mock: simulated rate limit", status_code=429, retry_after=0
            )

        if spec.get("error"):
            kind = ProviderErrorKind(spec["error"])
            raise ProviderError(kind, f"mock: simulated {kind.value}", status_code=spec.get("status_code"))

        output = str(spec.get("output", ""))
        prompt_text = " ".join(m.content for m in request.messages)
        return ProviderResponse(
            output=output,
            tool_calls=[ToolCall.model_validate(t) for t in spec.get("tool_calls", [])],
            usage=TokenUsage(
                input_tokens=spec.get("input_tokens", _approx_tokens(prompt_text)),
                output_tokens=spec.get("output_tokens", _approx_tokens(output)),
            ),
            model=self.config.model or "mock",
        )
