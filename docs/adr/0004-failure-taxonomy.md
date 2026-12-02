# ADR-0004: Failure taxonomy

- Status: Accepted
- Date: 2026-12-02

## Context

A release gate must not block a release because the evaluation infrastructure is
down, and must not pass a release because errors were silently ignored.

## Decision

Each case result has a `status` and, when not passed, a `failure_category`:

| status | category | Meaning | Examples |
|---|---|---|---|
| passed | — | All evaluators passed | |
| failed | quality | Response received, at least one evaluator failed | Wrong fact, invalid JSON, forbidden tool call |
| error | application | The system under test misbehaved | Timeout, HTTP 5xx, unparseable response body |
| error | infrastructure | We could not test | DNS/connection failure, HTTP 401/403, rate limit after all retries, missing API key |
| error | evaluator | Our evaluator crashed | Bug in evaluator, invalid evaluator config |
| cancelled | — | Run cancelled before the case finished | |

Decisions on ambiguous cases:

- **Timeouts are application failures.** The SUT did not answer within its
  budget. If the timeout is caused by our network, the infra error rate from other
  cases usually shows it too.
- **401/403 are infrastructure.** They mean our credentials or config are wrong,
  not that the model is worse.
- **429 after retries is infrastructure.** Rate limiting is a capacity problem of
  the test setup.
- **Other 4xx (400, 404, 422) are application failures.** For LLM APIs these are
  most often prompt-dependent (for example, context length exceeded). This is the
  weakest call in the table: a malformed request template is our fault. The error
  `kind` (`bad_request`) and status code are stored, so a reviewer can tell them apart.
- **An unexpected exception from a provider adapter is infrastructure** (`kind:
  internal`). It is a bug on our side, logged with a traceback, and never hidden.

These two rows were added during Phase 1 implementation.

Gate outcomes follow from this: `ERROR` (exit 3) when the infrastructure error
rate exceeds the policy limit, otherwise `PASS` (0) or `FAIL` (1).

## Consequences

The mapping lives in one function (`aere.engine.classification`) and is unit
tested. It is a judgement call; teams can disagree on timeouts, so the policy can
gate on `application_error_rate` separately from `quality_pass_rate`.
