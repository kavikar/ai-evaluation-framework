# ADR-0005: Immutable, content-addressed dataset versions

- Status: Accepted
- Date: 2026-12-02

## Decision

- A dataset has many versions. A version is a frozen list of cases plus a
  SHA-256 `content_hash` over canonical JSON (sorted keys, no whitespace).
- Importing identical content does not create a new version; it returns the
  existing one.
- Editing a case (API/CLI) creates a new version (copy-on-write). Old runs keep
  pointing at the version they used.
- Each case also has its own `case_hash`. Comparisons can match cases across
  versions only when both `id` and `case_hash` match.
- Cases carry `review_status` (`draft`, `approved`, `rejected`) and
  `provenance` (`source`, `author`, `created_at`, optional `generator`).
  Cases with `provenance.source == "synthetic"` are imported as `draft` and the
  validator warns if a run uses unapproved synthetic expectations.

## Consequences

Storage grows with each edit (full copy per version). Acceptable for datasets of
thousands of cases; revisit with structural sharing if datasets reach millions.
