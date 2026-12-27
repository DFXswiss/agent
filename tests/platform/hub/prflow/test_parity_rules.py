"""U-HUB-prflow parity (rules): every kind of intent against histories built the same way (`agent_hub.prflow.parity`,
ADR-1661 section 6 step 3).

`KINDS` says of each judged kind what the planner answers (`state`), what carries the step out (`fact`) and what does so
only in part (`part`). From that every history is built: an intent with its fact, without one, with a part of it, with
one from before the intent, from after the head was left, from another open cycle or for something else; and a fact
without an intent where the planner covers the step and where it does not. Two things hold for all of them: nothing that
is not proven is `agree`, and nothing the planner does not cover, or the kept rows do not decide, is `unexplained`.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, replace
from datetime import datetime, timedelta
from typing import Any

import pytest

from agent_hub.prflow import parity, plan, routes, unled
from agent_hub.prflow.events import View
from agent_hub.prflow.parity import Change, History, Intent, Review, Run
from agent_hub.prflow.plan import Assessment, LightState

A, B, C = "a" * 40, "b" * 40, "c" * 40
AT = datetime.fromisoformat("2026-11-20T10:00:00.000+00:00")
ONE, TWO = ".github/workflows/one.yml", ".github/workflows/two.yml"
APP = "invented-app[bot]"
Rows = dict[str, tuple[Any, ...]]


def _at(minutes: float) -> datetime:
    return AT + timedelta(minutes=minutes)


def _run(ident: int, file: str, began: float, ended: float, conclusion: str | None = "success", **more: Any) -> Run:
    status = "in_progress" if conclusion is None else "completed"
    fields = {"head": A, "attempt": 1, "dispatched": False, **more}
    return Run(
        id=ident, file=file, status=status, conclusion=conclusion, created_at=_at(began), ended=_at(ended), **fields
    )


def _both(began: float, ended: float, conclusion: str = "success", first: int = 1, **more: Any) -> tuple[Run, ...]:
    return tuple(_run(first + n, file, began, ended, conclusion, **more) for n, file in enumerate((ONE, TWO)))


def _job(kind: str) -> Callable[[float, str], Rows]:
    return lambda minutes, head: {"jobs": ((kind, head, _at(minutes)),)}


def _reviewed(run: int) -> Callable[[float, str], Rows]:
    return lambda minutes, head: {"reviews": (Review(run, head, _at(minutes)),)}


def _started(minutes: float, head: str, files: int = 2) -> Rows:
    return {"runs": _both(minutes, minutes + 5, first=50 + int(minutes), head=head, dispatched=True)[:files]}


def _reran(minutes: float, head: str, files: int = 2) -> Rows:
    return {"runs": _both(-50, minutes, first=1 if head == A else 90, head=head, attempt=2)[:files]}


def _cancelled(minutes: float, head: str) -> Rows:
    return {"runs": _both(-90, minutes, "cancelled", first=1 if head == A else 90, head=head)}


def _draft(into: bool) -> Callable[[float, str], Rows]:
    def fact(minutes: float, head: str) -> Rows:
        # a draft change names no head: for another head the pull request is there meanwhile
        there = (Change("head", _at(minutes - 2), A, head), Change("head", _at(minutes + 2), head, A))
        change = Change("draft", _at(minutes), str(not into).lower(), str(into).lower())
        return {"changes": (change, *(there if head != A else ())), "actors": ((into, _at(minutes), APP),)}

    return fact


def _merged(minutes: float, head: str) -> Rows:
    moved = (Change("head", _at(minutes - 2), A, head),) if head != A else ()
    return {"changes": (*moved, Change("merged", _at(minutes))), "requests": (("auto_merge", head),)}


@dataclass(frozen=True)
class Kind:
    state: Rows
    """What the kept rows show of the state the planner records the intent for."""
    fact: Callable[[float, str], Rows]
    """What carries the step out at a time and head."""
    part: Rows | None = None
    departed: bool = False
    """The step is for a head the pull request left (at minute -1)."""
    silent: bool = False
    """The kept rows never prove that the planner had to record the step."""
    retries: bool = False


CLEAN: Rows = {"reviews": (Review(1, A, _at(-300)),)}
KINDS: dict[str, Kind] = {
    "review_1": Kind({}, _reviewed(1)),
    "review_2": Kind({**CLEAN, "runs": _both(-250, -200)}, _reviewed(2)),
    "fix_review": Kind({"reviews": (Review(1, A, _at(-100), "defects"),)}, _job("fix_review")),
    "fix_checks": Kind({**CLEAN, "runs": _both(-250, -100, "failure")}, _job("fix_checks"), retries=True),
    "conflict": Kind({"changes": (Change("mergeable", _at(-100), "clean", "conflict"),)}, _job("conflict")),
    "ci_dispatch": Kind(CLEAN, _started, _started(2, A, 1)),
    "ci_recover": Kind(CLEAN, _started, _started(2, A, 1)),
    "ci_rerun": Kind({**CLEAN, "runs": _both(-50, -5, "failure")}, _reran, _reran(5, A, 1), silent=True),
    "ci_cancel": Kind(
        {"changes": (Change("head", _at(-1), A, B),)},
        _cancelled,
        {"runs": (_run(1, ONE, -90, 1, "cancelled"), _run(2, TWO, -90, 30))},
        departed=True,
    ),
    "ready": Kind({}, _draft(False)),
    "draft_hold": Kind({}, _draft(True)),
    "merge_request": Kind({}, _merged),
}
ENDS = {
    "the head was left": (Change("head", _at(70), A, B),),
    "the pull request was reopened": (Change("closed", _at(70)), Change("reopened", _at(80))),
}


def _merge(*rows: Rows) -> Rows:
    keys = dict.fromkeys(key for row in rows for key in row)
    return {key: tuple(item for row in rows for item in row.get(key, ())) for key in keys}


def _history(name: str, *rows: Rows, saw: str | None = "review1_missing", **fields: Any) -> History:
    """The kept rows of the kind's state and `rows`, of a pull request the planner saw as `saw` for days."""
    kind = KINDS[name]
    seen = () if saw is None else tuple(Intent("status", h, _at(-5000), detail={"description": saw}) for h in (A, B))
    found = _merge({"runs": (), "actors": (), "intents": seen}, kind.state, *rows)
    changes = tuple(sorted(found.pop("changes", ()), key=lambda change: change.at))
    moves = [change.new for change in changes if change.kind == "head"]
    given = {"light": (ONE, TWO), "coordinated": True, "merged_by": APP, "person_retries": kind.retries, **fields}
    return History(head=str(moves[-1]) if moves else A, changes=changes, **{**found, **given})


