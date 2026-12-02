from __future__ import annotations

import pytest

from aere.security.network import BlockedURLError, check_url
from aere.security.redaction import REDACTED, redact, redact_text


def test_redacts_sensitive_keys_but_keeps_env_var_names() -> None:
    data = {
        "api_key_env": "OPENAI_API_KEY",
        "api_key": "abc",
        "headers": {"Authorization": "Bearer xyz"},
        "nested": [{"password": "p"}],
        "token": None,
    }
    out = redact(data)
    assert out["api_key_env"] == "OPENAI_API_KEY"
    assert out["api_key"] == REDACTED
    assert out["headers"]["Authorization"] == REDACTED
    assert out["nested"][0]["password"] == REDACTED
    assert out["token"] is None
    assert data["api_key"] == "abc"  # input not mutated


@pytest.mark.parametrize(
    "key,redacted",
    [
        ("x-api-key", True),
        ("client_secret", True),
        ("access_token", True),
        ("Set-Cookie", True),
        ("token_usage", False),
        ("max_tokens", False),
        ("secretary", False),
        ("input_tokens", False),
    ],
)
def test_key_matching_is_precise(key: str, redacted: bool) -> None:
    assert (redact({key: "v"})[key] == REDACTED) is redacted


@pytest.mark.parametrize(
    "secret",
    [
        "sk-abcdefghijklmnopqrstuvwxyz123456",
        "sk-ant-api03-abcdefghijklmnopqrst",
        "AKIAABCDEFGHIJKLMNOP",
        "ghp_" + "a" * 36,
        "Bearer abcdefghijklmnop.qrs",
    ],
)
def test_redacts_secrets_in_text(secret: str) -> None:
    assert secret not in redact_text(f"error: invalid key {secret} provided")


def test_allowlist_blocks_unknown_hosts_and_bad_schemes() -> None:
    hosts = {"api.openai.com", "localhost"}
    assert check_url("https://api.openai.com/v1/chat/completions", hosts)
    for bad in (
        "http://169.254.169.254/latest/meta-data",
        "https://evil.example.com",
        "file:///etc/passwd",
        "gopher://localhost",
        "https://user:pw@localhost/x",
        "https:///nohost",
    ):
        with pytest.raises(BlockedURLError):
            check_url(bad, hosts)


def test_allowlist_reads_env(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("AERE_ALLOWED_HOSTS", "internal.ai.test")
    assert check_url("https://internal.ai.test/x")
    with pytest.raises(BlockedURLError):
        check_url("https://api.openai.com/v1")
