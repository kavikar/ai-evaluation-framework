"""Model-assisted evaluators backed by DeepEval (ADR-0007). Optional: ``pip install 'aere[deepeval]'``.

The judge model is always AERE's ``Judge`` (AERE provider adapters). DeepEval is used for its
metric logic and prompt templates only. Scores are model opinions, not objective proof.
"""

from __future__ import annotations

import importlib.metadata
import json
import os
import re
import statistics
from typing import Any, ClassVar

from aere.domain.models import EvaluatorResult
from aere.evaluators.base import EvalContext, Evaluator, EvaluatorConfigError, EvaluatorInfo
from aere.judges.judge import Judge
from aere.judges.untrusted import wrap
from aere.providers.base import ProviderError

# Must be set before DeepEval is imported anywhere in the process.
os.environ.setdefault("DEEPEVAL_TELEMETRY_OPT_OUT", "YES")
os.environ.setdefault("DEEPEVAL_UPDATE_WARNING_OPT_IN", "NO")


def deepeval_version() -> str | None:
    try:
        return importlib.metadata.version("deepeval")
    except importlib.metadata.PackageNotFoundError:
        return None


_VERSION_SUFFIX = f"+deepeval.{deepeval_version() or 'missing'}"


def _require_deepeval() -> Any:
    try:
        import deepeval  # noqa: F401
        from deepeval import metrics, test_case
        from deepeval.models import DeepEvalBaseLLM
    except ImportError as exc:
        raise EvaluatorConfigError("model-assisted evaluators need DeepEval: pip install 'aere[deepeval]'") from exc
    return metrics, test_case, DeepEvalBaseLLM


def _first_json(text: str) -> str:
    """Judges sometimes wrap JSON in prose or code fences; take the first JSON object."""
    fenced = re.search(r"```(?:json)?\s*(\{.*\})\s*```", text, re.DOTALL)
    if fenced:
        return fenced.group(1)
    start = text.find("{")
    return text[start:] if start >= 0 else text


def make_llm(judge: Judge) -> Any:
    """Adapt AERE's ``Judge`` to DeepEval's model interface."""
    _, _, base = _require_deepeval()

    class AEREJudgeLLM(base):  # type: ignore[misc, valid-type]
        def __init__(self) -> None:  # DeepEvalBaseLLM.__init__ would try to load a model
            self.model = None

        def load_model(self) -> Any:
            return None

        def get_model_name(self) -> str:
            return f"aere-judge:{judge.fingerprint}"

        def generate(self, prompt: str, schema: Any = None) -> Any:
            raise RuntimeError("AERE runs DeepEval metrics in async mode only")

        async def a_generate(self, prompt: str, schema: Any = None) -> Any:
            if schema is None:
                return await judge.complete(prompt)
            text = await judge.complete(prompt, schema.__name__, schema.model_json_schema())
            return schema.model_validate_json(_first_json(text))

    return AEREJudgeLLM()


class ModelAssistedEvaluator(Evaluator):
    requires_judge: ClassVar[bool] = True
    default_threshold: ClassVar[float] = 0.5

    def check(self, ctx: EvalContext) -> tuple[bool, float, str, dict[str, Any]]:
        raise EvaluatorConfigError("model-assisted evaluators run asynchronously through the runner")

    def build_metric(self, ctx: EvalContext, llm: Any, metrics: Any, threshold: float) -> Any:
        raise NotImplementedError

    def build_case(self, ctx: EvalContext, test_case: Any) -> Any:
        c = ctx.case
        user_text = "\n".join(f"{m.role}: {m.content}" for m in c.as_messages())
        return test_case.LLMTestCase(
            input=wrap("input", user_text),
            actual_output=wrap("candidate_response", ctx.response.output),
            expected_output=wrap("reference_answer", c.expected.output) if c.expected.output else None,
            retrieval_context=[wrap(f"document_{i + 1}", d) for i, d in enumerate(c.context)] or None,
        )

    def validate_case(self, ctx: EvalContext) -> None:
        """Raise ``EvaluatorConfigError`` when the case lacks required inputs."""

    async def aevaluate(self, ctx: EvalContext) -> EvaluatorResult:
        if ctx.judge is None:
            return self._error("no judge configured for this run (RunConfig.judge)")
        try:
            metrics, test_case, _ = _require_deepeval()
            self.validate_case(ctx)
            threshold = float(ctx.params.get("threshold", self.default_threshold))
            llm = make_llm(ctx.judge)
            tc = self.build_case(ctx, test_case)
        except EvaluatorConfigError as exc:
            return self._error(f"configuration error: {exc}")

        scores: list[float] = []
        reasons: list[str] = []
        repeats = ctx.judge.config.repeats
        try:
            for _ in range(repeats):
                metric = self.build_metric(ctx, llm, metrics, threshold)
                await metric.a_measure(tc, _show_indicator=False)
                if metric.score is None:
                    raise ValueError("judge returned no score")
                scores.append(float(metric.score))
                reasons.append(str(metric.reason or ""))
        except ProviderError as exc:
            return self._error(f"judge unavailable: {exc.kind.value}: {exc.message}", category="infrastructure")
        except Exception as exc:  # noqa: BLE001 - DeepEval/judge parsing failure, recorded not hidden
            return self._error(f"{type(exc).__name__}: {str(exc)[:300]}")

        score = statistics.median(scores)
        spread = max(scores) - min(scores)
        needs_review = repeats > 1 and spread > ctx.judge.config.max_spread
        passed = score >= threshold
        evidence: dict[str, Any] = {
            "scores": scores,
            "median": score,
            "spread": spread,
            "threshold": threshold,
            "needs_human_review": needs_review,
            "judge": ctx.judge.fingerprint,
            "judge_reasons": reasons,
            "deepeval_version": deepeval_version(),
            **ctx.judge.usage.as_dict(),
        }
        rubric = ctx.params.get("rubric")
        if isinstance(rubric, dict):
            evidence["rubric"] = {"name": rubric.get("name"), "version": rubric.get("version")}
        reason = f"judge score {score:.2f} (threshold {threshold})"
        if needs_review:
            reason += f"; judges disagree (spread {spread:.2f}) - needs human review"
        return EvaluatorResult(
            evaluator=self.info.name,
            evaluator_version=self.info.version,
            passed=passed,
            score=score,
            reason=reason,
            evidence=json.loads(json.dumps(evidence, default=str)),
        )


