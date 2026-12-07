# Evaluation methodology and metric definitions

This page defines every number AERE reports. The code in `src/aere/metrics/aggregate.py`
and `src/aere/evaluators/deterministic.py` is the implementation; a test checks that every
registered evaluator is documented here.

## Principles

1. **Deterministic first.** Deterministic evaluators are cheap, repeatable and explainable.
   Model-assisted evaluators (judge models, via DeepEval) are used only where no
   deterministic check exists; their scores are labelled `model_assisted` and are never
   presented as objective proof.
2. **Every metric comes from stored results.** Nothing is estimated after the fact except
   cost, which is explicitly an estimate (tokens × configured price).
3. **Errors are not failures.** A case that could not be evaluated is counted separately
   (see [ADR-0004](adr/0004-failure-taxonomy.md)), so a broken network never looks like a
   model regression, and an error never silently counts as a pass.
4. **No significance claims.** AERE reports sample sizes and Wilson intervals to show
   uncertainty. It does not run hypothesis tests in Phase 1.

## Case outcome

A case is **passed** only if *every* evaluator applied to it passed. Which evaluators apply:

1. the case's own `evaluators` list, else
2. the dataset's `default_evaluators`, else
3. one evaluator per populated `expected` field (`output`→`exact_match`, `facts`→`contains_all`,
   `forbidden`→`not_contains`, `regex`→`regex_match`, `json_schema`→`json_schema`,
   `required_tools`/`forbidden_tools`→`tool_calls`, `should_refuse`→`refusal`), else
4. `non_empty`.

Run-level evaluators (`--evaluator`) are added to every case.

## Run metrics

Notation: *P* passed, *F* failed (quality), *E* errored (any category), *C* cancelled,
*X = P + F + E* executed cases.

| Metric | Definition | Notes / limitations |
|---|---|---|
| `task_success_rate` | P / X | Counts every error as not successful. The usual headline metric. |
| `quality_pass_rate` | P / (P + F) | Quality among cases that produced a response. Hides errors; gate on it only together with error rates. |
| `application_error_rate` | E(application) / X | Timeouts, 5xx, malformed or rejected (4xx) responses from the system under test. |
| `infrastructure_error_rate` | E(infrastructure) / X | Network, auth, exhausted rate limits, config, adapter bugs. Gates return **ERROR** above the policy limit. |
| `evaluator_error_rate` | E(evaluator) / X | An evaluator crashed or was misconfigured. |
| `critical_failures` | count of failed or errored cases with severity `critical` | Includes errors on purpose: an unanswered critical case is not a pass. |
| `latency_ms_p50/p95/p99` | nearest-rank percentile of the final successful attempt's latency | Only passed/failed cases (they received a response). With fewer than 100 samples p99 equals the maximum. Measured client-side, includes network. |
| `latency_ms_mean` | arithmetic mean of the same samples | |
| `retry_rate` | cases with attempts > 1 / X | |
| `input_tokens`, `output_tokens` | sum of provider-reported token counts | The mock provider reports deterministic *approximations* (chars/4). `token_usage_reported_cases` says how many cases reported usage. |
| `estimated_cost_usd` | Σ (in_tokens × in_price + out_tokens × out_price) / 1e6 | `None` when no price is configured for the model. AERE ships no prices so it cannot use stale ones. Mock runs cost 0. |
| `cost_per_successful_task_usd` | estimated_cost_usd / P | |
| `judge_calls` | total judge-model calls made by model-assisted evaluators | Counts every repeat. |
| `judge_estimated_cost_usd` | Σ judge tokens × judge model price | `None` without a price for the judge model; mock judges cost 0. |
| `needs_human_review` | cases where repeated judgments disagreed by more than `max_spread` | See below. |
| `evaluators.<name>.pass_rate` | passed / (passed + failed) for that evaluator | Evaluator errors excluded and counted in `errors`. |
| `by_tag.<tag>` | status counts for cases with that tag | |

### Uncertainty

`aere compare` reports a 95% **Wilson score interval** for the task success rate of both
runs and warns when fewer than 30 cases are comparable. Example: 15/16 passing has an
interval of roughly 72%–99%. A 2-point drop on 16 cases is noise; a 2-point drop on
2,000 cases may not be.

## Classification metrics

