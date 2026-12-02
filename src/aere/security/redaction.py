"""Remove secrets from data before it is logged or stored."""

from __future__ import annotations

import re
from typing import Any

# Keys whose values are always replaced. Matched against the whole key or its last
# segment, so "x-api-key" and "client_secret" match but "token_usage" does not.
_SENSITIVE_KEY = re.compile(
    r"^(?:.*[_\-])?(api[_\-]?key|authorization|password|passwd|secret|token|cookie|set-cookie|"
    r"credentials?|private[_\-]?key)$",
    re.IGNORECASE,
)
# Keys that *name* a secret (e.g. api_key_env: OPENAI_API_KEY) are safe to keep.
_SAFE_SUFFIX = ("_env", "_env_var")

# Common credential shapes inside free text.
_TEXT_PATTERNS = [
    re.compile(r"sk-[A-Za-z0-9_\-]{16,}"),  # OpenAI-style keys
    re.compile(r"sk-ant-[A-Za-z0-9_\-]{16,}"),  # Anthropic-style keys
    re.compile(r"AKIA[0-9A-Z]{16}"),  # AWS access key id
    re.compile(r"gh[pousr]_[A-Za-z0-9]{30,}"),  # GitHub tokens
    re.compile(r"(?i)bearer\s+[A-Za-z0-9._\-]{12,}"),
]

REDACTED = "[REDACTED]"


def redact_text(text: str) -> str:
    for pattern in _TEXT_PATTERNS:
        text = pattern.sub(REDACTED, text)
    return text


def redact(value: Any) -> Any:
    """Return a deep copy of ``value`` with secrets replaced."""
    if isinstance(value, dict):
        out: dict[Any, Any] = {}
        for k, v in value.items():
            key = str(k)
            if _SENSITIVE_KEY.match(key) and not key.lower().endswith(_SAFE_SUFFIX):
                out[k] = REDACTED if v not in (None, "") else v
            else:
                out[k] = redact(v)
        return out
    if isinstance(value, list):
        return [redact(v) for v in value]
    if isinstance(value, str):
        return redact_text(value)
    return value