def _judged(name: str, history: History) -> list[tuple[str, str]]:
    """The results of the kind; a start without an intent is a first or a further one by its place alone."""
    kinds = parity.STARTS if name in parity.STARTS else (name,)
    cases = parity.judge(history, AT - timedelta(days=30), AT + timedelta(days=30))
    return [(case.result, case.cause) for case in cases if case.kind in kinds]


def _intent(name: str, *outcomes: str) -> Rows:
    detail = {"needs_person": "false"} if name == "merge_request" else {"cycle": "0"}
    return {"intents": (Intent(name, A, AT, "live" if outcomes else "shadow", detail, frozenset(outcomes)),)}


@pytest.mark.parametrize("name", KINDS)
def test_only_the_whole_fact_in_its_time_is_an_agreement(name: str) -> None:
    kind = KINDS[name]
    assert _judged(name, _history(name, _intent(name), kind.fact(5, A))) == [("agree", "matched")]
    assert _judged(name, _history(name, _intent(name))) == [
        ("explained", "nothing_to_cancel") if name == "ci_cancel" else ("unexplained", "nothing_followed")
    ]
    if kind.part is not None:
        assert _judged(name, _history(name, _intent(name), kind.part)) == [("unexplained", "partly_followed")]


@pytest.mark.parametrize("name", KINDS)
def test_a_fact_from_before_the_state_the_intent_is_for_is_no_agreement(name: str) -> None:
    found = _judged(name, _history(name, _intent(name), KINDS[name].fact(-400, A)))
    assert "agree" not in {result for result, _ in found}


@pytest.mark.parametrize("name", parity.ORDERS)
def test_a_job_right_before_the_intent_is_an_agreement(name: str) -> None:
    """The coordinator decides on its own, so its job may come first, once the state it answers began."""
    assert _judged(name, _history(name, _intent(name), _job(name)(-5, A))) == [("agree", "matched")]


@pytest.mark.parametrize("end", ENDS)
@pytest.mark.parametrize("name", [name for name, kind in KINDS.items() if not kind.departed])
def test_a_fact_after_the_intents_time_is_no_agreement(name: str, end: str) -> None:
    """The head was left, or the pull request closed and reopened, long before the fact."""
    found = _judged(name, _history(name, _intent(name), {"changes": ENDS[end]}, KINDS[name].fact(300, A)))
    assert found
    assert "agree" not in {result for result, _ in found}
    # a transition or merge then is one of the next head, and a new open cycle gets a start of its own
    if name not in (parity.RELEASE_KINDS if end == "the head was left" else parity.STARTS):
        assert "no_intent" not in {cause for _, cause in found}


