# Roadmap and backlog

Status of each item is tracked in [IMPLEMENTATION_STATUS.md](../IMPLEMENTATION_STATUS.md).
Order reflects dependencies, not calendar dates.

## Phase 2 — AI quality evaluation
- ✅ Trial of DeepEval and Promptfoo; roles decided in ADR-0007.
- ✅ LLM-as-a-judge via DeepEval: versioned rubrics, structured output, untrusted-data wrapping, repeats with disagreement flag, judge fingerprint.
- ✅ RAG generation metrics: faithfulness, answer relevancy (judge-based, labelled as such).
- ✅ Promptfoo bridge for prompt-variant comparison.
- ⬜ Human review queue (cases flagged `needs_human_review`, low-confidence and high-severity failures) with labels stored in AERE.
- ✅ Judge selection harness: calibration set format, draft labels + interactive review, Cohen's kappa, miss/false-alarm rates, injection and verbosity probes, selection policy, spend cap (ADR-0008).
- ✅ Native Gemini adapter.
- ⬜ Owner-approved labels and a first live calibration run (Gemini).
- ⬜ Grow the calibration set to ~100+ items; per-tag breakdown (security, refusal, borderline).
- ⬜ Pairwise comparison with position swap.
- ⬜ Deterministic retrieval metrics: precision/recall@k (needs labelled doc IDs), citation grounding.
- ⬜ Semantic similarity evaluator (local embedding model).
- ⬜ Repeated-run stability of the system under test (`--repeats N`), bootstrap intervals.
- ⬜ Promptfoo red-team generation with remote generation disabled, imported as draft (unreviewed) cases.

## Phase 3 — MCP and agent reliability
- MCP client harness (stdio + Streamable HTTP) using the official Python SDK; contract tests for initialize, tools/list, schema validity, invalid-arg handling, timeouts, concurrency.
- Mock MCP server fixture; recorded interaction replay.
- Agent trace model (observable events only); tool sequencing constraints; step/token budgets.

## Phase 4 — Security and generated code
- Adversarial datasets mapped to OWASP LLM Top 10 categories; canary secrets.
- Sandbox: rootless container, `--network none`, read-only FS, cgroup CPU/mem limits, seccomp, timeout. Python, TypeScript, Java validators.
- Security findings model with severity, reproducibility, evidence; release-blocking policy.

## Phase 5 — Operational reliability
- Load profiles (sustained, burst) with hard cost and request caps; never auto-run against live providers.
- Fault injection via mock provider (already partially present: latency, error rate, 429).
- OpenTelemetry traces/metrics; Prometheus exporter.
- GitLab CI template verified on a real GitLab runner.

## Phase 6 — Product integration
- Dashboard (frontend choice deferred by owner decision).
- Reference payments developer assistant (synthetic) with RAG docs + MCP tools; good and regressed configurations.

## Phase 7 — Hardening
- External security review, dependency audit (`pip-audit` in CI), accessibility review, load test of the API itself.

## Known technical debt (from Phase 1)
- In-process run execution (ADR-0002).
- Static API keys (ADR-0006).
- Full-copy dataset versions (ADR-0005).