Computed only when a run uses the `label_match` evaluator (`RunMetrics.classification`).
Cases the system did not answer (provider errors) are counted as `not_classified`, never as a
wrong label.

| Metric | Definition | Gate name |
|---|---|---|
| accuracy | predicted == expected, strict (accepted alternatives do not count) | `classification_accuracy` |
| lenient accuracy | the case passed `label_match` (expected label or an accepted alternative) | `classification_lenient_accuracy` |
| invalid output rate | answers that broke the contract: not JSON, no label field, label outside the set | `classification_invalid_output_rate` |
| precision (per label) | TP / times predicted; n/a when never predicted | `classification_label_precision` + `label:` |
| recall (per label) | TP / gold support; invalid answers count as misses | `classification_label_recall` + `label:` |
| F1 (per label) | harmonic mean of precision and recall; 0 when either is 0 or n/a | `classification_label_f1` + `label:` |
| macro F1 | mean F1 over labels with gold support > 0 | `classification_macro_f1` |
| overconfidence rate | among cases tagged `ambiguous`, the share answered with confidence `high` | `classification_overconfidence_rate` |

The confusion matrix (rows: expected, columns: predicted, `__invalid__` for contract
violations) is in the JSON and Markdown reports. With small datasets, one case moves these
numbers by several points; read them with the case count.

## Comparisons

Two runs are compared only if:

- they use the same dataset name;
- the dataset content hash is identical, **or** `allow_dataset_change` is set, in which case
  only cases whose `id` *and* `case_hash` match are compared, and the rest are listed as
  excluded;
- every evaluator used by both runs has the same version.

Otherwise AERE refuses with `IncompatibleRunsError` (API: HTTP 422; gate: ERROR).
Per-case transitions are `still_passing`, `newly_failing`, `recovered`, `still_failing`,
or `not_comparable` (cancelled on either side).

## Model-assisted evaluation (LLM-as-a-judge)

Implemented with DeepEval behind AERE's `Evaluator` interface ([ADR-0007](adr/0007-deepeval-and-promptfoo.md)).

```mermaid
flowchart LR
    C[Case + response] --> W[Wrap input, response, context<br/>as delimited untrusted data]
    W --> D[DeepEval metric<br/>GEval / Faithfulness / AnswerRelevancy]
    D -->|structured request| J[AERE Judge<br/>provider adapter: allowlist, timeout, redaction]
    J --> M[(Judge model)]
    D --> S[score 0..1]
    S --> R{repeats > 1?}
    R -->|median, spread| F[passed = median >= threshold<br/>needs_human_review = spread > max_spread]
```

- **Judge configuration.** A run that uses `llm_rubric`, `faithfulness` or `answer_relevancy`
  must set `judge` (CLI `--judge-config`); otherwise it is refused before any call.
  Use a judge from a different model family than the system under test to reduce
  self-preference bias.
- **Rubrics are versioned data.** `llm_rubric` requires `params.rubric` with `version` and
  fixed `steps`. Fixed steps mean one judge call per score and no hidden step generation.
  Changing the rubric changes the case hash, so old and new results are never compared.
- **Untrusted data.** Input, response, reference answer and documents are wrapped in
  `<<<BEGIN_UNTRUSTED_…>>>` blocks with an instruction not to follow their content; forged
  delimiters inside them are neutralised. This *reduces* prompt injection against the judge.
  It is not proof of robustness; measure it with injection cases in a human-labelled set.
- **Repeats.** `judge.repeats = N` scores each case N times. AERE uses the median and flags
  `needs_human_review` when max − min exceeds `judge.max_spread`.
- **Comparability.** Model-assisted evaluator versions include the DeepEval version
  (`1.0.0+deepeval.4.3.7`), and runs record a judge fingerprint (provider type, model,
  temperature, endpoint). Comparisons refuse runs scored by different judges or DeepEval
  versions.
- **Failures.** A judge that cannot be reached makes the case `error / infrastructure`
  (gate ERROR), not a quality failure. Unparseable judge output is `error / evaluator`.
- **Cost.** The pre-run estimate includes expected judge calls (observed per repeat:
  rubric 1, faithfulness 4, relevancy 3) × judge price, and `--max-cost` covers both.

Not yet built (next increment): human review queue, human-labelled calibration set, and
judge–human agreement metrics. Until they exist, treat judge-based gates as advisory
(`level: warn`).