def test_a_cancel_of_a_later_departure_is_no_agreement() -> None:
    back = {"changes": (Change("head", _at(70), B, A), Change("head", _at(100), A, B))}
    runs = {"runs": _both(-90, 101, "cancelled")}
    found = _judged("ci_cancel", _history("ci_cancel", _intent("ci_cancel"), back, runs))
    assert found == [("unexplained", "nothing_followed"), ("unexplained", "no_intent")]


def test_a_cancel_of_a_head_the_pull_request_was_back_at_within_a_pass_is_not_judged() -> None:
    back = {"changes": (Change("head", _at(0.5), B, A),), "runs": _both(-90, 30)}
    found = _judged("ci_cancel", _history("ci_cancel", _intent("ci_cancel"), back))
    assert found == [("not_judged", "between_passes")]


@pytest.mark.parametrize("name", parity.STARTS)
def test_a_start_recorded_again_with_the_review_records_is_one_case(name: str) -> None:
    """The planner records a start anew once the review records decide: the earlier record is no start of its own."""
    marked = {"intents": (Intent(name, A, _at(10), detail={"cycle": "0", "records": "true"}),)}
    assert _judged(name, _history(name, _intent(name), marked, _started(12, A))) == [("agree", "matched")]


@pytest.mark.parametrize("between", ["refused:unsent_throttled", "stale", "refused:again_github_502"])
def test_a_start_sent_in_part_is_completed_by_the_next_one(between: str) -> None:
    """The hub then starts only what has no run since the first of those attempts, whatever ended between them."""
    sent = (_run(50, ONE, 0.5, 5, dispatched=True), _run(51, TWO, 20.5, 25, dispatched=True))
    for records, expected in (("false", ("agree", "own_write")), ("true", ("unexplained", "partly_followed"))):
        detail = {"cycle": "0", "records": records}
        outcomes = ((AT, "refused:again_partly"), (_at(10), between), (_at(20), "done"))
        intents = tuple(Intent("ci_dispatch", A, at, "live", detail, frozenset({outcome})) for at, outcome in outcomes)
        found = _judged("ci_dispatch", _history("ci_dispatch", {"intents": intents, "runs": sent}))
        assert found[-1] == expected, records


@pytest.mark.parametrize("name", KINDS)
def test_a_fact_of_another_head_is_no_agreement(name: str) -> None:
    found = _judged(name, _history(name, _intent(name), KINDS[name].fact(5, C)))
    assert "agree" not in {result for result, _ in found}


@pytest.mark.parametrize("outcome", ["stale", "failed", "refused:github_422"])
@pytest.mark.parametrize("name", [name for name in KINDS if name not in (*parity.ORDERS, "merge_request")])
def test_a_write_that_ended_otherwise_is_no_agreement(name: str, outcome: str) -> None:
    """Of every step the hub writes itself."""
    found = _judged(name, _history(name, _intent(name, outcome), KINDS[name].fact(5, A)))
    assert "agree" not in {result for result, _ in found}
    assert found[0] == (("explained", "stale") if outcome == "stale" else ("unexplained", "write_failed"))


@pytest.mark.parametrize("name", KINDS)
def test_a_covered_fact_without_an_intent_is_a_difference(name: str) -> None:
    """Without it the cases below would say nothing."""
    expected = ("not_judged", "starter_not_kept") if KINDS[name].silent else ("unexplained", "no_intent")
    assert _judged(name, _history(name, KINDS[name].fact(5, A))) == [expected]


UNCOVERED: dict[str, tuple[dict[str, Any], Callable[[str], bool]]] = {
    "the planner recorded nothing": ({"saw": None}, lambda name: True),
    "the planner had not assessed the head": ({"saw": "assessment_pending"}, lambda name: True),
    "the head was held": ({"saw": "held:label"}, lambda name: name != "ci_cancel"),
    "the head was in conflict": ({"saw": "conflict"}, lambda name: name not in ("ci_cancel", "conflict")),
    "a stacked pull request": (
        {"saw": "not_a_route_of_the_chain", "route": "off_route"},
        lambda name: name != "ci_cancel",
    ),
    "a pull request whose base changed since": ({"route": "off_route"}, lambda name: name != "ci_cancel"),
    "a route nobody kept": ({"route": None}, lambda name: True),
    "a release step": ({"route": "release", "chain_branch": True}, lambda name: name not in parity.RELEASE_KINDS),
    "a fork's head": ({"fork": True}, lambda name: name in (*parity.RUN_KINDS, "fix_checks")),
    "a head left within a pass": ({"left": 0.5}, lambda name: name not in ("ci_cancel", *parity.RELEASE_KINDS)),
}


