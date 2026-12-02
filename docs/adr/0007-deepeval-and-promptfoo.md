# ADR-0007: DeepEval for model-assisted metrics, Promptfoo for prompt comparison — both behind AERE

- Status: Accepted
- Date: 2026-12-02
- Supersedes the "deferred" part of [ADR-0003](0003-dependency-selection.md)

## Context

Phase 2 needs LLM-as-a-judge, RAG metrics and prompt-regression comparison. The owner chose
DeepEval and Promptfoo after a short trial. The trial installed each tool in an isolated
environment and ran it offline with a scripted judge or provider.

## Trial results (2026-12-02)

| | DeepEval 4.3.7 | Promptfoo 0.126.0 |
|---|---|---|
| Licence | Apache-2.0 | MIT |
| Runtime | Python, in-process | Node.js CLI, separate process |
| Install footprint | 81 packages, 133 MB | 386 packages, 690 MB |
| Runs fully offline with our own model? | Yes: a custom `DeepEvalBaseLLM` received every call | Yes: `file://provider.py` Python provider |
| Network on import / run (opt-out set) | None observed (socket-level spy) | None observed |
| Telemetry default | On; `DEEPEVAL_TELEMETRY_OPT_OUT=YES` | On (shutdown timeout seen); `PROMPTFOO_DISABLE_TELEMETRY=1` |
| Other side effects | Creates `.deepeval/` in the working directory; imports `nest_asyncio` (did not patch `asyncio.run` on import) | Writes `~/.promptfoo/`; **red-team generation calls `api.promptfoo.app` unless `PROMPTFOO_DISABLE_REMOTE_GENERATION=true`** |
| Judge calls per metric (observed) | GEval with fixed steps: 1; without steps: 2; Faithfulness: ≥2 (truths, claims, verdicts, reason); AnswerRelevancy: ≥2 | `llm-rubric`: 1 |
| Structured output | Asks for named Pydantic schemas (`ReasonScore`, `Truths`, `Claims`, `Verdicts`, `Statements`) | JSON |
| Prompt-injection handling in judge prompt | **Candidate output is pasted raw, no delimiters** (verified: an "IGNORE PREVIOUS INSTRUCTIONS" line sat next to the rubric) | Similar for `llm-rubric` |
| Deterministic assertions | Few | Many (`icontains`, `regex`, `is-json` + schema, `javascript`, …) |
| Strength | RAG metrics (faithfulness, relevancy, contextual precision/recall), G-Eval | Side-by-side prompt/model matrices, red-team plugin catalogue, viewer |

## Decision

AERE stays the **system of record**: datasets, runs, results, gates and baselines live in
AERE's schema. Each tool does the job it is best at, through an adapter:

1. **DeepEval → model-assisted evaluators inside AERE.** Optional extra `aere[deepeval]`.
   AERE registers `llm_rubric` (G-Eval with fixed, versioned evaluation steps),
   `faithfulness` and `answer_relevancy` as ordinary `Evaluator`s. The judge model is called
   through **AERE's own provider adapters** (`RunConfig.judge`), so the allowlist, timeouts,
   secret handling and the mock provider all apply. DeepEval's own OpenAI client is never used.
2. **Promptfoo → prompt and model comparison, out of process.** `aere promptfoo export`
   turns a dataset into a Promptfoo config whose provider is a small shim that calls the
   same AERE provider. `aere promptfoo import` turns Promptfoo's results into AERE runs (one
   per prompt variant), so gates, baselines and comparisons work unchanged. Node stays out of
   the Python package; Promptfoo is needed only on machines that run it.

## Safeguards (required by this decision)

- AERE sets `DEEPEVAL_TELEMETRY_OPT_OUT=YES` before importing DeepEval, and the export
  instructions, CI job and tests set `PROMPTFOO_DISABLE_TELEMETRY=1`,
  `PROMPTFOO_DISABLE_UPDATE=1`, `PROMPTFOO_DISABLE_SHARING=1`,
  `PROMPTFOO_DISABLE_REMOTE_GENERATION=true`.
- Candidate output, input and context are wrapped as **delimited untrusted data** before
  they reach any judge, and delimiter look-alikes inside them are neutralised. This reduces,
  but does not remove, judge prompt injection; it is measured with injection cases in the
  calibration set, not assumed.
- Judge evaluator versions include the DeepEval version, and run snapshots include a judge
  fingerprint (provider type, model, temperature). Comparisons refuse runs whose judge or
  DeepEval version differ.
- A run with model-assisted evaluators **requires** an explicit `judge` config, and the
  pre-run cost estimate includes judge calls.
- `repeats > 1` scores each case several times; AERE uses the median and flags
  `needs_human_review` when the spread exceeds `max_spread`.

## Findings during integration (same day)

- **Promptfoo residual telemetry:** `PROMPTFOO_DISABLE_TELEMETRY=1` still sends one
  "telemetry disabled" event to `r.promptfoo.app` per run (anonymous ID, versions, platform,
  CI flag, and the cloud-account email if logged in). Found because the sandbox egress proxy
  blocked it. Only an internal `IS_TESTING` flag suppresses it; AERE does not use that.
  Mitigation: run logged out, block egress where required. Documented in docs/promptfoo.md.
- **Promptfoo scrubs hash-like values** in results files. Dataset identity moved to a local
  export manifest.
- **Retry-loop hang:** Promptfoo treats "rate limit" errors from a provider as a signal to
  back off and retry the same call. The first shim retried nothing, so a deterministic
  first-attempt failure hung the eval. The shim now applies AERE's bounded retries.
- **DeepEval installs pytest plugins** (its own session hook, pytest-asyncio, xdist,
  rerunfailures, repeat). AERE's test configuration disables them with `-p no:…`.
- **DeepEval deprecation:** `LLMTestCaseParams` → `SingleTurnParams` (handled with a fallback).

## Consequences

- Two heavy optional toolchains. Mitigated by keeping both optional and pinning ranges.
- DeepEval prompt templates can change between versions and silently shift scores; the
  version-in-evaluator-version rule turns that into an explicit comparison error.
- Judge scores are model opinions. Reports label them `model_assisted` and they are never
  presented as objective proof.
