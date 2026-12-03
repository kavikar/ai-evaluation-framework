"""Outbound URL policy. Protects the API from being used for SSRF (ADR-0006)."""

from __future__ import annotations

import os
from urllib.parse import urlsplit

DEFAULT_ALLOWED_HOSTS = ("api.openai.com", "generativelanguage.googleapis.com", "localhost", "127.0.0.1")


class BlockedURLError(ValueError):
    pass


def allowed_hosts() -> set[str]:
    raw = os.environ.get("AERE_ALLOWED_HOSTS")
    if raw is None:
        return set(DEFAULT_ALLOWED_HOSTS)
    return {h.strip().lower() for h in raw.split(",") if h.strip()}


def check_url(url: str, hosts: set[str] | None = None) -> str:
    """Raise ``BlockedURLError`` unless ``url`` is http(s) and its host is allowlisted."""
    parts = urlsplit(url)
    if parts.scheme not in ("http", "https"):
        raise BlockedURLError(f"scheme '{parts.scheme}' is not allowed; use http or https")
    if parts.username or parts.password:
        raise BlockedURLError("credentials in URLs are not allowed")
    host = (parts.hostname or "").lower()
    if not host:
        raise BlockedURLError("URL has no host")
    permitted = hosts if hosts is not None else allowed_hosts()
    if "*" not in permitted and host not in permitted:
        raise BlockedURLError(f"host '{host}' is not in AERE_ALLOWED_HOSTS; add it explicitly to allow outbound calls")
    return url
