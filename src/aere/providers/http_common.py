"""Shared HTTP plumbing: allowlist check, error normalization, client creation."""

from __future__ import annotations

import os

import httpx

from aere.domain.models import ProviderErrorKind
from aere.providers.base import ProviderError, classify_http_status, parse_retry_after
from aere.security.network import BlockedURLError, check_url
from aere.security.redaction import redact_text


def checked_url(url: str | None) -> str:
    if not url:
        raise ProviderError(ProviderErrorKind.CONFIG, "provider needs base_url")
    try:
        return check_url(url)
    except BlockedURLError as exc:
        raise ProviderError(ProviderErrorKind.CONFIG, str(exc)) from exc


def read_secret(env_name: str | None, *, required: bool) -> str | None:
    if not env_name:
        if required:
            raise ProviderError(ProviderErrorKind.CONFIG, "provider needs api_key_env")
        return None
    value = os.environ.get(env_name)
    if not value and required:
        raise ProviderError(ProviderErrorKind.CONFIG, f"environment variable {env_name} is not set")
    return value


def make_client(transport: httpx.AsyncBaseTransport | None = None) -> httpx.AsyncClient:
    # Timeouts are enforced by the runner per attempt; this is a backstop.
    return httpx.AsyncClient(
        follow_redirects=False,
        timeout=httpx.Timeout(600.0),
        transport=transport,
        trust_env=True,
    )


async def post_json(
    client: httpx.AsyncClient, url: str, payload: dict[str, object], headers: dict[str, str]
) -> dict[str, object]:
    try:
        resp = await client.post(url, json=payload, headers=headers)
    except httpx.TimeoutException as exc:
        raise ProviderError(ProviderErrorKind.TIMEOUT, f"request timed out: {type(exc).__name__}") from exc
    except httpx.TransportError as exc:
        raise ProviderError(ProviderErrorKind.NETWORK, f"network error: {type(exc).__name__}: {exc}") from exc

    if resp.status_code >= 300:
        kind = classify_http_status(resp.status_code)
        if 300 <= resp.status_code < 400:
            kind = ProviderErrorKind.BAD_RESPONSE
        body = redact_text(resp.text[:500])
        raise ProviderError(
            kind,
            f"HTTP {resp.status_code}: {body}",
            status_code=resp.status_code,
            retry_after=parse_retry_after(resp.headers.get("retry-after")),
        )
    try:
        data = resp.json()
    except ValueError as exc:
        raise ProviderError(
            ProviderErrorKind.BAD_RESPONSE, "response body is not JSON", status_code=resp.status_code
        ) from exc
    if not isinstance(data, dict):
        raise ProviderError(
            ProviderErrorKind.BAD_RESPONSE, "response JSON is not an object", status_code=resp.status_code
        )
    return data
