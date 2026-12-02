# ADR-0001: Build AERE as a standalone platform in this repository

- Status: Accepted
- Date: 2026-12-02

## Context

The specification assumes an existing "Unified QA Platform (PLATE)" with auth,
storage, a frontend and GitLab CI that AERE must integrate into. Discovery found
that this repository contained only an empty README, and no PLATE repository was
available to the session. The owner chose to build greenfield here.

## Decision

Build AERE as a self-contained Python package with its own CLI, REST API,
storage and auth. Keep integration seams explicit so a host platform can adopt it:

- Auth is a single FastAPI dependency (`aere.api.auth`). A host platform replaces
  it with its own identity provider without touching routes.
- Storage goes through `aere.storage.repository.Repository`.
- The REST API is the contract for any future UI (PLATE or a new dashboard).

## Consequences

- Rules about "do not rewrite existing components" have nothing to apply to yet.
- Auth is basic (static API keys with roles). It is a seam, not an enterprise
  identity solution.
- CI is GitHub Actions first (the repo is on GitHub); a GitLab CI example is
  provided but not executed by this project.
