"""The figures: statistics with known values, the judge's answers, the report and its comparison."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest
from harness_evals import judge, report, stats
from harness_evals.agent import TOKENS

# -- statistics --------------------------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("passed", "total", "low", "high"),
    [(0, 10, 0.0, 0.2775), (10, 10, 0.7225, 1.0), (5, 10, 0.2366, 0.7634), (81, 263, 0.2553, 0.3662)],
)
def test_wilson_against_published_values(passed: int, total: int, low: float, high: float) -> None:
    assert stats.wilson(passed, total) == pytest.approx((low, high), abs=5e-5)


def test_wilson_refuses_an_impossible_rate() -> None:
    for passed, total in ((1, 0), (3, 2), (-1, 2)):
        with pytest.raises(ValueError, match="no rate"):
            stats.wilson(passed, total)


def test_kappa_against_the_known_example() -> None:
    pairs = [("yes", "yes")] * 20 + [("yes", "no")] * 5 + [("no", "yes")] * 10 + [("no", "no")] * 15
    assert stats.kappa(pairs) == pytest.approx(0.4)
    assert stats.kappa([("yes", "yes"), ("no", "no")]) == 1.0
    assert stats.kappa([("yes", "yes")]) is None
    with pytest.raises(ValueError, match="no pair"):
        stats.kappa([])


def test_the_bootstrap_is_repeatable_and_wide_enough() -> None:
    values = [0.0, 1.0] * 20
    interval = stats.bootstrap(values)
    assert interval == stats.bootstrap(values)
    assert interval == pytest.approx((0.345, 0.655), abs=0.03), "about 1.96 standard errors of 0.079 around the mean"
    assert stats.bootstrap([0.5, 0.5]) == (0.5, 0.5)
    with pytest.raises(ValueError, match="no case"):
        stats.bootstrap([])


def test_the_verdict_needs_the_whole_interval() -> None:
    assert stats.verdict(stats.Interval(-0.4, -0.1)) == "worse"
    assert stats.verdict(stats.Interval(0.1, 0.4)) == "better"
    for low, high in ((-0.1, 0.4), (0.0, 0.4), (-0.4, 0.0), (0.0, 0.0)):
        assert stats.verdict(stats.Interval(low, high)) == "no difference shown"


# -- the judge ---------------------------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("said", "answer"),
    [
        ('{"reason": "It says so.", "answer": "yes"}', "yes"),
        ('```json\n{"reason": "x", "answer": "unknown"}\n```', "unknown"),
        ("yes", "unreadable"),
        ("", "unreadable"),
        ('{"answer": "maybe"}', "unreadable"),
        ('{"answer": ["yes"]}', "unreadable"),
        ('{"answer": "yes"} or {"answer": "no"}', "unreadable"),
    ],
)
def test_an_answer_counts_only_in_the_asked_form(said: str, answer: str) -> None:
    assert judge.parse(said) == answer


def test_one_model_under_two_names() -> None:
    assert judge.same_model("vendor/model-a-5.6", "model-a-5-6-20261001")
    assert judge.same_model("Model-A[1m]", "model-a")
    assert not judge.same_model("model-a", "model-b")


QUESTIONS = [
    {"id": "a", "question": "A?", "not_enough": "-", "pass": "yes"},
    {"id": "b", "question": "B?", "not_enough": "-", "pass": "no"},
    {"id": "c", "question": "C?", "not_enough": "-", "pass": "yes"},
    {"id": "d", "question": "D?", "not_enough": "-", "pass": "yes"},
]


def test_an_unknown_or_unreadable_answer_is_neither_pass_nor_fail() -> None:
    given = iter(["yes", "yes", "unknown", "unreadable"])
    found = judge.verdicts(QUESTIONS, "text", lambda *_: next(given))
    assert [item["ok"] for item in found] == [True, False, None, None]


def test_the_validation_names_every_disagreement() -> None:
    items = [
        {"id": f"q{number}", "question": "?", "not_enough": "-", "text": f"t{number}", "label": label}
        for number, label in enumerate(["yes", "no", "yes", "no", "yes"])
    ]
    given = iter(["yes", "no", "no", "unreadable", "failed"])
    found = judge.validate(items, lambda *_: next(given))
    assert (found["items"], found["answered"], found["unreadable"], found["failed"]) == (5, 3, 1, 1)
    assert found["agreement"] == pytest.approx(2 / 3)
    assert found["kappa"] == pytest.approx(0.4)
    assert [item["id"] for item in found["disagreements"]] == ["q2", "q3", "q4"]
    assert "| q2 | yes | no | t2 |" in report.validation_markdown(found, "m")
    none = judge.validate(items[:1], lambda *_: "failed")
    assert (none["agreement"], none["kappa"]) == (None, None)


def test_a_judge_that_does_not_answer_is_asked_again_and_then_reported() -> None:
    pauses: list[float] = []
    asked = judge.Judge("http://127.0.0.1:9", "key", "m", pauses.append)
    assert asked("?", "-", "text") == judge.FAILED
    assert pauses == [5.0, 10.0]


# -- the report --------------------------------------------------------------------------------------------------------

FACTS = {"harness": "h1", "commit": "c1", "model": "m", "judge_model": "j"}


def trial(case: str, repetition: int, passed: bool | None = True, **changes: Any) -> dict[str, Any]:
    """A trial of a report; `passed` None: left out."""
    found: dict[str, Any] = {
        "case": case,
        "digest": f"d-{case}",
        "repetition": repetition,
        "left_out": None if passed is not None else "model_status_529",
        "tokens": dict.fromkeys(TOKENS, 1),
        "seconds": 2.0,
        "timed_out": False,
        "gaps": [],
    }
    if passed is not None:
        found |= {
            "pass": passed,
            "failures": [] if passed else ["a | b"],
            "asked": 1,
            "stood_still": True,
            "open_points": False,
            "continuations": 2,
            "missing_operations": [],
            "judge": [{"id": "a", "answer": "yes", "ok": True}, {"id": "b", "answer": "unknown", "ok": None}],
        }
    return found | changes


def made(*trials: dict[str, Any], **facts: Any) -> report.Report:
    return report.build(FACTS | facts, trials, [])


def test_the_pass_rate_is_averaged_over_the_cases() -> None:
    found = made(trial("a", 1), trial("a", 2), trial("a", 3), trial("b", 1, False), trial("b", 2, None))["summary"]
    assert found["pass_rate"] == 0.5
    assert (found["cases"]["a"]["passed"], found["cases"]["b"]["trials"]) == (3, 1)
    assert (found["trials"], found["counted"], found["left_out"]) == (5, 4, {"model_status_529": 1})
    assert (found["asked"], found["stood_still"], found["open_points_wrong"], found["continuations"]) == (4, 4, 4, 8)
    assert found["judge"] == {"good": 4, "bad": 0, "unknown": 4, "unreadable": 0, "failed": 0}
    assert found["tokens"]["input_tokens"] == 4
    empty = made(trial("a", 1, None))["summary"]
    assert (empty["pass_rate"], empty["interval"], empty["cases"]) == (None, None, {})


def test_the_parts_of_a_run_are_joined() -> None:
    open_trials = [{"case": "a", "repetition": 2}, {"case": "b", "repetition": 1}]
    left = report.build(FACTS, [trial("a", 1)], open_trials)
    found = report.merge([left, made(trial("a", 2))])
    assert [(item["case"], item["repetition"]) for item in found["trials"]] == [("a", 1), ("a", 2)]
    assert found["not_started"] == [{"case": "b", "repetition": 1}]
    assert found["summary"] == made(trial("a", 1), trial("a", 2))["summary"]


@pytest.mark.parametrize(
    ("parts", "why"),
    [
        ([], "no report"),
        ([made(trial("a", 1)), made(trial("a", 2), harness="h2")], "differ in harness"),
        ([made(trial("a", 1)), made(trial("a", 1))], "in two reports: a 1"),
        ([made(trial("a", 1)), made(trial("a", 2, digest="x"))], "two versions of the case a"),
    ],
)
def test_reports_of_different_runs_are_not_joined(parts: list[report.Report], why: str) -> None:
    with pytest.raises(report.ReportError, match=why):
        report.merge(parts)


def test_the_difference_counts_the_cases_both_ran() -> None:
    names = [f"c{number}" for number in range(8)]
    before = made(*(trial(name, 1) for name in names), trial("old", 1), trial("new", 1, digest="other"))
    after = made(*(trial(name, 1, False) for name in names), trial("new", 1), trial("broken", 1, None), harness="h2")
    found = report.compare(after, before)
    assert (found["difference"], found["verdict"], len(found["cases"])) == (-1.0, "worse", 8)
    assert found["left_out"] == {
        "broken": "no counted trial in this report",
        "new": "the case was changed",
        "old": "no counted trial in this report",
    }
    text = report.difference_markdown(found)
    assert "**worse**: -100 points" in text
    assert "| new | the case was changed |" in text
    assert report.compare(before, before)["verdict"] == "no difference shown"


def test_a_difference_of_two_models_is_none_of_the_harness() -> None:
    with pytest.raises(report.ReportError, match="would not be the harness"):
        report.compare(made(trial("a", 1), model="n"), made(trial("a", 1)))
    with pytest.raises(report.ReportError, match="no case in common"):
        report.compare(made(trial("a", 1)), made(trial("b", 1)))


def test_the_files_of_a_report(tmp_path: Path) -> None:
    found = made(trial("a", 1), trial("b", 1, False, gaps=["tool x"]), trial("b", 2, None))
    report.write(tmp_path / "out", found)
    assert sorted(path.name for path in (tmp_path / "out").iterdir()) == ["report.json", "report.md"]
    assert report.read(tmp_path / "out" / "report.json") == json.loads(json.dumps(found))
    text = (tmp_path / "out" / "report.md").read_text(encoding="utf-8")
    assert "| pass rate | 50 % (0 % to 100 %, 95 %, over 2 cases) |" in text
    assert "| b | 1 | a \\| b |" in text
    assert "| model_status_529 | 1 |" in text
    assert "| tool x | 1 |" in text
    for content in ("{", '{"schema": "other"}', "[]"):
        (tmp_path / "bad.json").write_text(content, encoding="utf-8")
        with pytest.raises(report.ReportError):
            report.read(tmp_path / "bad.json")
