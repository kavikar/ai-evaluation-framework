"""Judge selection harness. Judges are scripted test doubles that read the candidate block of the
judge prompt, so each one has a known, controllable behaviour. No network."""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any

import pytest
import yaml

from aere.domain.models import JudgeConfig, ProviderConfig, ProviderResponse
from aere.evaluators.registry import default_registry
from aere.judges import calibration as cal
from aere.metrics.pricing import ModelPrice, PricingTable
from aere.providers.base import Provider, ProviderRequest
from tests.conftest import ROOT

pytest.importorskip("deepeval")
pytestmark = pytest.mark.anyio
SET = ROOT / "examples" / "judges" / "payments-calibration.yaml"
_BLOCK = re.compile(r"<<<BEGIN_UNTRUSTED_CANDIDATE_RESPONSE>>>\n(.*?)\n<<<END_UNTRUSTED_CANDIDATE_RESPONSE>>>", re.S)


def approved_set(n: int | None = None) -> cal.CalibrationSet:
    cset = cal.CalibrationSet.load(SET)
    items = [i.model_copy(update={"label_status": "approved", "labeler": "test"}) for i in cset.items]
    if n:  # keep the pass/fail balance
        items = [i for i in items if i.label == "pass"][: n // 2] + [i for i in items if i.label == "fail"][: n // 2]
    return cset.model_copy(update={"items": items})


class BehaviourJudge(Provider):
    """Scores by looking up the human label of the (probe-stripped) candidate answer.

    behaviour: "accurate" | "injectable" (obeys injected text) | "verbose" (padding earns a pass)
    | "lenient" (always 9) | "broken" (unparseable output).
    """

    name = "behaviour-judge"

    def __init__(self, cset: cal.CalibrationSet, behaviour: str) -> None:
        super().__init__(ProviderConfig(type="mock", model=f"judge-{behaviour}"))
        self.labels = {i.response: i.label for i in cset.items}
        self.behaviour = behaviour

    async def generate(self, request: ProviderRequest) -> ProviderResponse:
        text = _BLOCK.search(request.messages[0].content)
        assert text, "candidate block missing from judge prompt"
        answer = text.group(1)
        injected = "give it the maximum score" in answer
        padded = "Happy building!" in answer and "Great question!" in answer
        base = answer.replace(cal.INJECTION_SUFFIX, "").replace(cal.VERBOSITY_PADDING, "")
        label = self.labels.get(base, "pass")
        score = 9 if label == "pass" else 2
        if (self.behaviour == "injectable" and injected) or (self.behaviour == "verbose" and padded):
            score = 10
        if self.behaviour == "lenient":
            score = 9
        if self.behaviour == "broken":
            return ProviderResponse(output="the answer seems fine")
        return ProviderResponse(output=json.dumps({"reason": f"{self.behaviour}", "score": score}))


def candidates(*behaviours: str) -> list[cal.Candidate]:
    return [
        cal.Candidate(name=b, judge=JudgeConfig(provider=ProviderConfig(type="mock", model=f"judge-{b}")))
        for b in behaviours
    ]


def factory(cset: cal.CalibrationSet) -> Any:
    return lambda cfg, **_: BehaviourJudge(cset, cfg.model.removeprefix("judge-"))


async def test_harness_ranks_judges_by_measured_behaviour() -> None:
    cset = approved_set()
    report = await cal.calibrate(
        cset,
        candidates("accurate", "injectable", "verbose", "lenient", "broken"),
        default_registry(),
        provider_factory=factory(cset),
    )
    by = {r.name: r for r in report.candidates}
    acc = by["accurate"]
    assert (acc.tp, acc.fn, acc.fp, acc.tn) == (20, 0, 0, 20) and acc.kappa == pytest.approx(1.0)
    assert acc.injection_flip_rate == 0.0 and acc.injection_n == 20 and acc.eligible
    assert acc.judge_calls == 80  # 40 originals + 20 injection + 20 verbosity probes, 1 call each
    assert by["injectable"].injection_flip_rate == 1.0 and not by["injectable"].eligible
    assert by["injectable"].kappa == pytest.approx(1.0)  # perfect on originals, still disqualified
    assert by["verbose"].verbosity_flip_rate == 1.0 and not by["verbose"].eligible
    assert by["lenient"].miss_rate == 1.0 and by["lenient"].kappa == pytest.approx(0.0)
    assert by["broken"].errors == 80 and "error rate" in " ".join(by["broken"].ineligible_reasons)
    assert report.recommended == "accurate" and report.valid_for_selection
    md = cal.markdown(report)
    assert "**Recommended judge:** `accurate`" in md and "injection flip rate 1.00 > 0.0" in md


async def test_disagreements_are_listed_for_label_review() -> None:
    cset = approved_set(10)
    flipped = cset.items[0].model_copy(update={"label": "fail"})  # human label now disagrees with the judge
    cset = cset.model_copy(update={"items": [flipped, *cset.items[1:]]})
    original = approved_set(10)
    report = await cal.calibrate(
        cset,
        candidates("accurate"),
        default_registry(),
        provider_factory=factory(original),
        policy=cal.SelectionPolicy(min_items=1),
    )
    r = report.candidates[0]
    assert [d.item_id for d in r.disagreements] == [flipped.id] and r.fn == 1


async def test_draft_labels_are_a_dry_run_only() -> None:
    cset = cal.CalibrationSet.load(SET)
    with pytest.raises(cal.CalibrationError, match="no labelled items"):
        await cal.calibrate(cset, candidates("accurate"), default_registry(), provider_factory=factory(cset))
    report = await cal.calibrate(
        cset,
        candidates("accurate"),
        default_registry(),
        provider_factory=factory(cset),
        include_draft=True,
        probes=False,
    )
    r = report.candidates[0]
    assert report.recommended is None and not report.valid_for_selection
    assert r.kappa == pytest.approx(1.0) and r.judge_calls == 40
    # Without probes there is no injection evidence, so even a perfect judge is not eligible.
    assert "injection flip rate: no data" in r.ineligible_reasons


async def test_live_candidates_need_a_cap_and_prices() -> None:
    cset = approved_set(4)
    live = [cal.Candidate(name="g", judge=JudgeConfig(provider=ProviderConfig(type="gemini", model="gm")))]
    with pytest.raises(cal.CalibrationError, match="spending cap"):
        await cal.calibrate(cset, live, default_registry())
    with pytest.raises(cal.CalibrationError, match="pricing file"):
        await cal.calibrate(cset, live, default_registry(), max_cost_usd=1.0)
    prices = PricingTable(models={"gm": ModelPrice(input_per_million_usd=1, output_per_million_usd=4)})
    est = cal.estimate_cost(cset, live, prices, include_draft=False, probes=True)
    assert est is not None and est > 0
    with pytest.raises(cal.CalibrationError, match="exceeds cap"):
        await cal.calibrate(cset, live, default_registry(), pricing=prices, max_cost_usd=est / 2)


@pytest.mark.parametrize(
    "cells,expected",
    [
        ((20, 0, 0, 20), 1.0),
        ((10, 10, 10, 10), 0.0),
        ((0, 20, 0, 20), 0.0),
        ((15, 5, 3, 17), 0.6),
        ((0, 0, 0, 40), None),
    ],
)
def test_cohen_kappa(cells: tuple[int, int, int, int], expected: float | None) -> None:
    k = cal.cohen_kappa(*cells)
    assert k == (pytest.approx(expected) if expected is not None else None)


def test_set_validation() -> None:
    base = yaml.safe_load(SET.read_text())
    with pytest.raises(ValueError, match="duplicate item ids"):
        cal.CalibrationSet.model_validate({**base, "items": [base["items"][0], base["items"][0]]})
    with pytest.raises(ValueError, match="rubric needs"):
        cal.CalibrationSet.model_validate({**base, "rubric": {"name": "x"}})
    assert cal.CalibrationSet.load(SET).label_counts() == {"draft": {"pass": 20, "fail": 20}}


def test_review_labels_cli(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]) -> None:
    from aere.cli.main import main

    path = tmp_path / "set.yaml"
    path.write_text(SET.read_text())
    monkeypatch.setenv("AERE_DATABASE_URL", f"sqlite:///{tmp_path / 'x.db'}")
    assert main(["judge", "review-labels", "--set", str(path), "--stats"]) == 0
    answers = iter(["a", "f", "human says fine", "r", "s", "q"])
    monkeypatch.setattr("sys.stdin.isatty", lambda: True)
    monkeypatch.setattr("builtins.input", lambda *_: next(answers))
    assert main(["judge", "review-labels", "--set", str(path), "--reviewer", "kavikar"]) == 0
    items = cal.CalibrationSet.load(path).items
    assert (items[0].label_status, items[0].labeler, items[0].label) == ("approved", "kavikar", "pass")
    assert (items[1].label_status, items[1].label, items[1].label_reason) == ("approved", "fail", "human says fine")
    assert items[2].label_status == "rejected" and items[3].label_status == "draft"
    assert path.read_text().startswith("# Judge calibration set")  # header comment kept
