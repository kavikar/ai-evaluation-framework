---
name: improvement-scan
description: Scan this repository for worthwhile improvements, including whether an outside tool or idea fits it, and record them as an evidence-backed backlog in docs/IMPROVEMENTS.md. Use when asked "what can we improve", "is tool X useful here", "find next steps", or before planning the next phase of work.
---
<!-- synced from engineering-hub: skill/improvement-scan v1.1.0; edit the hub copy -->

# improvement-scan

Source of truth: engineering-hub `skills/improvement-scan/SKILL.md`. Copies in other
repositories are written by `scripts/sync.py`; edit the hub copy, never a synced copy.

Produce or refresh `docs/IMPROVEMENTS.md`: a short, ranked backlog of improvements
that each rest on evidence from this repository. The goal is fewer, better items,
not a long list.

## Rules

- **Work on a new branch.** Never commit improvement work to `main`. Use the branch
  the session names; otherwise create `improve/<topic>-<yyyymmdd>`.
- **Read before you suggest.** Every item must cite a file, line, test result or
  doc in this repo as its evidence. No evidence, no item.
- **Verify outside tools first.** For a third-party repo or product, read its own
  README or docs before rating it. A description in a prompt, a list or a blog is
  a claim, not a fact. Record what the tool actually does and its licence.
- **Label every statement**: `verified` (you ran or read it), `assumed` (reasoned,
  not checked), or `proposed` (a recommendation).
- **Respect the repo's own rules.** Read `CLAUDE.md` / `AGENTS.md` first. Public,
  sanitized repos stay sanitized: no real names, hosts, keys or personal data.
- **Do not build while scanning.** The output is a backlog. Implementing an item
  is a separate, approved task.
- **Prefer what exists.** An item that replaces working code needs a measured
  reason, not "tool X can also do it".

## Steps

1. Load context: `CLAUDE.md`, `README.md`, the status/roadmap/TODO file if one
   exists, CI config, and `git log --oneline -20`.
2. Run the cheap checks the repo documents (lint, typecheck, unit tests) and note
   the result. A red check is itself an improvement item.
3. Read the existing `docs/IMPROVEMENTS.md` if present. Close items that are done
   (link the commit), keep open ones, and do not duplicate them.
4. Look for gaps in these areas, in this order:
   1. Broken or unverified claims (docs say done; code or tests say otherwise).
   2. Items already on the roadmap that unblock the most other items.
   3. Reliability: flaky tests, silent defaults, missing error paths.
   4. Security: secrets handling, dependency pinning, exposed ports.
   5. Agent ergonomics: oversized CLAUDE.md, missing skills, missing contracts.
   6. Outside tools or ideas the user asked about.
   7. Cross-project reuse: another of the owner's repos already solves it. Check
      engineering-hub `inventory/projects.yaml` and `inventory/tools.yaml` first
      (a private repo: skip this if it is not available to you).
5. Rate each candidate: **Adopt** (do next), **Prototype** (small measured
   experiment first), **Later** (real but not now), **Reject** (with the reason).
   Effort: S (< 2 h), M (< 1 day), L (more).
6. Write the file in the format below. Keep it under ~150 lines.
7. Commit on the branch with a message that starts `docs(improvements):`.

## Output format

```markdown
# Improvements

Last scan: YYYY-MM-DD · Source: <what prompted the scan>

## Next up
| # | Improvement | Verdict | Effort | Evidence |
|---|---|---|---|---|

## Details
### 1. <title>
- **Problem** (verified/assumed): ...
- **Proposal**: ...
- **How we'll know it worked**: a measurable check
- **Risks / approvals needed**: ...

## Considered and rejected
| Idea | Why not |

## Done
| Item | Commit |
```
