"""API-key authentication with ordered roles (ADR-0006).

``AERE_API_KEYS`` = comma-separated ``name:role:sha256hex`` entries, e.g.
``ci-bot:runner:5e88...,alice:admin:9f86...``. Generate a digest with ``aere api-key-hash``.
"""

from __future__ import annotations

import hashlib
import hmac
import os
from collections.abc import Callable
from dataclasses import dataclass
from enum import IntEnum

from fastapi import Depends, HTTPException, Request, status
from fastapi.security import APIKeyHeader


class Role(IntEnum):
    VIEWER = 1
    RUNNER = 2
    ADMIN = 3


@dataclass(frozen=True)
class Principal:
    name: str
    role: Role


@dataclass(frozen=True)
class KeyEntry:
    name: str
    role: Role
    digest: str


class AuthConfigError(RuntimeError):
    pass


def hash_key(key: str) -> str:
    return hashlib.sha256(key.encode()).hexdigest()


def parse_keys(raw: str) -> list[KeyEntry]:
    entries = []
    for item in (x.strip() for x in raw.split(",")):
        if not item:
            continue
        try:
            name, role, digest = item.split(":")
            entries.append(KeyEntry(name=name, role=Role[role.upper()], digest=digest.lower()))
        except (ValueError, KeyError) as exc:
            raise AuthConfigError(
                f"invalid AERE_API_KEYS entry for '{item.split(':')[0]}'; expected name:role:sha256hex"
            ) from exc
        if len(entries[-1].digest) != 64:
            raise AuthConfigError(f"key digest for '{name}' must be 64 hex chars (sha256)")
    return entries


@dataclass(frozen=True)
class AuthSettings:
    disabled: bool
    keys: tuple[KeyEntry, ...]

    @classmethod
    def from_env(cls) -> AuthSettings:
        disabled = os.environ.get("AERE_AUTH_DISABLED", "").lower() in ("1", "true", "yes")
        keys = tuple(parse_keys(os.environ.get("AERE_API_KEYS", "")))
        if not disabled and not keys:
            raise AuthConfigError(
                "no API keys configured: set AERE_API_KEYS, or AERE_AUTH_DISABLED=true for local development only"
            )
        return cls(disabled=disabled, keys=keys)


_header = APIKeyHeader(name="X-API-Key", auto_error=False)


def principal(request: Request, key: str | None = Depends(_header)) -> Principal:
    settings: AuthSettings = request.app.state.auth
    if settings.disabled:
        return Principal(name="anonymous-dev", role=Role.ADMIN)
    if not key:
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "missing X-API-Key header")
    digest = hash_key(key)
    match = None
    for entry in settings.keys:  # check all entries: no early exit timing signal
        if hmac.compare_digest(entry.digest, digest):
            match = entry
    if match is None:
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "invalid API key")
    return Principal(name=match.name, role=match.role)


def require(role: Role) -> Callable[[Principal], Principal]:
    def dep(p: Principal = Depends(principal)) -> Principal:  # noqa: B008
        if p.role < role:
            raise HTTPException(status.HTTP_403_FORBIDDEN, f"requires role '{role.name.lower()}'")
        return p

    return dep
