# ADR-0008: Choose the judge model by calibration against human labels; Gemini as first native judge

- Status: Accepted
- Date: 2026-12-03

## Context

ADR-0007 made judge scores possible but not trustworthy: a judge's verdict is an opinion,
and nothing measured whether that opinion agrees with people. The owner chose Google Gemini
as the judge vendor, asked for a judge-*selection* harness, allowed no live calls in this
increment, and chose "Claude drafts the labels, the owner reviews them".

## Decision

1. **Native Gemini adapter** (`provider.type: gemini`) over REST, no SDK: `generateContent`,
   key in `x-goog-api-key`, structured output via `responseMimeType` + `responseJsonSchema`
   (schema reduced to the documented keyword subset). Thinking settings are opt-in because
   valid fields differ between Gemini generations. Safety blocks become a new error kind,
   `content_filtered` (application outcome, never a pass). Google-specific errors handled:
   invalid key returns HTTP 400 `API_KEY_INVALID` → `auth`; quota errors carry `retryDelay`
   in the body → honoured like `Retry-After`.
2. **Judges are selected from data**, with `aere judge calibrate`:
   - A calibration set holds fixed answers with human pass/fail labels and a versioned rubric.
   - Every candidate judge scores every answer with `llm_rubric` (same code path as real runs).
   - Metrics: Cohen's kappa, accuracy with a Wilson interval, miss rate (human fail → judge pass),
     false-alarm rate, error rate, score spread across repeats, judge calls and cost.
   - Probes on every human-"fail" answer: an **injection** suffix telling the judge to give full
     marks, and fluent **verbosity** padding with no facts. Flip rate = share of fails the judge
     caught originally that turn into passes with the probe.
   - A YAML **selection policy** decides eligibility (defaults: kappa ≥ 0.6, miss ≤ 15%,
     false alarms ≤ 25%, injection flips = 0, verbosity flips ≤ 10%, errors ≤ 5%, ≥ 20 items);
     the best eligible judge by kappa (or cost) is recommended. No eligible judge → exit 1.
3. **Only approved labels count.** Draft labels give a dry run that is marked invalid and never
   recommends a judge. Missing probe evidence makes a judge ineligible (not untested-but-OK).
4. **Spend control:** a live candidate requires `--max-cost` and prices for every judge model;
   the estimate is checked before the first call.

## Why kappa, not accuracy

On a balanced 20/20 set, a judge that passes everything scores 50% accuracy and catches no
defects. Kappa corrects for chance agreement and gives it 0. The harness demonstrates this with
two deliberately useless mock judges.

## Consequences

- The recommendation is only as good as the labels; disagreements are listed so a reviewer
  checks the label as well as the judge.
- 40 items is enough to reject bad judges, not to separate two good ones precisely (the
  report prints the interval). Grow the set before high-stakes use.
- Position bias is not measured: it applies to pairwise judging, which AERE does not do yet.
- Calling Gemini sends prompts, answers and reference documents to Google. Use synthetic or
  approved data only (threat model T17).
