"""Promptfoo Python provider that calls the system under test through an AERE provider adapter.

Promptfoo loads the generated ``aere_provider.py`` shim, which re-exports ``call_api`` from here.
Run Promptfoo with ``PROMPTFOO_PYTHON`` pointing at the Python that has AERE installed.
"""

from __future__ import annotations

import asyncio
import json
from typing import Any

from aere.domain.models import ExecutionLimits, Message, ProviderConfig, ProviderErrorKind
from aere.providers.base import ProviderError, ProviderRequest
from aere.providers.registry import create_provider


def call_api(prompt: str, options: dict[str, Any], context: dict[str, Any]) -> dict[str, Any]:
    config = options.get("config") or {}
    cfg = ProviderConfig.model_validate(config["aere_provider"])
    limits = ExecutionLimits.model_validate(config.get("aere_limits") or {})
    variables = (context or {}).get("vars", {}) or {}
    case_id = str(variables.get("aere_case_id", "promptfoo"))

    async def go() -> Any:
        # Same bounded retry/timeout policy as the AERE runner. Without it, a provider that fails its first
        # attempt deterministically makes Promptfoo's own rate-limit backoff wait indefinitely.
        provider = create_provider(cfg)
        try:
            for attempt in range(1, limits.max_attempts + 1):
                request = ProviderRequest(
                    case_id=case_id,
                    messages=[Message(role="user", content=prompt)],
                    context=json.loads(variables.get("aere_context") or "[]"),
                    seed=int(variables.get("aere_seed", 0)),
                    attempt=attempt,
                )
                try:
                    async with asyncio.timeout(limits.timeout_seconds):
                        return await provider.generate(request)
                except TimeoutError:
                    err = ProviderError(ProviderErrorKind.TIMEOUT, f"no response within {limits.timeout_seconds}s")
                except ProviderError as exc:
                    err = exc
                if not err.retryable or attempt == limits.max_attempts:
                    raise err
                backoff = min(limits.backoff_max_seconds, limits.backoff_base_seconds * 2 ** (attempt - 1))
                await asyncio.sleep(
                    min(err.retry_after if err.retry_after is not None else backoff, limits.backoff_max_seconds)
                )
            raise AssertionError("unreachable")
        finally:
            await provider.aclose()

    try:
        resp = asyncio.run(go())
    except ProviderError as exc:
        # Becomes failureReason=2 in Promptfoo; imported into AERE with the normalised error kind.
        return {"error": f"aere:{exc.kind.value}: {exc.message}"}
    usage = resp.usage
    return {
        "output": resp.output,
        "tokenUsage": {
            "prompt": usage.input_tokens or 0,
            "completion": usage.output_tokens or 0,
            "total": usage.total or 0,
        },
        "metadata": {"tool_calls": [t.model_dump() for t in resp.tool_calls]},
    }
