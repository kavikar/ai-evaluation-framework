# Improvements

Last scan: 2026-12-07 · Source: review of a 13-tool "personal AI ecosystem" prompt
against this repo. Process: `.claude/skills/improvement-scan/SKILL.md`.

## Next up
| # | Improvement | Verdict | Effort | Evidence |
|---|---|---|---|---|
| 1 | Verify the Ollama path for real and add an example config | Adopt — script ready, live run pending | S | `IMPLEMENTATION_STATUS.md` §5 marks Ollama ✅, but `tests/test_live.py` is opt-in and "was not run" |
| 2 | Failure-triage dataset: grade an LLM that sorts E2E failures into failed / blocked / flaky | Built (mock-verified) | M | play-left `CLAUDE.md` "Blocked ≠ failed" rule; §6 synthetic-generation workflow exists here |
| 3 | Local judge calibration: compare an Ollama judge against the mock-judge fixtures | Later | M | §8 calibration set ⬜; depends on #1 |
| 4 | MCP testing (§9) via a real MCP server, not a filesystem bridge | Later | L | §9 ⬜ |

## Details

### 1. Verify the Ollama path
- **Problem** (verified): the status table says Ollama works through `/v1`. The only
  test against a real server, `tests/test_live.py`, is opt-in and not run. So the
  claim is reasoned, not tested.
- **Proposal**: on a machine with Ollama, run
  `AERE_LIVE_BASE_URL=http://localhost:11434/v1 pytest tests/test_live.py` with a small
  model. Record the model, version and result in `IMPLEMENTATION_STATUS.md`. Add
  `examples/ollama.example.yaml`.
- **How we'll know**: the live test passes and the status row cites that run.
- **Risks / approvals**: needs the owner's machine. This cloud container has no GPU.
  A CPU run with a ~1B model is enough to prove the adapter.

### 2. Failure-triage dataset (cross-project)
- **Problem** (assumed): play-left and shuriken both separate a real defect from an
  environment problem by hand. That rule is a perfect LLM evaluation target: clear
  labels, costly mistakes.
- **Proposal**: `examples/failure-triage/` with ~30 synthetic Playwright failure
  records (error text, step, HTTP status) labelled `failed`, `blocked` or `flaky`.
  Use deterministic evaluators (exact label, required reason fields) and a gate:
  "blocked mislabelled as failed" must be 0.
- **How we'll know**: the mock provider passes the gate. A deliberately bad script
  fails it with exit code 1.
- **Risks**: synthetic data only. No real employer logs.

## Considered and rejected
| Idea | Why not |
|---|---|
| openai/mcpfs as the MCP test harness | OpenAI calls it a developer demo (Dec 2026). It mounts MCP servers read-only as files. Fine to try; not a base for §9 |
| n8n to schedule evaluations | `scheduled-eval.yml` already does this with no extra service. n8n's licence is source-available, not OSI |
| A vector database for RAG metrics | No demonstrated need. The retrieval metrics in §7 work on returned contexts |

## Done
| Item | Commit |
|---|---|
| #2 failure-triage example, `label_match`, classification metrics | this branch |
| #1 part: `scripts/verify-ollama.sh`, socket-level adapter test, `docs/VERIFICATION.md` | this branch |