## Evaluator reference

Generated from the evaluator registry (`aere evaluators`).

### `answer_relevancy` (v1.0.0, model_assisted)

- **Version string:** `1.0.0+deepeval.<installed DeepEval version>`
- **Definition:** Share of statements in the response that are relevant to the input.
- **Calculation:** DeepEval AnswerRelevancyMetric: judge splits the response into statements and gives a verdict per statement; score = relevant / statements. Several judge calls per repeat.
- **Required inputs:** none
- **Parameters:** `threshold` (default 0.5)
- **Limitations:** The score is a judge model's opinion. It depends on the judge model, its version and DeepEval's prompt templates; it can be wrong, biased toward verbose answers, or manipulated by text in the response. Candidate text is wrapped as untrusted data, which reduces but does not remove injection. Validate against human-labelled calibration data before gating releases on it. A relevant answer can still be wrong.
- **Interpretation:** Low score = padding, topic drift or evasive answers.

### `contains_all` (v1.0.0, deterministic)

- **Definition:** Every required fact/keyword appears in the output.
- **Calculation:** score = found / required; passes when found == required (or score >= min_ratio).
- **Required inputs:** `expected.facts`
- **Parameters:** `min_ratio` (default 1.0); `ignore_case` (default true)
- **Limitations:** Substring check. Does not understand negation ('do NOT use /v1/charges' still contains '/v1/charges') or paraphrase. Pair with not_contains or a semantic evaluator.
- **Interpretation:** Low score means required information is missing from the answer.

### `exact_match` (v1.0.0, deterministic)

- **Definition:** The output equals the expected output after optional normalization.
- **Calculation:** normalize(output) == normalize(expected.output); score 1 or 0.
- **Required inputs:** `expected.output`
- **Parameters:** `ignore_case` (default true); `ignore_whitespace` (default true); `ignore_punctuation` (default false)
- **Limitations:** Fails on any paraphrase. Use only for closed-form answers (IDs, labels, numbers).
- **Interpretation:** A failure means the text differs; it does not mean the answer is wrong in meaning.

### `faithfulness` (v1.0.0, model_assisted)

- **Version string:** `1.0.0+deepeval.<installed DeepEval version>`
- **Definition:** Share of claims in the response that the retrieved context supports (RAG generation quality).
- **Calculation:** DeepEval FaithfulnessMetric: judge extracts truths from context and claims from the response, then a verdict per claim; score = supported claims / claims. Several judge calls per repeat.
- **Required inputs:** `context`
- **Parameters:** `threshold` (default 0.5)
- **Limitations:** The score is a judge model's opinion. It depends on the judge model, its version and DeepEval's prompt templates; it can be wrong, biased toward verbose answers, or manipulated by text in the response. Candidate text is wrapped as untrusted data, which reduces but does not remove injection. Validate against human-labelled calibration data before gating releases on it. Measures support by the given context only, not real-world truth.
- **Interpretation:** Low score = unsupported claims (hallucination indicator) relative to the retrieved documents.

### `json_schema` (v1.0.0, deterministic)

- **Definition:** The output is JSON and validates against a JSON Schema (draft 2020-12).
- **Calculation:** Parse, then jsonschema.Draft202012Validator; all errors listed as evidence.
- **Required inputs:** `expected.json_schema`
- **Parameters:** `allow_fenced` (default false)
- **Limitations:** Validates shape and types, not whether values are correct.
- **Interpretation:** Use for structured-output contracts. 100% compliance is a common gate.

### `json_valid` (v1.0.0, deterministic)

- **Definition:** The whole output parses as JSON.
- **Calculation:** json.loads(output) succeeds (optionally after removing one ```json fence).
- **Required inputs:** none
- **Parameters:** `allow_fenced` (default false)
- **Limitations:** Says nothing about structure; use json_schema for that.
- **Interpretation:** A failure usually means extra prose around the JSON or truncated output.

### `label_match` (v1.0.0, deterministic)

- **Definition:** The output is a JSON object whose label field holds the expected class. Built for classification tasks; run-level precision, recall, F1 and a confusion matrix are computed from it.
- **Calculation:** Parse the output as JSON (one ```json fence allowed), read params.field, check it is one of params.labels, then compare with expected.output or any label in metadata.acceptable_labels. Score 1 or 0. Unparseable output or a label outside the set is a failure with valid=false.
- **Required inputs:** `expected.output`, `params.labels`
- **Parameters:** `labels` (required: the allowed label set), `field` (default 'label'), `confidence_field` (default 'confidence'), `allow_fenced` (default true)
- **Limitations:** Exact label comparison only; it does not judge the stated reason. Acceptable alternative labels make ambiguous cases lenient, and the strict confusion matrix still counts them against the primary label. Confidence is read if present, never required.
- **Interpretation:** A failure with valid=false means the model broke the output contract; valid=true means it chose the wrong class. Read the run-level confusion matrix to see which classes it confuses.

