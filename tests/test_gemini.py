"""Gemini adapter: request shape, response parsing, errors. No network (httpx.MockTransport)."""

from __future__ import annotations

import json
from typing import Any

import httpx
import pytest

from aere.domain.models import FailureCategory, Message, ProviderConfig, ProviderErrorKind
from aere.engine.classification import classify_provider_error
from aere.providers.base import ProviderError, ProviderRequest
from aere.providers.gemini import GeminiProvider, sanitize_schema

pytestmark = pytest.mark.anyio

OK = {
    "candidates": [
        {
            "content": {
                "role": "model",
                "parts": [
                    {"text": "thinking...", "thought": True},
                    {"text": '{"score": 8, '},
                    {"text": '"reason": "ok"}'},
                ],
            },
            "finishReason": "STOP",
        }
    ],
    "usageMetadata": {"promptTokenCount": 40, "candidatesTokenCount": 12, "thoughtsTokenCount": 30},
    "modelVersion": "gemini-test-001",
}


def provider(monkeypatch: pytest.MonkeyPatch, handler: Any, **cfg: Any) -> GeminiProvider:
    monkeypatch.setenv("GEMINI_API_KEY", "AIza-test-key-000000000000")
    config = ProviderConfig(type="gemini", model=cfg.pop("model", "gemini-test"), **cfg)
    return GeminiProvider(config, transport=httpx.MockTransport(handler))


def req(**kw: Any) -> ProviderRequest:
    msgs = kw.pop(
        "messages",
        [
            Message(role="system", content="be strict"),
            Message(role="user", content="q1"),
            Message(role="assistant", content="a1"),
            Message(role="user", content="q2"),
        ],
    )
    return ProviderRequest(case_id="c", messages=msgs, seed=7, **kw)


async def test_request_shape_and_parsing(monkeypatch: pytest.MonkeyPatch) -> None:
    seen: dict[str, Any] = {}

    def handler(r: httpx.Request) -> httpx.Response:
        seen["url"], seen["headers"], seen["body"] = str(r.url), dict(r.headers), json.loads(r.content)
        return httpx.Response(200, json=OK)

    schema = {
        "title": "ReasonScore",
        "type": "object",
        "properties": {"score": {"type": "number", "title": "Score", "default": 0}, "reason": {"type": "string"}},
        "required": ["score", "reason"],
        "additionalProperties": False,
    }
    p = provider(monkeypatch, handler, temperature=0, max_tokens=256)
    r = await p.generate(req(context=["doc A"], response_schema=schema, schema_name="ReasonScore"))
    assert seen["url"] == "https://generativelanguage.googleapis.com/v1beta/models/gemini-test:generateContent"
    assert seen["headers"]["x-goog-api-key"] == "AIza-test-key-000000000000"
    assert "authorization" not in seen["headers"]
    body = seen["body"]
    assert [c["role"] for c in body["contents"]] == ["user", "model", "user"]
    assert "be strict" in body["systemInstruction"]["parts"][0]["text"]
    assert "doc A" in body["systemInstruction"]["parts"][0]["text"]
    gen = body["generationConfig"]
    assert gen["temperature"] == 0 and gen["maxOutputTokens"] == 256 and gen["seed"] == 7
    assert gen["responseMimeType"] == "application/json"
    assert "default" not in json.dumps(gen["responseJsonSchema"])  # unsupported keyword stripped
    assert gen["responseJsonSchema"]["properties"]["score"] == {"type": "number", "title": "Score"}
    assert "thinkingConfig" not in gen  # never sent unless configured
    # thought parts excluded, text parts joined, thinking tokens billed as output
    assert r.output == '{"score": 8, "reason": "ok"}'
    assert (r.usage.input_tokens, r.usage.output_tokens, r.model) == (40, 42, "gemini-test-001")
    await p.aclose()


async def test_options_structured_modes_thinking_tools(monkeypatch: pytest.MonkeyPatch) -> None:
    bodies: list[dict[str, Any]] = []

    def handler(r: httpx.Request) -> httpx.Response:
        bodies.append(json.loads(r.content))
        return httpx.Response(
            200,
            json={
                "candidates": [
                    {
                        "content": {
                            "parts": [{"functionCall": {"name": "get_payment_status", "args": {"payment_id": "p1"}}}]
                        },
                        "finishReason": "STOP",
                    }
                ]
            },
        )

    p = provider(
        monkeypatch,
        handler,
        model="models/gemini-test",
        options={
            "structured_output": "mime_only",
            "thinking": {"thinkingLevel": "LOW"},
            "tools": [{"name": "get_payment_status", "parameters": {"type": "object"}}],
        },
    )
    r = await p.generate(req(response_schema={"type": "object"}, schema_name="X"))
    gen = bodies[0]["generationConfig"]
    assert gen["responseMimeType"] == "application/json" and "responseJsonSchema" not in gen
    assert gen["thinkingConfig"] == {"thinkingLevel": "LOW"}
    assert bodies[0]["tools"][0]["functionDeclarations"][0]["name"] == "get_payment_status"
    assert r.tool_calls[0].name == "get_payment_status" and r.tool_calls[0].arguments == {"payment_id": "p1"}
    assert r.output == ""


