"""Provider adapter tests. No network: httpx.MockTransport stands in for remote APIs."""

from __future__ import annotations

import json
from typing import Any

import httpx
import pytest

from aere.domain.models import Message, ProviderConfig, ProviderErrorKind
from aere.providers.base import ProviderError, ProviderRequest
from aere.providers.http import HTTPProvider
from aere.providers.mock import MockProvider
from aere.providers.openai_compat import OpenAICompatibleProvider

pytestmark = pytest.mark.anyio


def req(
    case_id: str = "c1", text: str = "hello", attempt: int = 1, context: list[str] | None = None
) -> ProviderRequest:
    return ProviderRequest(
        case_id=case_id, messages=[Message(role="user", content=text)], attempt=attempt, context=context or [], seed=7
    )


# ----------------------------------------------------------------------------- mock
async def test_mock_responses_rules_default_and_echo() -> None:
    p = MockProvider(
        ProviderConfig(
            type="mock",
            options={
                "responses": {"c1": "by id"},
                "rules": [{"match": "refund", "response": "by rule"}],
            },
        )
    )
    assert (await p.generate(req("c1"))).output == "by id"
    assert (await p.generate(req("c2", "please REFUND me"))).output == "by rule"
    assert (await p.generate(req("c3", "echo me"))).output == "echo me"
    p2 = MockProvider(ProviderConfig(type="mock", options={"default": "fallback"}))
    assert (await p2.generate(req("zz"))).output == "fallback"


async def test_mock_errors_tool_calls_and_tokens() -> None:
    p = MockProvider(
        ProviderConfig(
            type="mock",
            options={
                "responses": {
                    "t": {
                        "output": "ok",
                        "tool_calls": [{"name": "get", "arguments": {"id": 1}}],
                        "input_tokens": 5,
                        "output_tokens": 2,
                    },
                    "e": {"error": "server", "status_code": 503},
                }
            },
        )
    )
    r = await p.generate(req("t"))
    assert r.tool_calls[0].name == "get" and r.usage.total == 7
    with pytest.raises(ProviderError) as ei:
        await p.generate(req("e"))
    assert ei.value.kind == ProviderErrorKind.SERVER and ei.value.retryable


async def test_mock_fail_first_attempts() -> None:
    p = MockProvider(ProviderConfig(type="mock", options={"fail_first_attempts": {"c1": 2}}))
    for attempt in (1, 2):
        with pytest.raises(ProviderError) as ei:
            await p.generate(req(attempt=attempt))
        assert ei.value.kind == ProviderErrorKind.RATE_LIMIT
    assert (await p.generate(req(attempt=3))).output == "hello"


def test_mock_jitter_is_deterministic() -> None:
    p = MockProvider(ProviderConfig(type="mock", options={"jitter_ms": 100}))
    assert p._jitter(req()) == p._jitter(req())
    assert p._jitter(req()) != p._jitter(req(attempt=2))


# ------------------------------------------------------------------- openai-compatible
def openai_handler(
    captured: dict[str, Any], status: int = 200, body: Any = None, headers: dict[str, str] | None = None
):  # type: ignore[no-untyped-def]
    def handler(request: httpx.Request) -> httpx.Response:
        captured["url"] = str(request.url)
        captured["headers"] = dict(request.headers)
        captured["json"] = json.loads(request.content)
        default = {
            "model": "m-1",
            "choices": [
                {
                    "message": {
                        "content": "hi",
                        "tool_calls": [
                            {
                                "type": "function",
                                "function": {"name": "get_payment_status", "arguments": '{"payment_id": "p1"}'},
                            }
                        ],
                    }
                }
            ],
            "usage": {"prompt_tokens": 11, "completion_tokens": 3},
        }
        return httpx.Response(status, json=body if body is not None else default, headers=headers or {})

    return handler


