"""The OpenAI-compatible adapter over a real local socket.

The other provider tests use httpx's MockTransport. This one starts a stdlib HTTP server on
127.0.0.1 that answers in the documented shape of Ollama's /v1/chat/completions, so the
request really crosses the network stack: URL allowlist, JSON encoding, keep-alive, and the
runner's timeout cancelling an in-flight request.

It is still a fake server. It proves the adapter speaks the protocol; it says nothing about a
real Ollama build or model. scripts/verify-ollama.sh is the live check.
"""

from __future__ import annotations

import json
import threading
import time
from collections.abc import Iterator
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any

import pytest

from aere.domain.models import CaseStatus, DatasetDocument, ExecutionLimits, ProviderConfig, RunConfig
from aere.services import Services

pytestmark = pytest.mark.anyio

SEEN: list[dict[str, Any]] = []


class _OllamaLike(BaseHTTPRequestHandler):
    def log_message(self, *args: Any) -> None:  # keep test output clean
        pass

    def do_POST(self) -> None:
        body = json.loads(self.rfile.read(int(self.headers["content-length"])))
        SEEN.append({"path": self.path, "body": body, "auth": self.headers.get("authorization")})
        prompt = body["messages"][-1]["content"]
        if "slow" in prompt:
            time.sleep(2.0)
        answer = '{"label": "flaky", "confidence": "low", "reason": "passed on retry"}'
        payload = {
            "id": "chatcmpl-1",
            "object": "chat.completion",
            "created": 0,
            "model": body["model"],
            "system_fingerprint": "fp_ollama",
            "choices": [{"index": 0, "message": {"role": "assistant", "content": answer}, "finish_reason": "stop"}],
            "usage": {"prompt_tokens": 42, "completion_tokens": 17, "total_tokens": 59},
        }
        data = json.dumps(payload).encode()
        self.send_response(200)
        self.send_header("content-type", "application/json")
        self.send_header("content-length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)


@pytest.fixture
def server() -> Iterator[str]:
    SEEN.clear()
    httpd = ThreadingHTTPServer(("127.0.0.1", 0), _OllamaLike)
    httpd.daemon_threads = True
    thread = threading.Thread(target=httpd.serve_forever, daemon=True)
    thread.start()
    yield f"http://127.0.0.1:{httpd.server_address[1]}/v1"
    httpd.shutdown()
    httpd.server_close()


async def test_round_trip_and_timeout_over_a_socket(sqlite_services: Services, server: str) -> None:
    sqlite_services.import_dataset(
        DatasetDocument.model_validate(
            {
                "name": "socket",
                "default_evaluators": [{"name": "label_match", "params": {"labels": ["flaky", "blocked"]}}],
                "cases": [
                    {"id": "fast", "input": "triage this", "expected": {"output": "flaky"}},
                    {"id": "slow", "input": "slow one", "expected": {"output": "flaky"}},
                ],
            }
        ),
        actor="test",
    )
    provider = ProviderConfig(type="openai_compatible", model="qwen2.5:0.5b", base_url=server, temperature=0)
    run = await sqlite_services.runner.run(
        RunConfig(
            dataset="socket",
            provider=provider,
            limits=ExecutionLimits(concurrency=2, timeout_seconds=0.5, max_attempts=1),
        ),
        actor="test",
    )
    results = {r.case_id: r for r in sqlite_services.repo.get_results(run.id)}

    fast = results["fast"]
    assert fast.status == CaseStatus.PASSED
    assert (fast.input_tokens, fast.output_tokens) == (42, 17)
    assert fast.latency_ms is not None and fast.latency_ms > 0

    slow = results["slow"]
    assert slow.status == CaseStatus.ERROR
    assert slow.error is not None and slow.error.kind == "timeout"

    sent = next(s for s in SEEN if s["body"]["messages"][-1]["content"] == "triage this")
    assert sent["path"] == "/v1/chat/completions"
    assert sent["auth"] is None  # no key configured: none sent
    assert sent["body"]["model"] == "qwen2.5:0.5b" and sent["body"]["temperature"] == 0
    assert "seed" in sent["body"]