@pytest.mark.parametrize(
    "body,kind",
    [
        ({"promptFeedback": {"blockReason": "SAFETY"}}, ProviderErrorKind.CONTENT_FILTERED),
        (
            {"candidates": [{"finishReason": "PROHIBITED_CONTENT", "content": {"parts": []}}]},
            ProviderErrorKind.CONTENT_FILTERED,
        ),
        ({"candidates": []}, ProviderErrorKind.BAD_RESPONSE),
        (
            {"candidates": [{"finishReason": "MAX_TOKENS", "content": {"parts": [{"text": "t", "thought": True}]}}]},
            ProviderErrorKind.BAD_RESPONSE,
        ),
    ],
)
async def test_blocked_and_empty_responses(
    monkeypatch: pytest.MonkeyPatch, body: dict[str, Any], kind: ProviderErrorKind
) -> None:
    p = provider(monkeypatch, lambda r: httpx.Response(200, json=body))
    with pytest.raises(ProviderError) as ei:
        await p.generate(req())
    assert ei.value.kind == kind


def test_content_filter_is_an_application_outcome() -> None:
    assert classify_provider_error(ProviderErrorKind.CONTENT_FILTERED) == FailureCategory.APPLICATION


async def test_invalid_key_400_is_auth_and_retry_delay_is_read(monkeypatch: pytest.MonkeyPatch) -> None:
    bad_key = {
        "error": {
            "code": 400,
            "status": "INVALID_ARGUMENT",
            "message": "API key not valid.",
            "details": [{"reason": "API_KEY_INVALID"}],
        }
    }
    p = provider(monkeypatch, lambda r: httpx.Response(400, json=bad_key))
    with pytest.raises(ProviderError) as ei:
        await p.generate(req())
    assert ei.value.kind == ProviderErrorKind.AUTH and not ei.value.retryable
    quota = {
        "error": {
            "code": 429,
            "status": "RESOURCE_EXHAUSTED",
            "details": [{"@type": "type.googleapis.com/google.rpc.RetryInfo", "retryDelay": "12.5s"}],
        }
    }
    p = provider(monkeypatch, lambda r: httpx.Response(429, json=quota))
    with pytest.raises(ProviderError) as ei:
        await p.generate(req())
    assert ei.value.kind == ProviderErrorKind.RATE_LIMIT and ei.value.retry_after == 12.5
    other = provider(monkeypatch, lambda r: httpx.Response(400, json={"error": {"status": "INVALID_ARGUMENT"}}))
    with pytest.raises(ProviderError) as ei:
        await other.generate(req())
    assert ei.value.kind == ProviderErrorKind.BAD_REQUEST


def test_config_errors(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("GEMINI_API_KEY", raising=False)
    with pytest.raises(ProviderError, match="GEMINI_API_KEY is not set"):
        GeminiProvider(ProviderConfig(type="gemini", model="m"))
    monkeypatch.setenv("GEMINI_API_KEY", "x")
    with pytest.raises(ProviderError, match="needs 'model'"):
        GeminiProvider(ProviderConfig(type="gemini"))
    with pytest.raises(ProviderError, match="structured_output"):
        GeminiProvider(ProviderConfig(type="gemini", model="m", options={"structured_output": "bogus"}))
    with pytest.raises(ProviderError, match="AERE_ALLOWED_HOSTS"):
        GeminiProvider(ProviderConfig(type="gemini", model="m", base_url="https://evil.example.com/v1beta"))


def test_sanitize_schema_keeps_property_names_and_refs() -> None:
    s = {
        "$defs": {"V": {"type": "object", "properties": {"default": {"type": "string", "default": "x"}}}},
        "type": "object",
        "properties": {"verdicts": {"type": "array", "items": {"$ref": "#/$defs/V"}}},
        "examples": [1],
    }
    out = sanitize_schema(s)
    assert "examples" not in out
    assert out["$defs"]["V"]["properties"]["default"] == {"type": "string"}  # property named "default" kept
    assert out["properties"]["verdicts"]["items"] == {"$ref": "#/$defs/V"}


async def test_gemini_as_deepeval_judge(monkeypatch: pytest.MonkeyPatch) -> None:
    """End to end: llm_rubric scored by a (mocked) Gemini judge through AERE's Judge."""
    pytest.importorskip("deepeval")
    from aere.domain.models import JudgeConfig, ProviderResponse, TestCase
    from aere.evaluators.base import EvalContext
    from aere.evaluators.registry import default_registry
    from aere.judges.judge import Judge

    sent: list[dict[str, Any]] = []

    def handler(r: httpx.Request) -> httpx.Response:
        sent.append(json.loads(r.content))
        return httpx.Response(
            200,
            json={
                "candidates": [
                    {
                        "content": {"parts": [{"text": '{"reason": "names the endpoint", "score": 9}'}]},
                        "finishReason": "STOP",
                    }
                ],
                "usageMetadata": {"promptTokenCount": 500, "candidatesTokenCount": 20},
            },
        )

    judge_provider = provider(monkeypatch, handler, temperature=0)
    cfg = JudgeConfig(provider=judge_provider.config)
    ctx = EvalContext(
        case=TestCase(id="c", input="How do I pay?"),
        response=ProviderResponse(output="POST /v2/payments"),
        params={"rubric": {"name": "r", "version": "1", "steps": ["Names POST /v2/payments"]}},
        judge=Judge(judge_provider, cfg, "c"),
    )
    r = await default_registry().get("llm_rubric").aevaluate(ctx)
    assert r.passed is True and r.score == pytest.approx(0.9)
    assert sent[0]["generationConfig"]["responseJsonSchema"]["required"] == ["reason", "score"]
    assert r.evidence["judge_input_tokens"] == 500 and r.evidence["judge"].startswith("gemini:gemini-test")