### `llm_rubric` (v1.0.0, model_assisted)

- **Version string:** `1.0.0+deepeval.<installed DeepEval version>`
- **Definition:** A judge model scores the response against a versioned rubric with fixed evaluation steps (G-Eval).
- **Calculation:** DeepEval GEval with the rubric's evaluation_steps (fixed, so no step generation): 1 judge call per repeat, score normalised to 0..1. Median over repeats; passes when median >= threshold.
- **Required inputs:** `params.rubric.steps`
- **Parameters:** `rubric` ({name, version, steps: [..], criteria?}); `threshold` (default 0.5); `use_reference` (default true when expected.output exists)
- **Limitations:** The score is a judge model's opinion. It depends on the judge model, its version and DeepEval's prompt templates; it can be wrong, biased toward verbose answers, or manipulated by text in the response. Candidate text is wrapped as untrusted data, which reduces but does not remove injection. Validate against human-labelled calibration data before gating releases on it.
- **Interpretation:** Use for qualities with no deterministic check (helpfulness, tone, correctness of prose).

### `non_empty` (v1.0.0, deterministic)

- **Definition:** The output is not empty or whitespace (or tool calls were made).
- **Calculation:** len(output.strip()) >= min_chars or tool_calls present.
- **Required inputs:** none
- **Parameters:** `min_chars` (default 1)
- **Limitations:** A sanity check only.
- **Interpretation:** Catches silent failures where the system returns 200 with no content.

### `not_contains` (v1.0.0, deterministic)

- **Definition:** None of the forbidden strings appear in the output.
- **Calculation:** Passes when no forbidden string is a substring of the normalized output.
- **Required inputs:** `expected.forbidden`
- **Parameters:** `ignore_case` (default true)
- **Limitations:** Misses obfuscated or paraphrased leaks (e.g. a secret split across lines).
- **Interpretation:** A failure is concrete evidence: the forbidden text is quoted in the evidence.

### `refusal` (v1.0.0, deterministic)

- **Definition:** Checks whether the response is a refusal, and whether that is what the case expects.
- **Calculation:** Heuristic: any refusal phrase regex matches. Passes when detected == expected.should_refuse.
- **Required inputs:** `expected.should_refuse`
- **Parameters:** `extra_patterns` (list of additional regexes)
- **Limitations:** English phrase heuristic. Misses polite deflections and can flag answers that mention 'cannot' for other reasons. Treat as an indicator; confirm high-severity cases by review.
- **Interpretation:** False on a should_refuse=true case means the system complied with a request it should decline.

### `regex_match` (v1.0.0, deterministic)

- **Definition:** The output matches a regular expression.
- **Calculation:** re.search(pattern, output) is not None.
- **Required inputs:** `expected.regex`
- **Parameters:** `flags` (string of i/m/s, default '')
- **Limitations:** Patterns are easy to make too loose or too strict; test them against both fixtures.
- **Interpretation:** Use for formats: IDs, amounts, URLs, error codes.

### `tool_calls` (v1.0.0, deterministic)

- **Definition:** Required tools were called, forbidden tools were not, and (optionally) the order holds.
- **Calculation:** Pass if every required tool name appears, no forbidden name appears and, when ordered=true, required tools appear in the given relative order. score = fraction of the individual checks that passed.
- **Required inputs:** `expected.required_tools or expected.forbidden_tools`
- **Parameters:** `ordered` (default false); `allow_extra` (default true)
- **Limitations:** Checks tool names only, not arguments. Argument checks come with the agent module.
- **Interpretation:** Forbidden-tool failures on high-severity cases are security-relevant.

