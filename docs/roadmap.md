# Roadmap and backlog

Status of each item is tracked in [IMPLEMENTATION_STATUS.md](../IMPLEMENTATION_STATUS.md).
Order reflects dependencies, not calendar dates.

## Phase 2 — AI quality evaluation
- Choose one of DeepEval / Ragas / Promptfoo after a spike (ADR-0003); wrap behind `Evaluator`.
- Semantic similarity evaluator (local embedding model, opt-in dependency group).
- LLM-as-a-judge: versioned rubric files, structured score schema, candidate wrapped as untrusted data, position-swap for pairwise, N repeated judgments, escalation to human queue when judges disagree.
- Human review queue + calibration dataset; agreement metrics (Cohen's kappa), FP/FN rates.
- RAG evaluators: retrieval precision/recall@k (deterministic, needs labelled doc IDs), citation grounding, faithfulness (judge-based, labelled as such).
- Repeated-run stability (`--repeats N`), bootstrap confidence intervals for pass-rate deltas.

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
