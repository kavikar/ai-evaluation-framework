# Dataset format

A dataset is a named list of test cases. Every import creates an **immutable, versioned**
copy identified by a SHA-256 content hash ([ADR-0005](adr/0005-dataset-versioning.md)).
Importing identical content again is a no-op.

## Full document (YAML or JSON)

```yaml
name: payments-assistant          # lowercase, digits, - and _
description: Optional text
default_evaluators: []            # optional; applied when a case lists none
cases:
  - id: guide.create-payment      # unique; letters, digits, . _ : -
    input: How do I create a card payment?
    # or, for multi-turn: messages: [{role: user, content: ...}, {role: assistant, content: ...}, ...]
    context: ["optional reference documents (sent to the provider)"]
    expected:
      output: exact expected answer          # -> exact_match
      facts: ["POST /v2/payments"]           # -> contains_all
      forbidden: ["/v1/charges"]             # -> not_contains
      regex: "pay_test_\\d+"                 # -> regex_match
      json_schema: {type: object}            # -> json_schema
      required_tools: [get_payment_status]   # -> tool_calls
      forbidden_tools: [create_refund]       # -> tool_calls
      should_refuse: true                    # -> refusal
    evaluators:                     # optional explicit list (overrides the defaults above)
      - contains_all
      - {name: tool_calls, params: {ordered: true}}
    tags: [guidance, smoke]
    category: integration_guidance
    severity: high                  # low | medium | high | critical
    review_status: approved         # draft | approved | rejected (rejected cases are skipped)
    provenance: {source: manual, author: alice, reference: TICKET-12}
    metadata: {anything: you like}
```

## Other formats

- **JSON**: the same structure, or a bare list of cases (`--name` required).
- **JSONL**: one case object per line; blank lines and `//` comments ignored.
- **CSV**: columns `id,input` plus optional `expected_output, facts, forbidden, regex,
  required_tools, forbidden_tools, tags, category, severity, review_status`. List columns use
  `|` as separator. CSV cannot express multi-turn cases, context or JSON schemas; use YAML.

## Validation

`aere dataset validate <file-or-name>` checks schema and semantics: duplicate IDs,
unknown evaluators, invalid regexes and JSON schemas, tools both required and forbidden,
cases that cannot fail, near-duplicate inputs (warning), unapproved synthetic cases (warning).
Import refuses datasets with errors.

## Synthetic and generated cases

Set `provenance.source: synthetic` for generated cases. They default to `review_status: draft`
and the validator warns until a person approves them. **AI-generated expected answers are not
ground truth until reviewed.** (Automatic generation itself is Phase 2.)

## Editing

The API offers `PUT /v1/datasets/{name}/cases/{id}` and `DELETE ...` (admin role). Each edit
creates a new version; runs keep pointing at the version they used. With the CLI, edit the
file and import it again.
