# ADR-0006: API keys with roles, and an outbound host allowlist

- Status: Accepted
- Date: 2026-12-02

## Decision

**Inbound auth.** `AERE_API_KEYS` holds `name:role:sha256hex` entries. Keys are
compared as SHA-256 digests with `hmac.compare_digest`. Roles are ordered
`viewer < runner < admin`:

- viewer: read datasets, runs, reports.
- runner: + import datasets, start/cancel runs, evaluate gates.
- admin: + approve baselines, edit cases.

If no keys are configured the API refuses to start, unless
`AERE_AUTH_DISABLED=true` is set explicitly (local development only). Secure by
default.

**Outbound network (SSRF).** API callers can choose a provider endpoint. Every
outbound provider URL is checked against `AERE_ALLOWED_HOSTS` (comma-separated
hostnames). Requests to hosts not on the list are refused before any connection
is made. Default list: `api.openai.com,localhost,127.0.0.1` (ADR-0008 adds `generativelanguage.googleapis.com`). Only `http` and
`https` schemes are allowed, and redirects are not followed.

**Secrets.** Provider configs reference secrets by environment variable name
(`api_key_env`). Values are never stored in run snapshots. Logs and stored
configs go through `aere.security.redact`.

## Consequences

Static keys are not suitable for a multi-tenant deployment (no rotation UI, no
per-dataset ACLs). The auth dependency is the seam to replace with OIDC.
DNS rebinding is not mitigated by a hostname allowlist alone; see the threat model.