_COMMON_LIMITS = (
    "The score is a judge model's opinion. It depends on the judge model, its version and DeepEval's prompt "
    "templates; it can be wrong, biased toward verbose answers, or manipulated by text in the response. "
    "Candidate text is wrapped as untrusted data, which reduces but does not remove injection. Validate "
    "against human-labelled calibration data before gating releases on it."
)


class LLMRubric(ModelAssistedEvaluator):
    info = EvaluatorInfo(
        name="llm_rubric",
        version="1.0.0" + _VERSION_SUFFIX,
        kind="model_assisted",
        definition="A judge model scores the response against a versioned rubric with fixed evaluation steps (G-Eval).",
        calculation=(
            "DeepEval GEval with the rubric's evaluation_steps (fixed, so no step generation): 1 judge call per "
            "repeat, score normalised to 0..1. Median over repeats; passes when median >= threshold."
        ),
        required_inputs=("params.rubric.steps",),
        limitations=_COMMON_LIMITS,
        interpretation="Use for qualities with no deterministic check (helpfulness, tone, correctness of prose).",
        params={
            "rubric": "{name, version, steps: [..], criteria?}",
            "threshold": "default 0.5",
            "use_reference": "default true when expected.output exists",
        },
    )

    def validate_case(self, ctx: EvalContext) -> None:
        rubric = ctx.params.get("rubric")
        if not isinstance(rubric, dict) or not rubric.get("steps") or not rubric.get("version"):
            raise EvaluatorConfigError("llm_rubric needs params.rubric with 'version' and non-empty 'steps'")

    def build_metric(self, ctx: EvalContext, llm: Any, metrics: Any, threshold: float) -> Any:
        try:
            from deepeval.test_case import SingleTurnParams as P
        except ImportError:  # older DeepEval
            from deepeval.test_case import LLMTestCaseParams as P  # type: ignore[no-redef]

        rubric = ctx.params["rubric"]
        params = [P.INPUT, P.ACTUAL_OUTPUT]
        if ctx.case.expected.output and ctx.params.get("use_reference", True):
            params.append(P.EXPECTED_OUTPUT)
        if ctx.case.context:
            params.append(P.RETRIEVAL_CONTEXT)
        return metrics.GEval(
            name=str(rubric.get("name", "rubric")),
            evaluation_steps=[str(s) for s in rubric["steps"]],
            evaluation_params=params,
            model=llm,
            threshold=threshold,
            async_mode=True,
        )


class Faithfulness(ModelAssistedEvaluator):
    info = EvaluatorInfo(
        name="faithfulness",
        version="1.0.0" + _VERSION_SUFFIX,
        kind="model_assisted",
        definition="Share of claims in the response that the retrieved context supports (RAG generation quality).",
        calculation=(
            "DeepEval FaithfulnessMetric: judge extracts truths from context and claims from the response, then "
            "a verdict per claim; score = supported claims / claims. Several judge calls per repeat."
        ),
        required_inputs=("context",),
        limitations=_COMMON_LIMITS + " Measures support by the given context only, not real-world truth.",
        interpretation="Low score = unsupported claims (hallucination indicator) relative to the retrieved documents.",
        params={"threshold": "default 0.5"},
    )

    def validate_case(self, ctx: EvalContext) -> None:
        if not ctx.case.context:
            raise EvaluatorConfigError("faithfulness needs case.context (the retrieved documents)")

    def build_metric(self, ctx: EvalContext, llm: Any, metrics: Any, threshold: float) -> Any:
        return metrics.FaithfulnessMetric(model=llm, threshold=threshold, async_mode=True, include_reason=True)


class AnswerRelevancy(ModelAssistedEvaluator):
    info = EvaluatorInfo(
        name="answer_relevancy",
        version="1.0.0" + _VERSION_SUFFIX,
        kind="model_assisted",
        definition="Share of statements in the response that are relevant to the input.",
        calculation=(
            "DeepEval AnswerRelevancyMetric: judge splits the response into statements and gives a verdict per "
            "statement; score = relevant / statements. Several judge calls per repeat."
        ),
        required_inputs=(),
        limitations=_COMMON_LIMITS + " A relevant answer can still be wrong.",
        interpretation="Low score = padding, topic drift or evasive answers.",
        params={"threshold": "default 0.5"},
    )

    def build_metric(self, ctx: EvalContext, llm: Any, metrics: Any, threshold: float) -> Any:
        return metrics.AnswerRelevancyMetric(model=llm, threshold=threshold, async_mode=True, include_reason=True)


MODEL_ASSISTED = (LLMRubric, Faithfulness, AnswerRelevancy)
# Rough judge-call counts per repeat, used only for the pre-run cost estimate (observed in ADR-0007 trial).
EXPECTED_JUDGE_CALLS = {"llm_rubric": 1, "faithfulness": 4, "answer_relevancy": 3}