async def test_openai_payload_auth_and_parsing(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("TEST_OAI_KEY", "sk-testkey-123456789012345")
    captured: dict[str, Any] = {}
    cfg = ProviderConfig(
        type="openai_compatible", model="m-1", api_key_env="TEST_OAI_KEY", temperature=0, max_tokens=50
    )
    p = OpenAICompatibleProvider(cfg, transport=httpx.MockTransport(openai_handler(captured)))
    r = await p.generate(req(context=["doc text"]))
    assert captured["url"] == "https://api.openai.com/v1/chat/completions"
    assert captured["headers"]["authorization"] == "Bearer sk-testkey-123456789012345"
    body = captured["json"]
    assert body["model"] == "m-1" and body["temperature"] == 0 and body["max_tokens"] == 50 and body["seed"] == 7
    assert body["messages"][0]["role"] == "system" and "doc text" in body["messages"][0]["content"]
    assert r.output == "hi" and r.usage.input_tokens == 11 and r.usage.output_tokens == 3
    assert r.tool_calls[0].name == "get_payment_status" and r.tool_calls[0].arguments == {"payment_id": "p1"}
    await p.aclose()


@pytest.mark.parametrize(
    "status,kind,retryable",
    [
        (401, ProviderErrorKind.AUTH, False),
        (403, ProviderErrorKind.AUTH, False),
        (429, ProviderErrorKind.RATE_LIMIT, True),
        (500, ProviderErrorKind.SERVER, True),
        (503, ProviderErrorKind.SERVER, True),
        (400, ProviderErrorKind.BAD_REQUEST, False),
        (302, ProviderErrorKind.BAD_RESPONSE, False),
    ],
)
async def test_openai_error_normalization(status: int, kind: ProviderErrorKind, retryable: bool) -> None:
    cap: dict[str, Any] = {}
    p = OpenAICompatibleProvider(
        ProviderConfig(type="openai_compatible", model="m"),
        transport=httpx.MockTransport(openai_handler(cap, status, {"error": "x"}, {"retry-after": "2"})),
    )
    with pytest.raises(ProviderError) as ei:
        await p.generate(req())
    assert ei.value.kind == kind and ei.value.retryable is retryable and ei.value.status_code == status
    if status == 429:
        assert ei.value.retry_after == 2.0


async def test_openai_error_body_is_redacted() -> None:
    def handler(_: httpx.Request) -> httpx.Response:
        return httpx.Response(401, json={"error": "Incorrect API key provided: sk-abcdefghijklmnopqrstuvwxyz"})

    p = OpenAICompatibleProvider(
        ProviderConfig(type="openai_compatible", model="m"), transport=httpx.MockTransport(handler)
    )
    with pytest.raises(ProviderError) as ei:
        await p.generate(req())
    assert "sk-abcdefghijklmnop" not in ei.value.message


async def test_openai_network_and_timeout_errors() -> None:
    def refuse(_: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("refused")

    def slow(_: httpx.Request) -> httpx.Response:
        raise httpx.ReadTimeout("slow")

    for handler, kind in ((refuse, ProviderErrorKind.NETWORK), (slow, ProviderErrorKind.TIMEOUT)):
        p = OpenAICompatibleProvider(
            ProviderConfig(type="openai_compatible", model="m"), transport=httpx.MockTransport(handler)
        )
        with pytest.raises(ProviderError) as ei:
            await p.generate(req())
        assert ei.value.kind == kind


@pytest.mark.parametrize("body", [{"choices": []}, {"nope": 1}, ["list"]])
async def test_openai_malformed_response(body: Any) -> None:
    p = OpenAICompatibleProvider(
        ProviderConfig(type="openai_compatible", model="m"),
        transport=httpx.MockTransport(lambda r: httpx.Response(200, json=body)),
    )
    with pytest.raises(ProviderError) as ei:
        await p.generate(req())
    assert ei.value.kind == ProviderErrorKind.BAD_RESPONSE


def test_openai_config_errors(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("MISSING_KEY", raising=False)
    with pytest.raises(ProviderError, match="needs 'model'"):
        OpenAICompatibleProvider(ProviderConfig(type="openai_compatible"))
    with pytest.raises(ProviderError, match="MISSING_KEY is not set"):
        OpenAICompatibleProvider(ProviderConfig(type="openai_compatible", model="m", api_key_env="MISSING_KEY"))
    with pytest.raises(ProviderError, match="not in AERE_ALLOWED_HOSTS") as ei:
        OpenAICompatibleProvider(
            ProviderConfig(type="openai_compatible", model="m", base_url="http://169.254.169.254/v1")
        )
    assert ei.value.kind == ProviderErrorKind.CONFIG


# ------------------------------------------------------------------------ custom HTTP
async def test_http_provider_template_and_paths(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("APP_KEY", "app-secret-value")
    captured: dict[str, Any] = {}

    def handler(request: httpx.Request) -> httpx.Response:
        captured["json"] = json.loads(request.content)
        captured["headers"] = dict(request.headers)
        return httpx.Response(
            200,
            json={"data": {"answer": "ok", "tools": [{"name": "t1", "arguments": {}}], "usage": {"in": 4, "out": 2}}},
        )

    cfg = ProviderConfig(
        type="http",
        base_url="http://localhost:9000/ask",
        api_key_env="APP_KEY",
        options={
            "request_template": {"q": "{input}", "id": "{case_id}", "history": "$messages", "docs": "$context", "n": 3},
            "output_path": "data.answer",
            "tool_calls_path": "data.tools",
            "input_tokens_path": "data.usage.in",
            "output_tokens_path": "data.usage.out",
            "api_key_header": "x-api-key",
        },
    )
    p = HTTPProvider(cfg, transport=httpx.MockTransport(handler))
    r = await p.generate(req(text="price {in} braces", context=["d1"]))
    assert captured["json"] == {
        "q": "price {in} braces",
        "id": "c1",
        "history": [{"role": "user", "content": "price {in} braces"}],
        "docs": ["d1"],
        "n": 3,
    }
    assert captured["headers"]["x-api-key"] == "app-secret-value"
    assert (
        r.output == "ok" and r.tool_calls[0].name == "t1" and r.usage.input_tokens == 4 and r.usage.output_tokens == 2
    )


async def test_http_provider_missing_output_path() -> None:
    p = HTTPProvider(
        ProviderConfig(type="http", base_url="http://localhost/x", options={"output_path": "a.b"}),
        transport=httpx.MockTransport(lambda r: httpx.Response(200, json={"a": {}})),
    )
    with pytest.raises(ProviderError) as ei:
        await p.generate(req())
    assert ei.value.kind == ProviderErrorKind.BAD_RESPONSE


async def test_http_provider_does_not_follow_redirects() -> None:
    p = HTTPProvider(
        ProviderConfig(type="http", base_url="http://localhost/x"),
        transport=httpx.MockTransport(lambda r: httpx.Response(307, headers={"location": "http://169.254.169.254/"})),
    )
    with pytest.raises(ProviderError) as ei:
        await p.generate(req())
    assert ei.value.kind == ProviderErrorKind.BAD_RESPONSE