@pytest.mark.parametrize(
    ("name", "why"), [(name, why) for why, (_, applies) in UNCOVERED.items() for name in KINDS if applies(name)]
)
def test_what_the_planner_does_not_cover_is_no_difference(name: str, why: str) -> None:
    fields = dict(UNCOVERED[why][0])
    more: Rows = {}
    if fields.pop("left", None):
        more = {"changes": (Change("head", _at(4.8), C, A), Change("head", _at(5.3), A, B))}
    found = _judged(name, _history(name, KINDS[name].fact(5, A), more, **fields))
    assert found
    assert {result for result, _ in found} <= {"explained", "not_judged"}


@pytest.mark.parametrize("light", ["missing", "failed"])
def test_a_review_1_the_planner_went_on_without_is_no_difference(light: LightState) -> None:
    """No task leads the pull request (`unled`): the planner starts its light checks and orders no Review 1. Once it
    waits for the review again, a review without an order is a difference."""
    view = View("a/b", 7, A, "develop", "feature", "open", draft=True, fork=False, labels=(), at=AT)
    going_on = unled.assessed(
        view, Assessment(A, "missing", "missing", light, ready_allowed=False, merge_allowed=False)
    )
    saw = plan._explain(view, routes.Step("ordinary", needs_person=False, explanation="ordinary"), going_on)
    given = KINDS["review_1"].fact(5, A)
    assert _judged("review_1", _history("review_1", given, saw=saw)) == [("not_judged", "planner_waited")]
    waits: Rows = {"intents": (Intent("status", A, _at(-60), detail={"description": "review1_missing"}),)}
    assert _judged("review_1", _history("review_1", given, waits, saw=saw)) == [("unexplained", "no_intent")]


@pytest.mark.parametrize("name", [name for name in KINDS if name not in parity.RUN_KINDS])
def test_the_results_of_a_measuring_run_are_no_difference(name: str) -> None:
    found = _judged(name, _history(name, KINDS[name].fact(5, A), measured=True))
    assert found == [("explained", "measured_pull")]


def test_a_state_no_row_shows_is_no_difference() -> None:
    for name in ("review_2", "fix_review", "fix_checks", "conflict", *parity.STARTS):
        bare = replace(_history(name, KINDS[name].fact(5, A)), changes=())
        kept = tuple(review for review in bare.reviews if review.at >= AT)
        found = _judged(name, replace(bare, reviews=kept))
        assert [result for result, _ in found] == ["not_judged"], name


def test_a_review_2_before_green_light_checks() -> None:
    """Explained only where a run and the planner's status both say that the checks were not green."""
    going = {"runs": (_run(1, ONE, -50, -40), _run(2, TWO, -50, 20))}
    red = {"runs": (_run(1, ONE, -50, -40), _run(2, TWO, -50, -40, "failure"))}
    missing = {"runs": (_run(1, ONE, -50, -40),)}
    again = {"runs": (*_both(-50, -40), _run(2, TWO, -50, 20, attempt=2))}
    for rows, saw, expected in (
        (going, "light_pending", ("explained", "light_not_green")),
        (red, "light_failed", ("explained", "light_not_green")),
        (going, "review2_missing", ("not_judged", "state_not_kept")),
        (missing, "light_missing", ("not_judged", "state_not_kept")),
        (again, "light_pending", ("not_judged", "state_not_kept")),
    ):
        seen = Intent("status", A, _at(-5000), detail={"description": saw})
        history = History(
            head=A, intents=(seen,), reviews=(Review(1, A, _at(-300)), Review(2, A, AT)), light=(ONE, TWO), **rows
        )
        assert _judged("review_2", history) == [expected], saw


def test_a_fix_of_red_checks_follows_their_one_retry() -> None:
    """Without a person's retries the planner re-runs first: the fix is due once that is red again or had its time."""
    for more, expected in (
        ({}, "state_not_kept"),
        ({"runs": (_run(2, TWO, -250, -20, "failure", attempt=2),)}, "no_intent"),
        ({"intents": (Intent("ci_rerun", A, _at(-60)),)}, "no_intent"),
        (
            {"intents": (Intent("ci_rerun", A, _at(-10)),), "changes": (Change("head", _at(5.5), A, B),)},
            "between_passes",
        ),
    ):
        history = _history("fix_checks", KINDS["fix_checks"].fact(5, A), more, person_retries=False)
        assert [cause for _, cause in _judged("fix_checks", history)] == [expected]
