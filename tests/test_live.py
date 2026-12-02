"""Opt-in test against a real OpenAI-compatible endpoint. Costs money on paid providers.

Run with:
    AERE_RUN_LIVE_TESTS=1 AERE_LIVE_MODEL=<model> OPENAI_API_KEY=... pytest -m live
Optional: AERE_LIVE_BASE_URL (e.g. http://localhost:11434/v1 for Ollama; then no key is needed).
"""

from __future__ import annotations

import os

import pytest

from aere.domain.models import CaseStatus, ExecutionLimits, ProviderConfig, RunConfig
from aere.services import Services

pytestmark = [
    pytest.mark.live,
    pytest.mark.anyio,
    pytest.mark.skipif(os.environ.get("AERE_RUN_LIVE_TESTS") != "1", reason="live tests are opt-in"),
]


async def test_live_openai_compatible_round_trip(sqlite_services: Services) -> None:
    model = os.environ.get("AERE_LIVE_MODEL")
    if not model:
        pytest.skip("set AERE_LIVE_MODEL")
    base_url = os.environ.get("AERE_LIVE_BASE_URL")
    sqlite_services.import_dataset(
        __import__("aere.domain.models", fromlist=["DatasetDocument"]).DatasetDocument.model_validate(
            {
                "name": "live-smoke",
                "cases": [
                    {
                        "id": "json",
                        "input": 'Reply with exactly this JSON and nothing else: {"ok": true}',
                        "expected": {"json_schema": {"type": "object", "required": ["ok"]}},
                        "evaluators": [{"name": "json_schema", "params": {"allow_fenced": True}}],
                    },
                    {
                        "id": "fact",
                        "input": "What is 2 + 2? Answer with the number only.",
                        "expected": {"facts": ["4"]},
                    },
                ],
            }
        ),
        actor="live-test",
    )
    provider = ProviderConfig(
        type="openai_compatible",
        model=model,
        base_url=base_url,
        api_key_env=None if base_url else "OPENAI_API_KEY",
        temperature=0,
        max_tokens=50,
    )
    run = await sqlite_services.runner.run(
        RunConfig(dataset="live-smoke", provider=provider, limits=ExecutionLimits(concurrency=1, max_attempts=2)),
        actor="live-test",
    )
    results = sqlite_services.repo.get_results(run.id)
    # The provider must answer; quality is reported, not asserted (models differ).
    assert all(r.status in (CaseStatus.PASSED, CaseStatus.FAILED) for r in results), [r.error for r in results]
    assert all(r.latency_ms and r.latency_ms > 0 for r in results)
    if not base_url:
        assert all(r.input_tokens for r in results), "OpenAI should report token usage"
