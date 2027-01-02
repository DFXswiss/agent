"""U-HUB-prflow parity (rules): every kind of intent against histories built the same way (`agent_hub.prflow.parity`,
ADR-1661 section 6 step 3).

`KINDS` says of each judged kind what the planner answers (`state`), what carries the step out (`fact`) and what does so
only in part (`part`). From that every history is built: an intent with its fact, without one, with a part of it, with
one from before the intent, from after the head was left, from another open cycle or for something else; and a fact
without an intent where the planner covers the step and where it does not. Two things hold for all of them: nothing that
is not proven is `agree`, and nothing the planner does not cover, or the kept rows do not decide, is `unexplained`.

What each status of the planner says of each kind is taken from the planner itself: `_plan` asks `plan.plan` for every
assessment the assessor (`facts.assessment_of`) gives, and the table `parity.PLANNED`, the list of statuses and the
result of every kind at every status, with and without the state it answers, are held against its answers.

`BEGINS` says of every order since when its state stands and what the planner waits for: one second before, at and after
each of these times is judged, for a job that came first and for one without an intent.

`PLACES` holds one notion for every kind: which stay at a head a fact belongs to. Each kind is judged with an intent in
each of two stays and one fact, one second before, at and after every boundary of a short and of a long time away.
"""

from __future__ import annotations

import ast
import inspect
import re
from collections import Counter
from collections.abc import Callable, Iterator
from dataclasses import dataclass, replace
from datetime import datetime, timedelta
from functools import cache
from itertools import product
from typing import Any
from uuid import UUID

import pytest

from agent_hub.audit.detail_schemas import DETAIL_SCHEMAS
from agent_hub.automerge.rules import checks
from agent_hub.prflow import facts, parity, parity_store, parity_waits, plan, routes, unled
from agent_hub.prflow import runs as own_runs
from agent_hub.prflow.events import View
from agent_hub.prflow.parity import Change, History, Intent, Review, Run
from agent_hub.prflow.parity_waits import Drive, Link, Row, Standing
from agent_hub.prflow.plan import Assessment, Done, LightState
from tests.platform.hub.automerge.test_conditions import PASSING
from tests.platform.hub.prflow.test_parity_reference import Kept

A, B, C = "a" * 40, "b" * 40, "c" * 40
AT = datetime.fromisoformat("2026-11-20T10:00:00.000+00:00")
ONE, TWO = ".github/workflows/one.yml", ".github/workflows/two.yml"
APP = "invented-app[bot]"
DRIVEN = Drive((Standing(parity.EVER, "observe"),))
"""A coordinator that drove the pull request all along and named no wait."""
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
    green = _both(-350, -340, first=80, head=head)
    return {"changes": (*moved, Change("merged", _at(minutes))), "requests": (("auto_merge", head),), "runs": green}


@dataclass(frozen=True)
class Kind:
    state: Rows
    """What the kept rows show of the state the planner records the intent for."""
    fact: Callable[[float, str], Rows]
    """What carries the step out at a time and head."""
    saw: str
    """A status of the planner in which it plans the step."""
    absent: Rows
    """The kept rows of a head without that state, or with the step recorded before."""
    part: Rows | None = None
    departed: bool = False
    """The step is for a head the pull request left (at minute -1)."""
    silent: bool = False
    """The kept rows never prove that the planner had to record the step."""
    retries: bool = False


CLEAN: Rows = {"reviews": (Review(1, A, _at(-300)),)}
GREEN: Rows = {**CLEAN, "runs": _both(-250, -200)}


def _before(kind: str, into: bool) -> Rows:
    """An earlier record of the step, what followed it, and what undid it."""
    texts = (str(not into).lower(), str(into).lower())
    turns = (Change("draft", _at(-55), *texts), Change("draft", _at(-50), *reversed(texts)))
    return {"intents": (Intent(kind, A, _at(-60), detail={"needs_person": "false"}),), "changes": turns}


KINDS: dict[str, Kind] = {
    "review_1": Kind({}, _reviewed(1), "review1_missing", {"reviews": (Review(1, A, _at(-300), carried=True),)}),
    "review_2": Kind(
        GREEN,
        _reviewed(2),
        "review2_missing",
        {**GREEN, "reviews": (*CLEAN["reviews"], Review(2, A, _at(-150), carried=True))},
    ),
    "fix_review": Kind({"reviews": (Review(1, A, _at(-100), "defects"),)}, _job("fix_review"), "review1_defects", {}),
    "fix_checks": Kind(
        {**CLEAN, "runs": _both(-250, -100, "failure")}, _job("fix_checks"), "light_failed", GREEN, retries=True
    ),
    "conflict": Kind(
        {"changes": (Change("mergeable", _at(-100), "clean", "conflict"),)}, _job("conflict"), "conflict", {}
    ),
    "ci_dispatch": Kind(CLEAN, _started, "light_missing", {}, _started(2, A, 1)),
    "ci_recover": Kind(CLEAN, _started, "light_missing", {}, _started(2, A, 1)),
    "ci_rerun": Kind(
        {**CLEAN, "runs": _both(-50, -5, "failure")}, _reran, "light_failed", GREEN, _reran(5, A, 1), silent=True
    ),
    "ci_cancel": Kind(
        {"changes": (Change("head", _at(-1), A, B),)},
        _cancelled,
        "review1_missing",
        {},
        {"runs": (_run(1, ONE, -90, 1, "cancelled"), _run(2, TWO, -90, 30))},
        departed=True,
    ),
    "ready": Kind({}, _draft(False), "ready_allowed", _before("ready", False)),
    "draft_hold": Kind({}, _draft(True), "held:label", _before("draft_hold", True), silent=True),
    "merge_request": Kind({}, _merged, "merge_allowed", _before("merge_request", True)),
}
ENDS = {
    "the head was left": (Change("head", _at(70), A, B),),
    "the pull request was reopened": (Change("closed", _at(70)), Change("reopened", _at(80))),
}


def _merge(*rows: Rows) -> Rows:
    keys = dict.fromkeys(key for row in rows for key in row)
    return {key: tuple(item for row in rows for item in row.get(key, ())) for key in keys}


def _history(name: str, *rows: Rows, saw: str | None = "", state: Rows | None = None, **fields: Any) -> History:
    """The kept rows of the kind's state (or `state`) and `rows`, of a pull request the planner saw as `saw` for days;
    without it in a status in which it plans the kind."""
    kind = KINDS[name]
    saw = kind.saw if saw == "" else saw
    seen = () if saw is None else tuple(Intent("status", h, _at(-5000), detail={"description": saw}) for h in (A, B))
    found = _merge({"runs": (), "actors": (), "intents": seen}, kind.state if state is None else state, *rows)
    changes = tuple(sorted(found.pop("changes", ()), key=lambda change: change.at))
    moves = [change.new for change in changes if change.kind == "head"]
    merged = next((change.at for change in changes if change.kind == "merged"), None)
    given: dict[str, Any] = {"light": (ONE, TWO), "drives": (DRIVEN,), "merged_by": APP, "merged_at": merged}
    given |= {"person_retries": kind.retries, **fields}
    return History(head=str(moves[-1]) if moves else A, changes=changes, **{**found, **given})


def _judged(name: str, history: History) -> list[tuple[str, str]]:
    """The results of the kind; a start without an intent is a first or a further one by its place alone."""
    kinds = parity.STARTS if name in parity.STARTS else (name,)
    cases = parity.judge(history, AT - timedelta(days=30), AT + timedelta(days=30))
    return [(case.result, case.cause) for case in cases if case.kind in kinds]


def _intent(name: str, *outcomes: str) -> Rows:
    detail = {"needs_person": "false"} if name == "merge_request" else {"cycle": "0"}
    return {"intents": (Intent(name, A, AT, "live" if outcomes else "shadow", detail, frozenset(outcomes)),)}


def _nothing(name: str) -> tuple[str, str]:
    """The result of the planner's record of a step nothing followed: its hold is never more than that record."""
    return ("explained", "hold_recorded") if name == "draft_hold" else ("unexplained", "nothing_followed")


@pytest.mark.parametrize("name", KINDS)
def test_only_the_whole_fact_in_its_time_is_an_agreement(name: str) -> None:
    kind = KINDS[name]
    assert _judged(name, _history(name, _intent(name), kind.fact(5, A))) == [("agree", "matched")]
    assert _judged(name, _history(name, _intent(name))) == [
        ("explained", "nothing_to_cancel") if name == "ci_cancel" else _nothing(name)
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


@pytest.mark.parametrize(
    ("ended", "again", "cancelled", "expected"),
    [
        (2, 88, "cancelled", ("agree", "matched")),  # the second attempt followed the cancelled one
        (-20, 88, "success", ("not_judged", "came_late")),
        (30, 88, "success", ("unexplained", "nothing_followed")),
    ],
)
def test_a_later_attempt_of_a_run_was_not_going_when_the_cancel_was_recorded(
    ended: float, again: float, cancelled: str, expected: tuple[str, str]
) -> None:
    """The mirror keeps no begin of a further attempt, so one that ended later need not have been there to cancel."""
    runs = {"runs": (_run(1, ONE, -90, ended, cancelled), _run(1, ONE, -90, again, attempt=2))}
    back = {"changes": (Change("head", _at(70), B, A),)}
    assert _judged("ci_cancel", _history("ci_cancel", _intent("ci_cancel"), back, runs)) == [expected]


@pytest.mark.parametrize("step", [-1, 0, 1])
def test_a_run_that_ended_by_itself_before_a_cancel_could_reach_it_was_not_left_going(step: int) -> None:
    ended = _run(1, ONE, -90, 0)
    runs = {"runs": (replace(ended, ended=AT + parity.PASS + parity.CLOCKS + step * SECOND),)}
    expected = ("unexplained", "nothing_followed") if step > 0 else ("not_judged", "between_passes")
    assert _judged("ci_cancel", _history("ci_cancel", _intent("ci_cancel"), runs)) == [expected]


@pytest.mark.parametrize("name", parity.STARTS)
def test_a_start_recorded_again_with_the_review_records_is_one_case(name: str) -> None:
    """The planner records a start anew once the review records decide: the earlier record is no start of its own."""
    marked = {"intents": (Intent(name, A, _at(10), detail={"cycle": "0", "records": "true"}),)}
    assert _judged(name, _history(name, _intent(name), marked, _started(12, A))) == [("agree", "matched")]


@pytest.mark.parametrize("between", ["refused:unsent_throttled", "stale", "refused:again_github_502"])
def test_a_start_sent_in_part_is_completed_by_the_next_one(between: str) -> None:
    """The hub then starts only what has no run since the first of those attempts, whatever ended between them; one
    marked `records` leaves out what has a run of the head (`live._ran`)."""
    sent = (_run(50, ONE, 0.5, 5, dispatched=True), _run(51, TWO, 20.5, 25, dispatched=True))
    for records in ("false", "true"):
        detail = {"cycle": "0", "records": records}
        outcomes = ((AT, "refused:again_partly"), (_at(10), between), (_at(20), "done"))
        intents = tuple(Intent("ci_dispatch", A, at, "live", detail, frozenset({outcome})) for at, outcome in outcomes)
        found = _judged("ci_dispatch", _history("ci_dispatch", {"intents": intents, "runs": sent}))
        assert found[-1] == ("agree", "own_write"), records


@pytest.mark.parametrize(("records", "expected"), [("true", "agree"), ("false", "unexplained")])
def test_a_start_of_the_records_leaves_out_the_workflow_that_ran_before(records: str, expected: str) -> None:
    """`live._ran`: the other workflow had its run of the head, so the start is whole without it."""
    ran = {"runs": (_run(50, ONE, -20, -10, dispatched=True), _run(51, TWO, 1, 5, dispatched=True))}
    start = Intent("ci_dispatch", A, AT, "live", {"cycle": "0", "records": records}, frozenset({"done"}))
    found = _judged("ci_dispatch", _history("ci_dispatch", {"intents": (start,)}, ran))
    assert found[-1][0] == expected  # the case before it is the start of the workflow that ran first


SECOND_STARTS: dict[str, tuple[tuple[Run, ...], tuple[str, str]]] = {
    "it passed": ((_run(50, ONE, -20, -10),), ("agree", "own_write")),
    "it passed after a red run": (
        (_run(49, ONE, -40, -30, "failure"), _run(50, ONE, -20, -10)),
        ("agree", "own_write"),
    ),
    "it passed, and a later run was skipped": (
        (_run(50, ONE, -20, -10), _run(52, ONE, -8, -7, "skipped")),
        ("agree", "own_write"),
    ),
    "it failed": ((_run(50, ONE, -20, -10, "failure"),), ("unexplained", "partly_followed")),
    "it failed after it passed": (
        (_run(49, ONE, -40, -30), _run(50, ONE, -20, -10, "failure")),
        ("unexplained", "partly_followed"),
    ),
    "it still ran": ((_run(50, ONE, -20, 10),), ("agree", "own_write")),
    "it still runs": ((_run(50, ONE, -20, -5, None),), ("agree", "own_write")),
    "it still ran after a red run": (
        (_run(49, ONE, -40, -30, "failure"), _run(50, ONE, -20, 10, "failure")),
        ("agree", "own_write"),
    ),
    "a further attempt of it may have begun": (
        (_run(50, ONE, -20, -10), _run(50, ONE, -20, 10, "failure", attempt=2)),
        ("agree", "own_write"),  # it had passed or ran again: left out either way
    ),
    "a further attempt of a red one may have begun": (
        (_run(50, ONE, -20, -10, "failure"), _run(50, ONE, -20, 10, attempt=2)),
        ("not_judged", "event_not_kept"),
    ),
    "its first attempt is not kept": ((_run(50, ONE, -20, 10, attempt=2),), ("not_judged", "event_not_kept")),
    "nobody knows when it was made": (
        (replace(_run(50, ONE, -20, 10), created_at=None),),
        ("not_judged", "event_not_kept"),
    ),
}


@pytest.mark.parametrize("name", SECOND_STARTS)
def test_a_second_start_after_a_time_limit_is_whole_without_what_had_passed_or_still_ran(name: str) -> None:
    """`live._kept_going`: the start repeats only a run that ended without passing. Red before: the comparison expected
    every other workflow of it, so one that left out a running workflow was `partly_followed`. One that sends all of
    them stays whole."""
    before, expected = SECOND_STARTS[name]
    detail = {"cycle": "0", "records": "true", "reason": "time_limit"}
    start = Intent("ci_recover", A, AT, "live", detail, frozenset({"done"}))
    only = _run(61, TWO, 1, 5, dispatched=True)
    history = _history("ci_dispatch", {"intents": (start,), "runs": (*before, only)})
    assert _judged("ci_dispatch", history) == [expected]
    every = replace(history, runs=(*(history.runs or ()), _run(60, ONE, 1, 5, dispatched=True)))
    assert _judged("ci_dispatch", every) == [("agree", "own_write")]


LOST = "cancelled"
OWN_START, IN_PART = ("agree", "own_write"), ("unexplained", "partly_followed")
FURTHER_STARTS: dict[str, tuple[tuple[Run, ...], tuple[str, str]]] = {
    "it ran once": ((_run(50, ONE, -20, -10, LOST),), IN_PART),
    "it ran twice": ((_run(49, ONE, -40, -30, LOST), _run(50, ONE, -20, -10, LOST)), OWN_START),
    "one run had two attempts": (
        (_run(50, ONE, -40, -30, LOST), _run(50, ONE, -40, -10, LOST, attempt=2)),
        OWN_START,
    ),
    "only the second attempt is kept": ((_run(50, ONE, -40, -10, LOST, attempt=2),), OWN_START),
    "its third attempt was skipped": (
        (
            _run(50, ONE, -40, -30, LOST),
            _run(50, ONE, -40, -10, LOST, attempt=2),
            _run(50, ONE, -40, -5, "skipped", attempt=3),
        ),
        OWN_START,
    ),
    "its second run had no job": (
        (_run(49, ONE, -40, -30, LOST), _run(50, ONE, -20, -10, "startup_failure")),
        IN_PART,
    ),
    "an older run still ran": ((_run(48, ONE, -40, 10), _run(49, ONE, -20, -10, LOST)), OWN_START),
    "an older run may have had no job yet": (
        (_run(48, ONE, -40, 10, attempt=2), _run(49, ONE, -20, -10, LOST)),
        ("not_judged", "event_not_kept"),
    ),
    "nobody knows when the second one was made": (
        (_run(49, ONE, -40, -30, LOST), replace(_run(50, ONE, -20, 10), created_at=None)),
        ("not_judged", "event_not_kept"),
    ),
}


@pytest.mark.parametrize("name", FURTHER_STARTS)
def test_the_further_start_of_a_head_is_whole_without_what_ran_more_than_once(name: str) -> None:
    """`check_details.RETRIED`: the further start leaves such a workflow out. Red before: the comparison expected a run
    of it, so the start was `partly_followed`. The first second start still has to send it."""
    before, expected = FURTHER_STARTS[name]
    detail = {"cycle": "0", "records": "true", "reason": "time_limit"}
    further = Intent("ci_recover", A, AT, "live", {**detail, plan.PROVEN: AT.isoformat()}, frozenset({"done"}))
    only = _run(61, TWO, 1, 5, dispatched=True)
    history = _history("ci_dispatch", {"intents": (further,), "runs": (*before, only)})
    assert _judged("ci_dispatch", history) == [expected]
    every = replace(history, runs=(*(history.runs or ()), _run(60, ONE, 1, 5, dispatched=True)))
    assert _judged("ci_dispatch", every) == [OWN_START]
    if expected == OWN_START:
        first = _history("ci_dispatch", {"intents": (replace(further, detail=detail),), "runs": (*before, only)})
        assert _judged("ci_dispatch", first) == [IN_PART]


@pytest.mark.parametrize("records", ["true", "false"])
def test_a_workflow_that_may_have_run_before_proves_nothing_of_a_start_of_the_records(records: str) -> None:
    """The start leaves out what ran before (`live._ran`). A run of the pull request without a kept begin may be such a
    one; and a surely earlier one completes a run nobody knows the event of. Any other start sends every workflow."""
    start = Intent("ci_dispatch", A, AT, "live", {"cycle": "0", "records": records}, frozenset({"done"}))
    dark = replace(_run(50, ONE, 0, 5), created_at=None)
    unsure = (_run(50, ONE, -20, -10), _run(51, TWO, 1, 5, dispatched=None))
    half = (dark, _run(51, TWO, 1, 5, dispatched=True))
    for runs, cause in ((half, "partly_followed"), (unsure, "nothing_followed")):
        found = _judged("ci_dispatch", _history("ci_dispatch", {"intents": (start,), "runs": runs}))
        assert found == [("not_judged", "event_not_kept") if records == "true" else ("unexplained", cause)]


@pytest.mark.parametrize("name", KINDS)
def test_a_fact_of_another_head_is_no_agreement(name: str) -> None:
    found = _judged(name, _history(name, _intent(name), KINDS[name].fact(5, C)))
    assert "agree" not in {result for result, _ in found}


@pytest.mark.parametrize("outcome", ["stale", "failed", "refused:github_422"])
@pytest.mark.parametrize("name", [name for name in KINDS if name not in (*parity.ORDERS, "merge_request")])
def test_a_write_that_ended_otherwise_is_no_agreement(name: str, outcome: str) -> None:
    """Of every step the hub writes itself: what somebody else did afterwards explains none that failed."""
    found = _judged(name, _history(name, _intent(name, outcome), KINDS[name].fact(5, A)))
    assert "agree" not in {result for result, _ in found}
    assert found[0] == (("explained", "stale") if outcome == "stale" else ("unexplained", "write_failed"))


@pytest.mark.parametrize("name", KINDS)
def test_a_covered_fact_without_an_intent_is_a_difference(name: str) -> None:
    """Without it the cases below would say nothing. Of a return to draft no row keeps whether the planner had to."""
    silent = {"ci_rerun": "starter_not_kept", "draft_hold": "send_back_not_kept"}.get(name)
    assert KINDS[name].silent is (silent is not None)
    expected = ("unexplained", "no_intent") if silent is None else ("not_judged", silent)
    assert _judged(name, _history(name, KINDS[name].fact(5, A))) == [expected]


UNCOVERED: dict[str, tuple[dict[str, Any], Callable[[str], bool]]] = {
    "the planner recorded nothing": ({"saw": None}, lambda name: True),
    "the planner had not assessed the head": ({"saw": "assessment_pending"}, lambda name: name != "ci_cancel"),
    "the head was held": ({"saw": "held:label"}, lambda name: name not in ("ci_cancel", *parity.RELEASE_KINDS)),
    "the head was in conflict": (
        {"saw": "conflict"},
        lambda name: name not in ("ci_cancel", "conflict", *parity.RELEASE_KINDS),
    ),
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


LIGHT: dict[str, dict[str, Any]] = {
    "passed": {},
    "pending": {"checks": "pending"},
    "failed": {"checks": "failure", "red_checks": True},
    "missing": {"checks": "failure", "light_missing": True},
}
"""The facts of each state of the light checks the assessor tells apart."""
Given = dict[str, Any]


def _givens() -> Iterator[Given]:
    """Everything the assessor and the planner's status tell apart."""
    truth = (False, True)
    names = ("review1", "review2", "light", "held", "conflict", "draft", "wait", "admin", "after", "both", "fine")
    reviews = ("clean", "defects", "missing")
    waits = ("", "waits_for", "earlier_open")
    for values in product(reviews, reviews, LIGHT, truth, truth, truth, waits, truth, truth, truth, truth):
        given = {**dict(zip(names, values, strict=True)), "rows": False}
        yield given
        if given["light"] in ("passed", "failed"):  # the rows of the heavy runs are open as well (ADR-3478)
            yield {**given, "rows": True}


def _assessed(given: Given) -> Assessment:
    """The assessor's own answer (`facts.assessment_of`): so nothing is allowed here that it never allows."""
    found = replace(
        PASSING,
        head_sha=A,
        draft=given["draft"],
        draft_hold="held" if given["held"] else "none",
        review1=given["review1"],
        review2=given["review2"],
        mergeable=not given["conflict"],
        waits_for=given["wait"] == "waits_for",
        earlier_open=given["wait"] == "earlier_open",
        from_admin=given["admin"],
        summary_both=given["both"],
        protected=not given["fine"],
        **{**LIGHT[given["light"]], **({"checks": "failure", "red_checks": True} if given["rows"] else {})},
    )
    alone = {"red": given["light"] == "failed", "checks": LIGHT[given["light"]].get("checks", "success")}
    kept: dict[str, Any] = {checks.ROWS: "failure", checks.LIGHT_ALONE: alone} if given["rows"] else {}
    kept.setdefault(checks.ROWS, "success")
    kept["triage"] = {"rerun": [[1, 1]], "going": False}  # a red run is one the hub may re-run
    assessment = facts.assessment_of(found, AT, review2_after=given["after"], kept=kept)
    return replace(assessment, light_timed_out=True, send_back=True)


def _view(repo: str, step: str, given: Given) -> View:
    base = "develop" if step == "ordinary" else "staging"
    ref = "feature" if step == "ordinary" else "develop"
    more = {"draft": given["draft"], "conflict": given["conflict"]}
    return View(repo, 7, A, base, ref, "open", fork=False, labels=(), at=AT, previous_head=B, **more)


def _views(repo: str, step: str) -> Iterator[tuple[View, Assessment]]:
    """Every view and assessment of an open pull request the planner tells apart, at the head `A` after `B`. Only the
    contract of `Assessment` allows a release, which waits as every other pull request does; and the assessor gives
    neither an invalid review nor an unreadable light check."""
    for given in _givens():
        view, found = _view(repo, step, given), _assessed(given)
        if step != "ordinary":
            allowed = given["fine"] and not given["wait"]
            found = replace(found, ready_allowed=allowed and given["both"], merge_allowed=allowed)
        yield view, found
        if found.review1 == "missing" and found.review2 == "missing":
            yield view, replace(found, review1="invalid")
            yield view, replace(found, unchanged=True)
            yield view, replace(found, review1="clean", light="passed", review2="invalid", review2_after=False)
        if found.light == "missing":
            yield view, replace(found, light="unreadable")


CHAIN = routes.Chain.of(("develop", "staging", "main"))
FRESH = Done()
WORLDS: dict[str, tuple[str, str, Done]] = {
    "nothing recorded": ("a/b", "ordinary", FRESH),
    "the retries of a person": ("dfxswiss/agent", "ordinary", FRESH),
    "a start long ago": ("a/b", "ordinary", Done(dispatched_at=AT - timedelta(hours=3))),
    "the hub leads": ("a/b", "ordinary", Done(leads=True, records=True)),
    "a release": ("a/b", "release", FRESH),
}


@cache
def _plan() -> dict[str, dict[str, dict[str, set[bool]]]]:
    """Per world, kind and status: whether the planner plans the kind for the assessments it names so."""
    found: dict[str, dict[str, dict[str, set[bool]]]] = {}
    for world, (repo, step, done) in WORLDS.items():
        kinds = found.setdefault(world, {kind: {} for kind in KINDS})
        for view, assessment in _views(repo, step):
            planned = plan.plan(view, assessment, CHAIN, done, now=AT, budget=100)
            wanted = {intent.kind for intent in planned.intents}
            status = "held" if planned.explanation.startswith("held:") else planned.explanation
            for kind, said in kinds.items():
                said.setdefault(status, set()).add(kind in wanted)
    return found


def _said(kind: str, status: str) -> str:
    """What the planner's own answers say of `kind` at `status` (`parity.PLANNED`)."""
    worlds = [world for world, (_, step, _) in WORLDS.items() if step == "ordinary" or kind in parity.RELEASE_KINDS]
    if kind == "ci_dispatch":  # the first start of an open cycle
        worlds = [world for world in worlds if WORLDS[world][2] is FRESH]
    answers = set().union(*(_plan()[world][kind].get(status, set()) for world in worlds))
    return {(True,): "plans", (False, True): "by_state"}.get(tuple(sorted(answers)), "forbids")


def test_every_status_of_the_planner_is_known() -> None:
    """A status the planner newly writes fails here: every text `plan._explain` names is one of those found."""
    found = {status for kinds in _plan().values() for said in kinds.values() for status in said}
    assert found == set(parity.STATUSES)
    ended = {"pull_"}  # of a closed or merged pull request, which gets no status
    texts = [
        node.value for node in ast.walk(ast.parse(inspect.getsource(plan._explain))) if isinstance(node, ast.Constant)
    ]
    named = {text for text in texts if isinstance(text, str) and " " not in text} - {
        "open",
        "off_route",
        "release",
        "clean",
        ",",
    }
    assert named - ended
    for text in named - ended - {"passed", "not_required"}:
        assert any(status.startswith(text.rstrip(":")) for status in found), text


def test_the_table_of_the_statuses_is_the_planners() -> None:
    assert set(parity.PLANNED) == set(KINDS) == set(parity.KINDS) - set(parity.NO_FACT)
    for kind, said in parity.PLANNED.items():
        assert {status: said[status] for status in parity.STATUSES} == {s: _said(kind, s) for s in parity.STATUSES}, (
            kind
        )
        assert set(said) == {*parity.STATUSES, *parity.UNDECIDED}


def test_a_status_that_decides_nothing_comes_with_no_intent_but_a_cancel() -> None:
    view, assessment = next(iter(_views("a/b", "ordinary")))
    back = replace(view, head_ref="main")
    for seen, given in ((view, None), (view, replace(assessment, head_sha=B)), (replace(view, base="x"), assessment)):
        planned = plan.plan(seen, given, CHAIN, FRESH, now=AT, budget=100)
        assert planned.explanation in parity.UNDECIDED
        assert {intent.kind for intent in planned.intents} == {"ci_cancel", "status"}
    assert plan.plan(back, assessment, CHAIN, FRESH, now=AT, budget=100).explanation in parity.UNDECIDED
    for kind, said in parity.PLANNED.items():
        assert {said[status] for status in parity.UNDECIDED} == {"plans" if kind == "ci_cancel" else "nothing"}


@pytest.mark.parametrize("shown", [True, False])
@pytest.mark.parametrize("status", [*parity.STATUSES, plan.PENDING, "a_status_nobody_knows"])
@pytest.mark.parametrize("name", KINDS)
def test_a_step_without_an_intent_is_a_difference_as_the_planner_says(name: str, status: str, shown: bool) -> None:
    """Every kind at every status, with the state it answers and without it. The planner had to record an order, a start
    or a cancel in a status in which it always plans it, or plans it for that state; a Ready, a return to draft or a
    merge it refuses is a difference as well, and one it had recorded before is none while it still wants it. At a held
    head no row keeps whether the pull request was to go back to draft."""
    kind = KINDS[name]
    before: Rows = {"runs": _both(-60, -55, first=30, dispatched=True)} if name == "ci_recover" else {}
    saw = "held:label" if status == "held" else status
    history = _history(name, before, kind.fact(5, A), saw=saw, state=None if shown else kind.absent)
    known = status in parity.STATUSES
    said = _said(name, status) if known else "nothing"
    if name in ("ci_recover", "ci_rerun"):  # nobody keeps who started a head again or re-ran it
        due = False
    elif name == "ci_cancel":
        due = shown and (said == "plans" or status == plan.PENDING)
    elif name in parity.RELEASE_KINDS:
        due = said == "forbids" or (known and shown and name != "draft_hold")
        due = due and (status != plan.HEAVY_ROWS or name == "draft_hold")
    else:
        due = said == "plans" or (said == "by_state" and shown)
    result, cause = _judged(name, history)[-1]
    assert (result == "unexplained") is due, cause
    assert result == ("unexplained" if due else "not_judged") or cause in ("light_not_green", "person_retry")


@pytest.mark.parametrize(("gap", "expected"), [(59, "agree"), (95, "unexplained"), (600, "unexplained")])
@pytest.mark.parametrize("name", parity.STARTS)
def test_a_start_is_one_act(name: str, gap: float, expected: str) -> None:
    """A workflow somebody else starts long after the other one completes no start, however long the intent waits."""
    runs = {"runs": (_run(50, ONE, 1, 5, dispatched=True), _run(51, TWO, 1 + gap, 700, dispatched=True))}
    found = _judged(name, _history(name, _intent(name), runs))
    assert found[0] == (expected, "matched" if expected == "agree" else "partly_followed")


def test_a_fix_of_the_other_review_is_no_step_recorded_before() -> None:
    """The planner records a fix once for each run of the review."""
    again = {"changes": (Change("closed", _at(-50)), Change("reopened", _at(-40)))}
    second = Review(2, A, _at(-30), "defects")
    first = {"intents": (Intent("fix_review", A, _at(-90)),), "reviews": (second,)}
    green = {"runs": _both(-250, -200)}
    history = _history("fix_review", first, again, green, KINDS["fix_review"].fact(5, A), saw="review2_defects")
    assert _judged("fix_review", history)[-1] == ("unexplained", "no_intent")
    same = replace(history, reviews=tuple(review for review in history.reviews if review != second))
    assert _judged("fix_review", same)[-1] == ("not_judged", "recorded_once")


@pytest.mark.parametrize("name", ["review_1", "review_2"])
def test_an_invalid_review_is_a_missing_one(name: str) -> None:
    """The planner gives the review it orders after an invalid one the name of the first order: no second record."""
    assert facts._review("invalid") == "missing"
    run = int(name[-1])
    for reviews in ((), (Review(run, A, _at(-60), "invalid"),)):
        first = {
            "intents": (Intent(name, A, _at(-90)),),
            "reviews": reviews,
            "changes": (Change("closed", _at(-50)), Change("reopened", _at(-40))),
        }
        history = _history(name, first, KINDS[name].fact(5, A))
        assert _judged(name, history)[-1] == ("not_judged", "recorded_once"), reviews
        alone = replace(history, intents=tuple(intent for intent in history.intents if intent.kind != name))
        assert _judged(name, alone)[-1] == ("unexplained", "no_intent"), reviews


def test_a_fix_long_before_the_red_check_is_no_agreement() -> None:
    """Without a kept red run only the planner's status says since when a light check was red."""
    red: Rows = {"intents": (Intent("status", A, AT, detail={"description": "light_failed"}),)}
    for minutes, expected in (
        (-1, [("agree", "matched")]),
        (-300, [("not_judged", "planner_waited"), ("not_judged", "state_not_kept")]),
    ):
        history = _history(
            "fix_checks", red, _intent("fix_checks"), _job("fix_checks")(minutes, A), saw="light_pending", state={}
        )
        assert _judged("fix_checks", replace(history, platform_runs=True, light=(), runs=None)) == expected


def test_a_review_2_before_green_light_checks() -> None:
    """Explained only where a run and the planner's status both say that the checks were not green."""
    going = {"runs": (_run(1, ONE, -50, -40), _run(2, TWO, -50, 20))}
    red = {"runs": (_run(1, ONE, -50, -40), _run(2, TWO, -50, -40, "failure"))}
    missing = {"runs": (_run(1, ONE, -50, -40),)}
    again = {"runs": (*_both(-50, -40), _run(2, TWO, -50, 20, attempt=2))}
    for rows, saw, expected in (
        (going, "light_pending", ("explained", "light_not_green")),
        (red, "light_failed", ("explained", "light_not_green")),
        (going, "review2_missing", ("unexplained", "no_intent")),  # the planner saw them green and had to order it
        (missing, "light_missing", ("not_judged", "planner_waited")),
        (again, "light_pending", ("not_judged", "planner_waited")),
    ):
        seen = Intent("status", A, _at(-5000), detail={"description": saw})
        history = History(
            head=A, intents=(seen,), reviews=(Review(1, A, _at(-300)), Review(2, A, AT)), light=(ONE, TWO), **rows
        )
        assert _judged("review_2", history) == [expected], saw


def test_a_fix_of_red_checks_follows_their_one_retry() -> None:
    """Without a person's retries the planner re-runs first, and orders the fix only once the re-run had its time,
    however soon it is red again: no assessor says that a red run is newer than the re-run."""
    again: Rows = {"runs": (_run(2, TWO, -250, -8, "failure", attempt=2),)}
    left: Rows = {"changes": (Change("head", _at(5.5), A, B),)}

    def asked(minutes: float, mode: str) -> Rows:
        return {"intents": (Intent("ci_rerun", A, _at(minutes), mode),)}

    for more, expected in (
        ({}, "state_not_kept"),
        (again, "state_not_kept"),  # a second attempt nobody recorded a re-run for: the planner would re-run first
        (_merge(again, asked(-10, "shadow"), left), "between_passes"),  # within the wait, though red again
        (_merge(again, asked(-60, "shadow"), left), "no_intent"),
        (asked(-60, "shadow"), "no_intent"),
        (_merge(asked(-10, "shadow"), left), "between_passes"),
        (_merge(asked(-60, "live"), left), "between_passes"),  # sent within the hour, and the wait begins then
        (_merge(asked(-100, "live"), left), "no_intent"),
    ):
        history = _history("fix_checks", KINDS["fix_checks"].fact(5, A), more, person_retries=False)
        assert [cause for _, cause in _judged("fix_checks", history)] == [expected], more


@pytest.mark.parametrize("red_again", [False, True])
def test_the_planner_keeps_its_wait_after_a_re_run(red_again: bool) -> None:
    """What the test above rests on, asked of the assessor and the planner."""
    given = {"held": False, "conflict": False, "draft": True, "wait": "", "admin": True, "after": False}
    given |= {"both": True, "fine": True, "review1": "clean", "review2": "missing", "light": "failed", "rows": False}
    view, found = _view("a/b", "ordinary", given), replace(_assessed(given), light_timed_out=False)
    assert not found.light_red_after_rerun
    assert found.light_rerunnable
    key = plan.intent_key("a/b", 7, A, "ci_rerun")
    done = Done(keys=frozenset({key}), rerun_at=AT, light_seen=red_again)
    for seconds, wanted in ((-1, False), (0, True), (1, True)):
        now = AT + parity.RERUN_WAIT + timedelta(seconds=seconds)
        kinds = {intent.kind for intent in plan.plan(view, found, CHAIN, done, now=now, budget=100).intents}
        assert ("fix_checks" in kinds) is wanted, seconds


def _clean(minutes: float) -> Rows:
    return {"reviews": (Review(1, A, _at(minutes)),)}


def _flawed(run: int, minutes: float) -> Rows:
    return {"reviews": (Review(run, A, _at(minutes), "defects"),)}


def _red(minutes: float) -> Rows:
    return {"runs": _both(-250, minutes, "failure")}


def _green(minutes: float) -> Rows:
    return {"runs": _both(-250, minutes)}


def _restart(**more: str) -> Rows:
    """A start after a time limit at minute 0: the first of a head, or with `plan.PROVEN` the further one."""
    detail = {"cycle": "0", "records": "true", "reason": "time_limit", **more}
    return {"intents": (Intent("ci_recover", A, _at(0), detail=detail),)}


@dataclass(frozen=True)
class Begin:
    """What makes the state of an order stand from minute 0 on."""

    kind: str
    rows: Rows
    early: timedelta = timedelta()
    """How far before it the clocks may show an answer to it."""
    wait: timedelta = timedelta()
    """What the planner still waits for then."""
    person: bool = True
    saw: str = ""


BEGINS: dict[str, Begin] = {
    "review_1: the head": Begin("review_1", {"changes": (Change("head", _at(0), C, A),)}, parity.CLOCKS),
    "review_1: an invalid one": Begin("review_1", {"reviews": (Review(1, A, _at(0), "invalid"),)}),
    "review_2: the clean Review 1": Begin("review_2", _merge(_green(-200), _clean(0))),
    "review_2: a Review 1 clean again": Begin(
        "review_2", _merge(_green(-200), _clean(-90), _flawed(1, -60), _clean(0))
    ),
    "review_2: the green light checks": Begin("review_2", _merge(CLEAN, _green(0)), parity.CLOCKS),
    "review_2: green after red": Begin(
        "review_2",
        _merge(CLEAN, _red(-100), {"runs": tuple(replace(run, attempt=2) for run in _green(0)["runs"])}),
        parity.CLOCKS,
    ),
    "review_2: an invalid one": Begin("review_2", _merge(GREEN, {"reviews": (Review(2, A, _at(0), "invalid"),)})),
    "fix_review: Review 1": Begin("fix_review", _flawed(1, 0)),
    "fix_review: Review 2": Begin("fix_review", _merge(GREEN, _flawed(2, 0)), saw="review2_defects"),
    "fix_checks: the red light check": Begin("fix_checks", _merge(CLEAN, _red(0)), parity.CLOCKS),
    "fix_checks: the clean Review 1": Begin("fix_checks", _merge(_clean(0), _red(-100))),
    "fix_checks: the re-run": Begin(
        "fix_checks",
        _merge(CLEAN, _red(-100), {"intents": (Intent("ci_rerun", A, _at(0)),)}),
        parity.PASS,
        parity.RERUN_WAIT,
        person=False,
    ),
    # red before: the planner may wait for the proof of a further start, and the comparison ended the wait before that
    "fix_checks: the second start": Begin(
        "fix_checks",
        _merge(CLEAN, _red(-100), _restart()),
        parity.PASS,
        timedelta(seconds=plan.RERUN_WAIT_SECONDS + plan.CI_WAIT_SECONDS),
        person=False,
    ),
    "fix_checks: the further start": Begin(
        "fix_checks",
        _merge(CLEAN, _red(-100), _restart(**{plan.PROVEN: AT.isoformat()})),
        parity.PASS,
        parity.RERUN_WAIT,
        person=False,
    ),
    "fix_checks: the missing rows": Begin(
        "fix_checks", _merge(CLEAN, _green(0)), parity.CLOCKS, person=False, saw=plan.HEAVY_ROWS
    ),
    "review_2: the rows": Begin(
        "review_2",
        _merge(
            GREEN,
            {
                "intents": tuple(
                    Intent("status", A, _at(minutes), detail={"description": text})
                    for minutes, text in ((-90, plan.HEAVY_ROWS), (0, "review2_missing"))
                )
            },
        ),
        parity.PASS,
    ),
    "conflict: GitHub's word": Begin("conflict", {"changes": (Change("mergeable", _at(0), "clean", "conflict"),)}),
}
"""Since when the state of every order stands (`parity`, "The states")."""
SECOND = timedelta(seconds=1)


def test_every_order_has_its_begin() -> None:
    assert {begin.kind for begin in BEGINS.values()} == set(parity.ORDERS)


@pytest.mark.parametrize("step", [-1, 0, 1])
@pytest.mark.parametrize("name", BEGINS)
def test_a_job_answers_a_later_intent_only_from_the_begin_of_its_state(name: str, step: int) -> None:
    """Less a pass of the coordinator, whose rows have the time their pass began: it saw the state right after it. No
    job names a head before the pull request had it."""
    begin = BEGINS[name]
    early = begin.early + (timedelta() if name == "review_1: the head" else parity.BEGAN)
    rows: Rows = {
        "jobs": ((begin.kind, A, AT - early + step * SECOND),),
        "intents": (Intent(begin.kind, A, _at(20)),),
    }
    history = _history(begin.kind, begin.rows, rows, saw=begin.saw, state={}, person_retries=begin.person)
    found = _judged(begin.kind, history)
    assert (("agree", "matched") in found) is (step >= 0)
    assert step >= 0 or found[-1] == ("unexplained", "nothing_followed")


@pytest.mark.parametrize("step", [-1, 0, 1])
@pytest.mark.parametrize("name", [name for name in BEGINS if "invalid" not in name])
def test_an_order_without_an_intent_is_a_difference_only_after_a_pass_of_its_state(name: str, step: int) -> None:
    """The pass begins once the planner waits for nothing any more, and ends when the pull request leaves the head. An
    invalid review is an answer itself, and only the first one of a stay can lack its intent."""
    begin = BEGINS[name]
    left = AT + begin.wait + parity.PASS + step * SECOND
    rows: Rows = {"jobs": ((begin.kind, A, left - 2 * SECOND),), "changes": (Change("head", left, A, B),)}
    history = _history(begin.kind, begin.rows, rows, saw=begin.saw, state={}, person_retries=begin.person)
    expected = ("not_judged", "between_passes") if step < 0 else ("unexplained", "no_intent")
    assert _judged(begin.kind, history) == [expected]


@pytest.mark.parametrize("step", [-1, 0, 1])
@pytest.mark.parametrize("name", ["ci_dispatch", "ci_cancel", *parity.RELEASE_KINDS])
def test_a_step_without_an_intent_is_a_difference_only_after_a_pass_of_its_state(name: str, step: int) -> None:
    """As above for the other kinds the kept rows can prove, each from what begins its state."""
    fact, long = 5.0, timedelta(minutes=5) - parity.PASS - step * SECOND
    since = AT + long
    state: Rows = {"changes": (Change("draft", since, *(("true", "false")[:: -1 if name == "ready" else 1])),)}
    if name == "ci_dispatch":
        state = {"reviews": (Review(1, A, since),)}
    elif name == "ci_cancel":
        state = {"changes": (Change("head", since, C, A), Change("head", _at(5), A, B))}
    found = _judged(name, _history(name, KINDS[name].fact(fact, A), state=state))
    due = ("not_judged", "send_back_not_kept") if name == "draft_hold" else ("unexplained", "no_intent")
    assert found[-1] == (("not_judged", "between_passes") if step < 0 else due)


@pytest.mark.parametrize("step", [-1, 0, 1])
@pytest.mark.parametrize("name", ["fix_checks", "conflict", "review_1"])
def test_an_order_right_before_the_pull_request_closed_may_be_the_one_recorded_after_it_reopened(
    name: str, step: int
) -> None:
    """The planner had a pass to record it in the first stay, or it had none and records the step in the second one."""
    rows: Rows = {
        "jobs": ((name, A, AT - parity.PASS - step * SECOND),),
        "changes": (Change("closed", AT, "open", "closed"), Change("reopened", _at(30), "closed", "open")),
        "intents": (Intent(name, A, _at(31)),),
    }
    state: Rows = {}
    if name == "conflict":
        state = {"changes": (Change("mergeable", _at(-90), "clean", "conflict"),)}
    elif name == "fix_checks":
        state = _merge(CLEAN, _red(-90))
    expected = ("unexplained", "nothing_followed") if step >= 0 else ("not_judged", "between_passes")
    assert _judged(name, _history(name, state, rows, state={}, person_retries=True))[-1] == expected
    if name == "fix_checks":  # the planner's wait after a re-run belongs to the pass it needs
        asked = Intent("ci_rerun", A, AT - parity.RERUN_WAIT - parity.PASS - step * SECOND)
        again: Rows = {"intents": (asked,), "jobs": ((name, A, _at(-10)),)}
        rows = {key: value for key, value in rows.items() if key != "jobs"}
        assert _judged(name, _history(name, state, rows, again, state={}, person_retries=False))[-1] == expected


@pytest.mark.parametrize(
    ("begun", "ended", "reviewed", "before", "expected"),
    [
        (-60, 5, -100, 0.5, ("not_judged", "between_passes")),
        (-60, 5, -100, 1, ("unexplained", "nothing_followed")),  # the planner had a pass to record it
        (-0.4, 5, -100, 0.5, ("unexplained", "nothing_followed")),  # no run was going yet
        (-60, 32, -100, 0.5, ("not_judged", "between_passes")),  # the intent knew the red job as well
        (-60, 5, -0.4, 0.5, ("unexplained", "nothing_followed")),  # no Review 1 was clean yet
    ],
)
def test_a_red_job_shows_the_check_red_before_its_run_ended(
    begun: float, ended: float, reviewed: float, before: float, expected: tuple[str, str]
) -> None:
    rows: Rows = {
        "reviews": (Review(1, A, _at(reviewed), "no_defect"),),
        "runs": _both(begun, ended, "failure"),
        "jobs": (("fix_checks", A, _at(-before)),),
        "changes": (Change("closed", AT, "open", "closed"), Change("reopened", _at(30), "closed", "open")),
        "intents": (Intent("fix_checks", A, _at(31)),),
    }
    assert _judged("fix_checks", _history("fix_checks", {}, rows, state={}, person_retries=True))[-1] == expected


CLOSE: Rows = {"changes": (Change("closed", AT, "open", "closed"), Change("reopened", _at(30), "closed", "open"))}


@pytest.mark.parametrize(
    ("kept", "before", "reviewed", "expected"),
    [
        ({"runs": None}, 0.5, -100, ("not_judged", "between_passes")),
        ({"runs": None, "light": ()}, 0.5, -100, ("not_judged", "between_passes")),
        ({"platform_runs": True}, 0.5, -100, ("not_judged", "between_passes")),
        ({"runs": _both(-60, 0.2, "cancelled")}, 0.5, -100, ("not_judged", "between_passes")),  # by the close
        ({"light": ()}, 1, -100, ("unexplained", "nothing_followed")),  # the planner had a pass to record it
        ({"light": ()}, 0.5, 10, ("unexplained", "nothing_followed")),  # no Review 1 was clean yet
        ({"runs": None}, 1, -100, ("not_judged", "mirror_not_current")),  # nobody knows whether one was green
        ({"runs": _both(-60, 0.2)}, 0.5, -100, ("unexplained", "nothing_followed")),  # no run was red
    ],
)
def test_a_fix_right_before_the_close_is_not_judged_where_no_run_says_since_when_the_check_was_red(
    kept: dict[str, Any], before: float, reviewed: float, expected: tuple[str, str]
) -> None:
    """The planner still saw the check running, and named it red only after the pull request was reopened."""
    rows: Rows = {
        "reviews": (Review(1, A, _at(reviewed), "no_defect"),),
        "jobs": (("fix_checks", A, _at(-before)),),
        "intents": (Intent("fix_checks", A, _at(31)),),
    }
    seen = _seen((-90, "light_pending"), (31, "light_failed"))
    history = _history("fix_checks", CLOSE, rows, seen, saw=None, state={}, person_retries=True)
    assert _judged("fix_checks", replace(history, **kept))[-1] == expected


@pytest.mark.parametrize(
    ("said", "expected"),
    [
        ((-2.5, plan.PENDING), ("not_judged", "between_passes")),
        ((-2, plan.PENDING), ("unexplained", "nothing_followed")),  # a pass with an assessment after the job
        (None, ("unexplained", "nothing_followed")),
    ],
)
@pytest.mark.parametrize("name", ["fix_checks", "conflict", "review_1"])
def test_an_order_given_while_the_planner_had_no_assessment_until_the_close_may_be_the_one_recorded_later(
    name: str, said: tuple[float, str] | None, expected: tuple[str, str]
) -> None:
    """Three minutes before the close; an assessment that came back before it gave the planner a pass."""
    state: Rows = _merge(CLEAN, _red(-90)) if name == "fix_checks" else {}
    if name == "conflict":
        state = {"changes": (Change("mergeable", _at(-90), "clean", "conflict"),)}
    rows: Rows = {"jobs": ((name, A, _at(-3)),), "intents": (Intent(name, A, _at(31)),)}
    first = (-80.0, KINDS[name].saw)
    seen = _seen(first, *(() if said is None else (said, (30.5, KINDS[name].saw))))
    history = _history(name, state, CLOSE, rows, seen, saw=None, state={}, person_retries=True)
    assert _judged(name, history)[-1] == expected
    back = replace(history, intents=(*history.intents, *_seen((-0.5, "light_pending"))["intents"]))
    assert _judged(name, back)[-1] == ("unexplained", "nothing_followed")


RED_THEN_ROWS: Rows = {
    **CLEAN,
    "runs": (
        *_both(-100, -60, "failure"),
        *(replace(run, attempt=2) for run in _both(-100, 20)),
    ),
    "intents": (
        Intent("status", A, _at(-59.5), detail={"description": "light_failed"}),
        Intent("fix_checks", A, _at(-59.5)),
        Intent("status", A, _at(21), detail={"description": plan.HEAVY_ROWS}),
        Intent("fix_checks", A, _at(21)),
    ),
}
"""A red light check, its re-run by a person, and the rows of the heavy runs that then miss: two fixes of one head."""


@pytest.mark.parametrize(
    ("jobs", "expected"),
    [
        ((-55, 25), ["agree", "agree"]),
        ((-55, 20.5), ["agree", "agree"]),
        ((-55,), ["agree", "unexplained"]),
        ((-59.8,), ["agree", "unexplained"]),
        ((25,), ["unexplained", "agree"]),
        ((20.5,), ["unexplained", "agree"]),
        ((25, 45), ["agree", "agree"]),  # red once more: the planner records the fix of a red check once
    ],
)
def test_a_fix_for_the_rows_of_the_heavy_runs_answers_no_red_light_check(
    jobs: tuple[float, ...], expected: list[str]
) -> None:
    rows: Rows = {"jobs": tuple(("fix_checks", A, _at(minutes)) for minutes in jobs)}
    if 45 in jobs:
        rows["runs"] = (_run(1, ONE, -100, 40, "failure", attempt=3),)
        rows["intents"] = (Intent("status", A, _at(41), detail={"description": "light_failed"}),)
    history = _history("fix_checks", RED_THEN_ROWS, rows, state={}, saw="light_pending")
    assert [result for result, _ in _judged("fix_checks", history)] == expected


def test_the_reasons_of_a_refused_row_change_no_judgement() -> None:
    """`heavy_test_rows:ignore_own_task` is the status of the missing rows, whose fix the planner orders as well."""
    named = f"{plan.HEAVY_ROWS}:ignore_own_task"
    found = [_judged("fix_checks", _history("fix_checks", RED_THEN_ROWS, state={}, saw=saw)) for saw in
             (plan.HEAVY_ROWS, named)]  # fmt: skip
    assert found[0] == found[1]
    view = parity._views(_history("fix_checks", CLEAN, state={}, saw=named), A)
    assert [text for _, _, text in view] == [plan.HEAVY_ROWS]


@pytest.mark.parametrize("begins", ["light_failed", plan.HEAVY_ROWS])
def test_a_fix_whose_state_gave_way_to_the_other_ones_is_explained(begins: str) -> None:
    ends = "light_failed" if begins == plan.HEAVY_ROWS else plan.HEAVY_ROWS
    turned = {"intents": (Intent("status", A, _at(30), detail={"description": ends}),)}
    state = _merge(CLEAN, _red(-90) if begins == "light_failed" else _green(-90))
    history = _history("fix_checks", _intent("fix_checks"), turned, state=state, saw=begins)
    assert _judged("fix_checks", history) == [("explained", "state_ended")]


@pytest.mark.parametrize(
    ("second", "again", "left", "expected"),
    [
        ("failure", (ONE, TWO), None, ("agree", "matched")),
        ("failure", (ONE,), None, ("unexplained", "partly_followed")),
        ("failure", (TWO,), None, ("unexplained", "partly_followed")),
        ("failure", (ONE,), 6.0, ("explained", "head_left")),
        ("failure", (TWO,), 6.0, ("unexplained", "partly_followed")),
        ("failure", (ONE,), 4.0, ("agree", "matched")),
        ("success", (ONE,), None, ("agree", "matched")),
        (None, (ONE,), None, ("agree", "matched")),
    ],
)
def test_a_re_run_waits_for_the_runs_still_going_and_takes_the_red_ones(
    second: str | None, again: tuple[str, ...], left: float | None, expected: tuple[str, str]
) -> None:
    """The second workflow still went when the re-run was recorded and ended five minutes later (`runs.going`)."""
    runs = (_run(1, ONE, -90, -10, "failure"), _run(2, TWO, -90, 5, second))
    more = tuple(_run(1 + (ONE, TWO).index(file), file, -90, 3.5, attempt=2) for file in again)
    moved: Rows = {} if left is None else {"changes": (Change("head", _at(left), A, B),)}
    history = _history("ci_rerun", _intent("ci_rerun"), {**CLEAN, "runs": (*runs, *more)}, moved, state={})
    assert _judged("ci_rerun", history) == [expected]


ENDED: dict[str, tuple[str, Rows]] = {
    "the runs had been red since": ("review_2", _merge(CLEAN, _green(-200), {"runs": _both(-60, -30, "failure", 5)})),
    "a run was going since": ("review_2", _merge(CLEAN, _green(-200), {"runs": _both(-60, 40, first=5)})),
    "the review had defects since": ("review_2", _merge(GREEN, _flawed(1, -30))),
    "GitHub had reported no conflict since": (
        "conflict",
        {
            "changes": (
                Change("mergeable", _at(-90), "clean", "conflict"),
                Change("mergeable", _at(-30), "conflict", "x"),
            )
        },
    ),
}


@pytest.mark.parametrize("name", ENDED)
def test_a_job_of_a_state_that_ended_before_the_intent_proves_nothing(name: str) -> None:
    kind, rows = ENDED[name]
    more: Rows = {"jobs": ((kind, A, _at(-80)),), "intents": (Intent(kind, A, AT),)}
    found = _judged(kind, _history(kind, rows, more, state={}, saw="assessment_pending"))
    assert found[-1] == ("not_judged", "state_not_kept")


@pytest.mark.parametrize(("status", "kind"), [("review2_missing", "review_2"), ("conflict", "conflict")])
def test_a_job_is_of_the_state_the_planners_status_shows_where_no_other_row_does(status: str, kind: str) -> None:
    """Its status may lie a pass and the clocks after the begin of the state, and a pass of the coordinator before it;
    one that decides nothing ends none."""
    seen = {
        "intents": (
            *(Intent("status", A, _at(m), detail={"description": s}) for m, s in ((-9, status), (-5, plan.PENDING))),
            Intent(kind, A, AT),
        )
    }
    for minutes, expected in ((-12.1, "not_judged"), (-12, "agree"), (-11.9, "agree")):
        history = _history(kind, seen, _job(kind)(minutes, A), state={}, saw="review1_missing")
        assert _judged(kind, history)[-1][0] == expected, minutes


EVENTS: dict[str, Rows] = {
    "review_1": {"reviews": (Review(1, A, _at(4.5)),)},
    "review_2": {"reviews": (Review(2, A, _at(4.5)),)},
    "run": {"runs": (_run(70, ONE, -20, 4.5),)},
    "mergeable": {"changes": (Change("mergeable", _at(4.5), "conflict", "clean"),)},
    **{hold: {"lifted": ((hold, _at(4.5)),)} for hold in (parity.PERSON, parity.EARLIER)},
}


@pytest.mark.parametrize("what", EVENTS)
@pytest.mark.parametrize("status", parity.STATUSES)
@pytest.mark.parametrize("name", ["ready", "merge_request"])
def test_only_what_can_end_a_refusal_leaves_its_pass(name: str, status: str, what: str) -> None:
    """A Ready or a merge half a minute after something else ended: the refusal stood before it and after it. Nobody
    keeps when the rows of the heavy runs came, which may have been right before it."""
    saw = "held:label" if status == "held" else status
    history = _history(name, EVENTS[what], KINDS[name].fact(5, A), saw=saw)
    ends = status == plan.HEAVY_ROWS or what in parity.LIFTS.get(status, tuple(EVENTS))
    assert _judged(name, history) == [("not_judged", "between_passes") if ends else ("unexplained", "no_intent")]


@pytest.mark.parametrize(("minutes", "expected"), [(-2, True), (-4, False)])
def test_a_fix_for_the_rows_may_come_while_the_head_had_no_assessment(minutes: float, expected: bool) -> None:
    """The planner saw no state of the head for three passes and then the missing rows: a fix given meanwhile, or a pass
    before, is the one it orders then."""
    said = ((-60, "light_pending"), (-2.5, plan.PENDING), (0, plan.HEAVY_ROWS))
    seen = tuple(Intent("status", A, _at(at), detail={"description": text}) for at, text in said)
    rows = _merge(CLEAN, _green(-5), {"jobs": (("fix_checks", A, _at(minutes)),)})
    history = _history("fix_checks", {"intents": (Intent("fix_checks", A, AT), *seen)}, rows, state={}, saw=None)
    assert (("agree", "matched") in _judged("fix_checks", history)) is expected


@pytest.mark.parametrize("ended", [-0.2, 0.8, 2])
@pytest.mark.parametrize(("minutes", "expected"), [(-0.7, True), (-5, False)])
def test_a_fix_of_a_red_job_before_its_run_ended_is_the_one_of_the_next_pass(
    minutes: float, ended: float, expected: bool
) -> None:
    """The coordinator orders the fix of the red job, the planner sees it in its next pass, and only then does GitHub
    end the run. An order from long before that pass is of another state."""
    said = ((-60, "light_pending"), (0, "light_failed"))
    seen = tuple(Intent("status", A, _at(at), detail={"description": text}) for at, text in said)
    runs = (_run(1, ONE, -90, ended, "failure"), _run(2, TWO, -90, -30))
    rows: Rows = {**CLEAN, "runs": runs, "jobs": (("fix_checks", A, _at(minutes)),)}
    left: Rows = {"changes": (Change("head", _at(10), A, B),)}
    planned: Rows = {"intents": (Intent("fix_checks", A, AT), *seen)}
    history = _history("fix_checks", planned, rows, left, state={}, saw=None)
    assert (("agree", "matched") in _judged("fix_checks", history)) is expected


@pytest.mark.parametrize("claimed", [None, 5.0])
def test_a_write_of_the_hub_belongs_to_the_stay_it_was_claimed_in(claimed: float | None) -> None:
    """The hub looks at the pull request anew right before it writes, so its Ready after a reopening is its own."""
    away: Rows = {"changes": (Change("closed", _at(3), "open", "closed"), Change("reopened", _at(4), "closed", "open"))}
    intent = Intent("ready", A, AT, "live", outcomes=frozenset({"done"}))
    intent = replace(intent, claimed=None if claimed is None else _at(claimed))
    found = _judged("ready", _history("ready", {"intents": (intent,)}, away, KINDS["ready"].fact(5.1, A)))
    assert (("agree", "own_write") in found) is (claimed is not None)


@pytest.mark.parametrize("name", ["ready", "merge_request"])
def test_the_rows_may_have_come_while_the_head_had_no_assessment(name: str) -> None:
    pending = {"intents": (Intent("status", A, _at(3), detail={"description": plan.PENDING}),)}
    history = _history(name, pending, KINDS[name].fact(5, A), saw=plan.HEAVY_ROWS)
    assert _judged(name, history) == [("not_judged", "between_passes")]


@pytest.mark.parametrize("step", [-1, 0, 1])
@pytest.mark.parametrize("name", ["ready", "merge_request"])
def test_the_end_of_a_light_run_is_known_only_after_the_clocks(name: str, step: int) -> None:
    """GitHub's time of the end lies before the hub's: the pass of the refusal begins once the hub can have it."""
    ended = AT + timedelta(minutes=5) - parity.CLOCKS - parity.PASS - step * SECOND
    rows: Rows = {"runs": (replace(_run(70, ONE, -20, 0), ended=ended),)}
    history = _history(name, rows, KINDS[name].fact(5, A), saw="light_pending")
    assert _judged(name, history) == [("not_judged", "between_passes") if step < 0 else ("unexplained", "no_intent")]


def test_what_ends_a_status_is_the_planners() -> None:
    """Whatever brings the planner's status further on is named for the status it ends (`parity.LIFTS`)."""
    other = {
        "review_1": ("review1", ("clean", "defects", "missing")),
        "review_2": ("review2", ("clean", "defects", "missing")),
        "run": ("light", tuple(LIGHT)),
        "mergeable": ("conflict", (False, True)),
    }
    step = routes.Step("ordinary", needs_person=False, explanation="ordinary")

    @cache
    def said(values: tuple[tuple[str, Any], ...]) -> str:
        given = dict(values)
        return parity._named(plan._explain(_view("a/b", "ordinary", given), step, _assessed(given)))

    named: dict[str, set[str]] = {}
    for given in _givens():
        before = said(tuple(given.items()))
        freed = said(tuple({**given, "wait": ""}.items()))
        if parity.STATUSES.index(freed) > parity.STATUSES.index(before):  # only the hold it names can end it
            named.setdefault(before, set()).add(given["wait"])
        for what, (key, values) in other.items():
            for value in values:
                after = said(tuple({**given, key: value}.items()))
                if parity.STATUSES.index(after) > parity.STATUSES.index(before):
                    named.setdefault(before, set()).add(what)
    for status, found in named.items():
        assert found <= {*parity.LIFTS.get(status, tuple(EVENTS)), *(("review_1",) if status == "held" else ())}, status
    assert named["review2_defects"] == {"review_2"}
    assert named["light_failed"] == {"run"}
    assert [named[hold] for hold in (parity.PERSON, parity.EARLIER)] == [{parity.PERSON}, {parity.EARLIER}]


TURNS = {"ready": "review1_defects", "draft_hold": "review1_missing", "merge_request": "review2_defects"}


@pytest.mark.parametrize("name", parity.RELEASE_KINDS)
def test_a_step_the_planners_status_had_come_to_refuse_answers_no_earlier_intent(name: str) -> None:
    """The hub's executor reads the same conditions and refuses the step then. Only what stood for a pass proves it, and
    a status that allows the step again lets the intent stand: the planner records a merge once."""

    def seen(*texts: tuple[float, str]) -> Rows:
        return {"intents": tuple(Intent("status", A, _at(m), detail={"description": text}) for m, text in texts)}

    kind, turned = KINDS[name], (1, TURNS[name])
    ends = name == "merge_request"  # within the hour the merge ends the pull request at the head
    for minutes, more, expected in (
        (90, seen(turned), [("explained", "state_ended"), ("unexplained", "no_intent")]),
        (2, seen(turned), [("explained", "head_left" if ends else "state_ended"), ("unexplained", "no_intent")]),
        (1.9, seen(turned), [("not_judged", "between_passes")]),
        (90, seen(turned, (89, plan.PENDING)), [("not_judged", "between_passes")]),
        (90, seen(turned, (30, kind.saw)), [("agree", "matched")]),
        (90, seen(turned, (89.9, kind.saw)), [("agree", "matched")]),
        (0.5, seen(turned), [("agree", "matched")]),
    ):
        found = _judged(name, _history(name, _intent(name), more, kind.fact(minutes, A)))
        assert found == expected, (minutes, more)


def test_a_merge_after_a_review_2_with_defects_is_the_executors_refusal_too() -> None:
    """Also where Review 2 follows the merge: the conditions the executor reads are the assessor's."""
    given = {"held": False, "conflict": False, "draft": False, "wait": "", "admin": True, "after": True}
    given |= {"both": True, "fine": True, "review1": "clean", "light": "passed", "rows": False}
    allowed = {state: _assessed({**given, "review2": state}).merge_allowed for state in ("missing", "defects", "clean")}
    assert allowed == {"missing": True, "defects": False, "clean": True}


def test_a_ready_the_planner_saw_before_the_reader_kept_it_still_answers_its_intent() -> None:
    """A status that says that the pull request has left draft refuses no Ready."""
    seen = {"intents": (Intent("status", A, _at(1), detail={"description": "merge_allowed"}),)}
    assert _judged("ready", _history("ready", _intent("ready"), seen, _draft(False)(4, A))) == [("agree", "matched")]


@pytest.mark.parametrize(
    ("texts", "expected"),
    [
        (((30, "conflict"),), ("explained", "state_ended")),
        (((60, "conflict"),), ("explained", "state_ended")),
        (((61, "conflict"),), ("unexplained", "nothing_followed")),
        (((30, "conflict"), (40, "review1_missing")), ("unexplained", "nothing_followed")),
        (((30, "conflict"), (40, "review1_missing"), (100, "conflict")), ("explained", "state_ended")),
        (((30, "conflict"), (40, "review1_missing"), (101, "conflict")), ("unexplained", "nothing_followed")),
        (((30, plan.PENDING),), ("unexplained", "nothing_followed")),
    ],
)
def test_an_intent_whose_state_ended_within_the_hour_is_explained(
    texts: tuple[tuple[float, str], ...], expected: tuple[str, str]
) -> None:
    """Unless the planner allowed the step again for as long as an intent can run; never a write the hub carried out."""
    seen = {"intents": tuple(Intent("status", A, _at(m), detail={"description": text}) for m, text in texts)}
    assert _judged("review_1", _history("review_1", _intent("review_1"), seen)) == [expected]
    turned = {"intents": (Intent("status", A, _at(30), detail={"description": "review1_defects"}),)}
    done = _history("ready", _intent("ready", "done"), turned)
    assert _judged("ready", done) == [("unexplained", "nothing_followed")]


def _seen(*texts: tuple[float, str]) -> Rows:
    return {"intents": tuple(Intent("status", A, _at(m), detail={"description": text}) for m, text in texts)}


def _others(name: str) -> list[str]:
    """What may stand between two equal statuses that allow the step without an end of the time it was allowed: no
    assessment, and every other status that allows it. The rows of the heavy runs are another step (`_for_rows`)."""
    allowing = [text for text in parity.STATUSES if parity.PLANNED[name][text] in (parity.PLANS, parity.BY_STATE)]
    return [plan.PENDING, *(text for text in allowing if text != plan.HEAVY_ROWS)]


@pytest.mark.parametrize("name", [name for name in KINDS if name != "ci_cancel"])
def test_a_step_stays_allowed_across_every_status_that_does_not_refuse_it(name: str) -> None:
    """Refused after half an hour and allowed again ten minutes later, but never for more than forty minutes under one
    status: only a status that refuses the step, or the departure from the head, ends the time it was allowed."""
    saw, refused = KINDS[name].saw, "review1_missing" if name == "draft_hold" else "held:label"
    for other in _others(name):
        for end, expected in (
            (100, ("explained", "state_ended")),
            (101, _nothing(name)),
            (610, _nothing(name)),
        ):
            between = [(m + n, text) for m in range(80, end, 40) for n, text in enumerate((other, saw))]
            left: Rows = {"changes": (Change("head", _at(end), A, B),)}
            for more, ends in product((between, [(50, other)]), (left, _seen((end, refused)))):
                seen = _seen((30, refused), (40, saw), *more)
                assert _judged(name, _history(name, _intent(name), seen, ends)) == [expected], (other, end, more)


REFUSING = {"ready": ("review1_missing", "conflict"), "draft_hold": ("review1_missing", "conflict")}
REFUSING["merge_request"] = ("review2_defects", "conflict")


@pytest.mark.parametrize("name", parity.RELEASE_KINDS)
def test_a_step_stays_refused_across_every_status_that_does_not_allow_it(name: str) -> None:
    """The refusal had stood for far longer than a pass, whatever its newest status is; without an assessment at the
    time of the step nothing says that it still did."""
    first, second = REFUSING[name]
    for other in (second, plan.PENDING):
        seen = _seen((1, first), (89, other), (89.5, first))
        found = _judged(name, _history(name, _intent(name), seen, KINDS[name].fact(90, A)))
        assert found == [("explained", "state_ended"), ("unexplained", "no_intent")], other
    seen = _seen((1, first), (89.5, plan.PENDING))
    found = _judged(name, _history(name, _intent(name), seen, KINDS[name].fact(90, A)))
    assert found == [("not_judged", "between_passes")]


@pytest.mark.parametrize("name", [*parity.ORDERS, "ci_dispatch", *parity.RELEASE_KINDS])
def test_the_planner_had_a_pass_across_every_status_that_says_the_same(name: str) -> None:
    """A step without an intent whose state three statuses of half a minute show. The time without an assessment before
    and after them is none in which the planner could record the step."""
    step = name in parity.RELEASE_KINDS
    refused = plan.PENDING if step else "held:label"
    saw, others = (REFUSING[name][0], [REFUSING[name][1], plan.PENDING]) if step else (KINDS[name].saw, _others(name))
    fact = KINDS[name].fact(5, A)
    for other in others:
        seen = _seen((3, saw), (3.5, other), (4, saw), (4.5, refused))
        assert _judged(name, _history(name, seen, fact, saw=refused)) == [("unexplained", "no_intent")], other
    for seen in (
        _seen((3, plan.PENDING), (4, saw), (4.5, refused)),
        _seen((3, saw), (3.5, plan.PENDING), (5, refused)),
    ):
        assert _judged(name, _history(name, seen, fact, saw=refused)) == [("not_judged", "between_passes")]


@pytest.mark.parametrize("unkept", [{"platform_runs": True}, {"runs": None}, {"light": ()}])
@pytest.mark.parametrize("status", [status for status, ends in parity.LIFTS.items() if ends == (parity.RAN,)])
@pytest.mark.parametrize("name", ["ready", "merge_request"])
def test_the_end_of_a_light_status_is_not_kept_where_no_light_run_is(
    name: str, status: str, unkept: dict[str, Any]
) -> None:
    """The checks may have turned green right before the step, which nothing kept says; a missing review says it."""
    fact = KINDS[name].fact(5, A)
    unread = name == "merge_request" and "runs" in unkept  # nor whether the merged head was green
    expected = ("not_judged", "mirror_not_current" if unread else "between_passes")
    assert _judged(name, _history(name, fact, saw=status, **unkept)) == [expected]
    turned = _history(name, _intent(name), _seen((1, status)), KINDS[name].fact(90, A), **unkept)
    assert _judged(name, turned) == [expected]
    assert _judged(name, _history(name, fact, saw=status)) == [("unexplained", "no_intent")]
    missing = _judged(name, _history(name, fact, saw="review1_missing", **unkept))
    assert missing == [expected if unread else ("unexplained", "no_intent")]
    hold = _history("draft_hold", KINDS["draft_hold"].fact(5, A), saw=status, **unkept)
    assert _judged("draft_hold", hold) == [("unexplained", "no_intent")]


Away = tuple[timedelta, timedelta]
"""When the pull request left the head and when it was back, after the first intent."""
AWAY: dict[str, Away] = {
    "for seconds": (timedelta(minutes=70), timedelta(minutes=70, seconds=30)),
    "for ten minutes": (timedelta(minutes=70), timedelta(minutes=80)),
}
HUB, GITHUB, CHANGED = "hub", "github", "changed"
PLACES = {
    **dict.fromkeys(("fix_review", "fix_checks", "conflict"), HUB),
    **dict.fromkeys(("review_1", "review_2", *parity.STARTS), GITHUB),
    **dict.fromkeys(("ready", "draft_hold"), CHANGED),
}
"""Whose clock says when a step happened: the hub's own of a job, GitHub's, or the reader's of a change."""


def _stood(clock: str, at: timedelta, away: Away, ends: str) -> int:
    """Which of the two stays a step at `at` belongs to by the rule in words: the one that contains it; else, as far as
    the clocks may lie apart, the one before - of GitHub's time the nearer one -; 0: none. A change names no
    head, so one while the pull request was at another head is that head's."""
    left, back = away
    if at < left or at >= back:
        return 1 if at < left else 2
    if clock == CHANGED and ends == "head":
        return 0
    after, before = at - left, back - at
    if clock == GITHUB and before <= parity.CLOCKS and before < after:
        return 2
    if after < parity.CLOCKS:
        return 1
    return 2 if clock == CHANGED and before <= parity.CLOCKS else 0


def _moments(away: Away) -> Iterator[timedelta]:
    left, back = away
    middle = left + (back - left) / 2
    for bound in (left, middle, back, left + parity.CLOCKS, back - parity.CLOCKS):
        yield from (bound + step * SECOND for step in (-1, 0, 1))


@pytest.mark.parametrize("ends", ["closed", "head"])
@pytest.mark.parametrize("name", PLACES)
@pytest.mark.parametrize("away", AWAY)
def test_a_step_belongs_to_the_stay_that_contains_it(away: str, name: str, ends: str) -> None:
    """Never to the other one, whose intent then stays unanswered: a job is never moved across a return."""
    left, back = (AT + at for at in AWAY[away])
    gone = {
        "closed": (Change("closed", left, "open", "closed"), Change("reopened", back, "closed", "open")),
        "head": (Change("head", left, A, B), Change("head", back, B, A)),
    }[ends]
    again = "1" if ends == "closed" else "0"
    second = Intent(name, A, back, detail={"cycle": again})
    for moment in _moments(AWAY[away]):
        rows = KINDS[name].fact(moment.total_seconds() / 60, A)
        history = _history(name, _intent(name), {"changes": gone, "intents": (second,)}, rows)
        cases = parity.judge(history, AT - timedelta(days=1), AT + timedelta(days=1))
        agreed = [1 if case.at == AT else 2 for case in cases if case.kind == name and case.result == "agree"]
        stands = _stood(PLACES[name], moment, AWAY[away], ends)
        assert agreed == ([stands] if stands else []), (moment, [case for case in cases if case.kind == name])


@pytest.mark.parametrize("away", AWAY)
def test_a_merge_belongs_to_the_stay_that_ends_with_it(away: str) -> None:
    left, back = (AT + at for at in AWAY[away])
    gone = {"changes": (Change("closed", left, "open", "closed"), Change("reopened", back, "closed", "open"))}
    for seconds, cause in ((1, "between_passes"), (90, "recorded_once")):
        merged = _merged((back - AT).total_seconds() / 60 + seconds / 60, A)
        found = _judged("merge_request", _history("merge_request", _intent("merge_request"), gone, merged))
        assert found == [("unexplained", "nothing_followed"), ("not_judged", cause)]


@pytest.mark.parametrize("step", [-1, 0, 1])
def test_a_carried_review_answers_only_in_the_time_of_an_answer(step: int) -> None:
    """Of the same stay, before the next record, and one intent alone (ADR-2930)."""

    def carried(at: datetime) -> Rows:
        return {"reviews": (Review(1, A, at, carried=True),)}

    second = {"intents": (Intent("review_1", A, _at(20)),)}
    both = [("unexplained", "nothing_followed"), ("explained", "review_carried")]
    found = _judged("review_1", _history("review_1", _intent("review_1"), second, carried(_at(20) + step * SECOND)))
    assert found == (list(reversed(both)) if step < 0 else both)
    left, back = _at(70), _at(80)
    gone = {"changes": (Change("closed", left, "open", "closed"), Change("reopened", back, "closed", "open"))}
    for bound, before in ((left + parity.CLOCKS, 0), (back, -9)):
        history = _history("review_1", _intent("review_1"), gone, carried(bound + step * SECOND))
        answered = step < before
        assert _judged("review_1", history) == [both[1] if answered else both[0]], bound


@pytest.mark.parametrize("step", [-1, 0, 1])
@pytest.mark.parametrize("outcome", ["refused:again_github_502", "stale", "refused:unsent_throttled"])
def test_a_repeated_start_is_one_act_within_the_hour_of_its_first_workflow(outcome: str, step: int) -> None:
    """Its first workflow may be one of the attempt GitHub took in part, never one from before that attempt's claim."""
    first = claimed = _at(2)
    detail = {"cycle": "0"}
    lost = Intent("ci_dispatch", A, AT, "live", detail, frozenset({outcome}), claimed)
    retry = Intent("ci_dispatch", A, _at(30), "live", detail, frozenset({"done"}), _at(30.5))
    second = first + parity.LEFT_WITHIN + step * SECOND
    runs = (
        replace(_run(50, ONE, 0, 90, dispatched=True), created_at=first),
        replace(_run(51, TWO, 0, 90, dispatched=True), created_at=second),
    )
    found = _judged("ci_dispatch", _history("ci_dispatch", {"intents": (lost, retry), "runs": runs}))
    whole = outcome.startswith("refused:again") and step < 0
    assert (("agree", "own_write") in found) is whole
    assert (("unexplained", "partly_followed") in found) is not whole
    # the first workflow around the claim of the first attempt, as far as the hub itself takes the clocks apart
    early = claimed - own_runs.CLOCKS + step * SECOND
    runs = (replace(runs[0], created_at=early), replace(runs[1], created_at=_at(30.6)))
    found = _judged("ci_dispatch", _history("ci_dispatch", {"intents": (lost, retry), "runs": runs}))
    assert (("agree", "own_write") in found) is (outcome.startswith("refused:again") and step >= 0)


@pytest.mark.parametrize("step", [-1, 0, 1])
@pytest.mark.parametrize("claimed", [None, 10.0])
def test_a_cancel_is_answered_by_the_runs_that_had_started_alone(claimed: float | None, step: int) -> None:
    sent = AT if claimed is None else _at(claimed)
    intent = Intent("ci_cancel", A, AT, "live", outcomes=frozenset({"done"} if claimed else ()), claimed=None)
    intent = replace(intent, claimed=None if claimed is None else sent)
    run = replace(_run(1, ONE, 0, 30, "cancelled"), created_at=sent + step * SECOND)
    found = _judged("ci_cancel", _history("ci_cancel", {"intents": (intent,), "runs": (run,)}))
    late = [("explained", "nothing_to_cancel"), ("not_judged", "canceller_not_kept")]
    assert found == (late if step > 0 else [("agree", "own_write" if claimed else "matched")])


def test_a_cancelled_run_the_mirror_does_not_say_enough_of_proves_nothing() -> None:
    run = _run(1, ONE, -90, 5, "cancelled")
    for less, expected in (
        ({"created_at": None}, [("not_judged", "came_late")]),
        ({"cancellable": None}, [("not_judged", "owner_not_kept")]),
        ({"cancellable": False}, [("explained", "run_shared"), ("not_judged", "canceller_not_kept")]),
        ({"dispatched": True}, [("explained", "run_starter")]),
        ({"dispatched": None}, [("not_judged", "event_not_kept")]),
    ):
        rows: Rows = {"runs": (replace(run, **less),)}
        assert _judged("ci_cancel", _history("ci_cancel", _intent("ci_cancel"), rows)) == expected, less
    other = _run(2, TWO, -90, 30)
    for less, first in (
        ({}, ("unexplained", "partly_followed")),
        ({"cancellable": None}, ("not_judged", "owner_not_kept")),
        ({"cancellable": False}, ("agree", "matched")),
    ):
        rows = {"runs": (run, replace(other, **less))}
        assert _judged("ci_cancel", _history("ci_cancel", _intent("ci_cancel"), rows))[0] == first, less


@pytest.mark.parametrize(
    ("again", "left", "owned", "expected"),
    [
        ((300, None), 70, (True, True), ("unexplained", "partly_followed")),  # late or not, the second was missed
        ((300, 300), 70, (True, True), ("not_judged", "came_late")),
        ((300, None), 30, (True, True), ("explained", "head_left")),
        ((300, 300), 30, (True, True), ("explained", "head_left")),
        ((5, 300), 30, (True, True), ("not_judged", "came_late")),  # one was sent before the departure
        ((5, None), 30, (True, None), ("not_judged", "owner_not_kept")),
        ((5, None), 70, (True, True), ("unexplained", "partly_followed")),
        ((None, None), 70, (True, True), ("unexplained", "nothing_followed")),
        ((5, None), 70, (True, False), ("agree", "matched")),
        ((5, 5), 70, (True, False), ("agree", "matched")),
        ((300, None), 70, (True, False), ("not_judged", "came_late")),
        ((None, 5), 70, (True, False), ("unexplained", "nothing_followed")),
        ((None, None), 70, (False, False), ("explained", "run_shared")),
        ((5, None), 70, (True, None), ("not_judged", "owner_not_kept")),
        ((5, 5), 70, (True, None), ("agree", "matched")),
        ((None, None), 70, (None, False), ("not_judged", "owner_not_kept")),
        ((None, None), 70, (True, None), ("unexplained", "nothing_followed")),
    ],
)
def test_a_re_run_asks_for_every_red_run_of_the_pull_request_alone(
    again: tuple[float | None, ...], left: float, owned: tuple[bool | None, ...], expected: tuple[str, str]
) -> None:
    """Each by its ID: what one run shows says nothing of another one."""
    files = tuple(zip((1, 2), (ONE, TWO), again, owned, strict=True))
    runs = [_run(ident, file, -90, -10, "failure", rerunnable=own) for ident, file, _, own in files]
    runs += [_run(ident, file, -90, at, attempt=2, rerunnable=own) for ident, file, at, own in files if at is not None]
    moved: Rows = {"changes": (Change("head", _at(left), A, B),)}
    history = _history("ci_rerun", _intent("ci_rerun"), {**CLEAN, "runs": tuple(runs)}, moved, state={})
    assert _judged("ci_rerun", history) == [expected]


@pytest.mark.parametrize(
    ("named", "again", "expected"),
    [
        ("1", (5, None), ("agree", "matched")),  # red before: the other one was asked for as well
        ("1", (5, 5), ("agree", "matched")),  # the triage named the other one only at the claim
        ("1", (None, 5), ("unexplained", "partly_followed")),
        ("1", (None, None), ("unexplained", "nothing_followed")),
        ("1,2", (5, None), ("unexplained", "partly_followed")),
        ("1,2", (5, 5), ("agree", "matched")),
        ("", (None, None), ("not_judged", "state_not_kept")),  # the triage named later attempts only
        (None, (5, None), ("unexplained", "partly_followed")),  # recorded before the IDs were kept
    ],
)
@pytest.mark.parametrize("ended", [-10, 3])
def test_a_re_run_asks_only_for_the_runs_its_intent_names(
    ended: float, named: str | None, again: tuple[float | None, ...], expected: tuple[str, str]
) -> None:
    """Two red runs of the head, the second one also red only after the record; the triage may have named one alone,
    since the other is the failure of an older head (`runs.rerun`)."""
    runs = [_run(1, ONE, -90, -10, "failure"), _run(2, TWO, -90, ended, "failure")]
    runs += [_run(n + 1, (ONE, TWO)[n], -90, at, attempt=2) for n, at in enumerate(again) if at is not None]
    detail = {} if named is None else {plan.RERUNS: named}
    asked: Rows = {"intents": (Intent("ci_rerun", A, AT, "shadow", detail),)}
    history = _history("ci_rerun", asked, {**CLEAN, "runs": tuple(runs)}, state={})
    assert _judged("ci_rerun", history) == [expected]


@pytest.mark.parametrize(
    ("made", "closed", "linked", "own"),
    [
        (-60, None, (), None),  # made two hours after the run had ended
        (-4000, None, (), None),
        (60, None, (), None),  # while the re-run could still be sent
        (59, None, (), None),
        (61, None, (), True),
        (-4000, -1, (), None),  # as far as the clocks may lie apart
        (-4000, -2, (), True),  # it had ended before the re-run, though it was there while the run went
        (-60, None, (7,), True),
        (-60, None, (7, 8), False),
    ],
)
def test_whose_a_run_is_counts_when_the_re_run_can_be_sent(
    made: float, closed: float | None, linked: tuple[int, ...], own: bool | None
) -> None:
    """A light run ended red three hours before its re-run was planned: another pull request of the same branch made
    meanwhile may share it, however long after the run that was."""
    other = ("feature", 70, A, _at(made), None if closed is None else _at(closed))
    of_run = (A, 1, 1, ONE, "completed", "failure", False, _at(-190), _at(-180))
    row = (*of_run, linked, "pull_request", "feature", 70)
    # until it expires, however late in its hour the hub claimed it
    for claimed in (None, _at(1), _at(50)):
        intent = Intent("ci_rerun", A, AT, claimed=claimed)
        if claimed is None or closed is None:
            assert parity_store._named(own_runs.own, (7, ("feature", 70)), [other], row, intent) is own
        if claimed is None or closed is None:
            cancel = replace(intent, kind="ci_cancel")
            assert parity_store._named(own_runs.cancellable, (7, ("feature", 70)), [other], row, cancel) is (
                None if own is None and linked == () else None if linked == (7,) else own
            )
    run = Run(*of_run, named=(("ci_rerun", _at(-9), own is not True), ("ci_cancel", AT, None), ("ci_rerun", AT, own)))
    found = _judged("ci_rerun", _history("ci_rerun", _intent("ci_rerun"), {**CLEAN, "runs": (run,)}, state={}))
    told = {None: ("not_judged", "owner_not_kept"), False: ("explained", "run_shared"), True: NOTHING}
    assert found == [told[own]]


@pytest.mark.parametrize("step", [-1, 0, 1])
@pytest.mark.parametrize("outcome", ["stale", "failed"])
def test_a_start_is_the_planners_only_where_its_write_was_lost_before_it(outcome: str, step: int) -> None:
    lost = {"intents": (Intent("ci_dispatch", A, _at(5) + step * SECOND, "live", outcomes=frozenset({outcome})),)}
    found = _judged("ci_dispatch", _history("ci_dispatch", lost, _started(5, A)))
    ended = ("explained", "stale") if outcome == "stale" else ("unexplained", "write_failed")
    if outcome == "failed":  # within the clocks the start came after the write that failed: one case with it
        assert found == [ended]
        return
    # right after a stale one the planner had no pass to record another
    start = ("not_judged", "between_passes")
    assert sorted(found) == sorted([ended, ("not_judged", "starter_not_kept") if step > 0 else start])


FAILED = ("unexplained", "write_failed")
REPEATED = ("explained", "start_repeated")
OWN_START = ("agree", "own_write")
REFUSALS = ("github_403", "github_422", "again_github_502", "limited_github_403", "unsent_throttled")


def _late(minutes: float, step: int, files: int = 2, **more: Any) -> Rows:
    """The runs of a start `step` seconds from `minutes`."""
    runs = _both(minutes + step / 60, 700, first=80, dispatched=True)[:files]
    return {"runs": tuple(replace(run, **more) for run in runs)}


@pytest.mark.parametrize("outcome", ["failed", *(f"refused:{r}" for r in REFUSALS)])
@pytest.mark.parametrize("name", parity.STARTS)
def test_a_start_somebody_else_gave_explains_no_refused_one_and_is_no_second_case(name: str, outcome: str) -> None:
    """The hub lacks a permission, and a person starts the light workflows minutes or hours later: as long as they do,
    nothing but this case shows it."""
    for rows in (
        {},
        _late(1.5, 0),
        _late(1.5, 0, files=1),
        _late(20, 0),
        _late(98, 0),
        _late(1.5, 0, dispatched=False),
        _late(1.5, 0, dispatched=None),
        _merge(_late(1.5, 0), {"changes": (Change("head", _at(0.4), A, B),)}),
    ):
        assert _judged(name, _history(name, _intent(name, outcome), rows)) == [FAILED], rows


def test_a_refused_start_the_hub_repeats_is_explained_by_the_start_of_the_next_intent() -> None:
    second = {"intents": (Intent("ci_dispatch", A, _at(10), "live", {"cycle": "0"}, frozenset({"done"}), _at(10)),)}
    refused = _intent("ci_dispatch", "refused:github_403")
    history = _history("ci_dispatch", refused, second, _late(10, 1))
    assert _judged("ci_dispatch", history) == [REPEATED, ("agree", "own_write")]
    # the hub carried it out, and its own case says that nothing followed
    assert _judged("ci_dispatch", replace(history, runs=())) == [REPEATED, ("unexplained", "nothing_followed")]


@pytest.mark.parametrize(("step", "expected"), [(-1, REPEATED), (0, REPEATED), (1, FAILED)])
def test_a_refused_start_is_explained_only_within_the_hour_it_could_run(step: int, expected: tuple[str, str]) -> None:
    claimed = _at(60) + step * SECOND
    second = Intent("ci_recover", A, _at(50), "live", {"cycle": "0"}, frozenset({"done"}), claimed)
    refused = _intent("ci_dispatch", "refused:github_403")
    history = _history("ci_dispatch", refused, {"intents": (second,)}, _late(61, 0))
    assert _judged("ci_dispatch", history) == [expected, OWN_START]


def test_a_start_that_failed_before_the_review_records_decided_is_a_case_of_its_own() -> None:
    """Only a record nobody ran is dropped for the marked one."""
    marked = {"intents": (Intent("ci_dispatch", A, _at(10), detail={"cycle": "0", "records": "true"}),)}
    refused = _intent("ci_dispatch", "refused:github_403")
    history = _history("ci_dispatch", refused, marked, _started(12, A))
    assert _judged("ci_dispatch", history) == [FAILED, ("agree", "matched")]


def _attempt(minutes: float, outcome: str = "", kind: str = "ci_dispatch", cycle: str = "0", **detail: str) -> Intent:
    """An attempt of a start: claimed a second after its record, or without an outcome a record nobody ran."""
    given = {"cycle": cycle, "records": "true", **detail}
    claimed = _at(minutes + 1 / 60) if outcome else None
    return Intent(kind, A, _at(minutes), "live", given, frozenset({outcome} - {""}), claimed)


LIMITED, UNSENT = "refused:limited_github_403", "refused:unsent_throttled"
AGAIN: dict[str, tuple[tuple[Intent, ...], list[tuple[str, str]]]] = {
    "carried out more than an hour later": (
        (_attempt(0, LIMITED), _attempt(2, UNSENT), _attempt(95, "done")),
        [REPEATED, REPEATED, OWN_START],
    ),
    "carried out as the recovery": ((_attempt(0, LIMITED), _attempt(95, "done", "ci_recover")), [REPEATED, OWN_START]),
    "never carried out": ((_attempt(0, LIMITED), _attempt(2, UNSENT), _attempt(6, LIMITED)), [FAILED] * 3),
    "carried out before the last attempt": (
        (_attempt(0, UNSENT), _attempt(95, "done"), _attempt(150, LIMITED)),
        [REPEATED, OWN_START, FAILED],
    ),
    "refused for good, which nobody plans again": (
        (_attempt(0, "refused:github_422"), _attempt(95, "done")),
        [FAILED, OWN_START],
    ),
    "refused for good, but the next one within the hour": (
        (_attempt(0, "refused:github_422"), _attempt(30, "done", "ci_recover")),
        [REPEATED, OWN_START],
    ),
    "carried out for another reason": (
        (_attempt(90, LIMITED), _attempt(95, "done", "ci_recover", reason="time_limit")),
        [FAILED, OWN_START],
    ),
    "carried out for the same other reason": (
        tuple(_attempt(at, said, "ci_recover", reason="time_limit") for at, said in ((0, LIMITED), (95, "done"))),
        [REPEATED, OWN_START],
    ),
    "carried out in the next open cycle": (
        (_attempt(0, LIMITED), _attempt(95, "done", cycle="1")),
        [FAILED, OWN_START],
    ),
}


@pytest.mark.parametrize("name", AGAIN)
def test_an_attempt_the_hub_plans_again_is_explained_only_by_a_later_start_it_carried_out(name: str) -> None:
    """One head of a day had several attempts while the hourly quota was used up: each of them was a difference."""
    intents, expected = AGAIN[name]
    started = [intent for intent in intents if "done" in intent.outcomes]
    rows = _late((started[0].sent - AT).total_seconds() / 60, 5) if started else {}
    reopened = (Change("closed", _at(80), "open", "closed"), Change("reopened", _at(85), "closed", "open"))
    history = _history("ci_dispatch", {"intents": intents}, rows)
    if name.endswith("open cycle"):
        history = replace(history, changes=reopened)
    assert _judged("ci_dispatch", history) == expected
    # what the hub carried out has a case of its own, so a start nothing followed still shows
    silent = _judged("ci_dispatch", replace(history, runs=()))
    assert silent == [("unexplained", "nothing_followed") if case == OWN_START else case for case in expected]
    # nor does a start somebody else gave right after the first attempt change anything
    first = (intents[0].sent - AT).total_seconds() / 60
    others = tuple(replace(run, id=run.id + 5) for run in _late(first, 40)["runs"])
    assert _judged("ci_dispatch", replace(history, runs=(*(history.runs or ()), *others))) == expected


@pytest.mark.parametrize("name", parity.STARTS)
def test_a_run_whose_event_the_mirror_does_not_keep_proves_no_start_and_no_difference(name: str) -> None:
    """The mirror kept no event of a run for most of a day: every start of it looked as if nothing had followed. A
    workflow without any run still says so."""
    unsure = {"dispatched": None}
    first, second = _started(5, A)["runs"]
    lacks = ("not_judged", "event_not_kept")
    for runs, expected in (
        ((replace(first, **unsure), replace(second, **unsure)), [lacks]),
        ((first, replace(second, **unsure)), [lacks]),
        ((replace(first, **unsure),), [("unexplained", "nothing_followed")]),
        ((first,), [("unexplained", "partly_followed")]),
        ((first, second), [("agree", "matched")]),
        ((first, second, replace(first, id=70, **unsure)), [("agree", "matched")]),
    ):
        assert _judged(name, _history(name, _intent(name), {"runs": runs})) == expected, runs
    left: Rows = {"changes": (Change("head", _at(30), A, B),), "runs": (replace(first, **unsure),)}
    # one of the two may have followed: then the start was carried out in part, which no departure explains
    assert _judged(name, _history(name, _intent(name), left)) == [lacks]
    # without an intent such a run is no case, and a start after it may be a further one
    assert _judged(name, _history(name, {"runs": (replace(first, **unsure),)})) == []
    before = tuple(replace(run, id=run.id + 20, created_at=_at(1), **unsure) for run in (first, second))
    assert _judged(name, _history(name, {"runs": (*before, first, second)})) == [lacks]


def test_a_cancel_whose_earlier_attempt_nobody_kept_is_not_judged() -> None:
    """The second attempt ended cancelled, but the first one may have gone when the cancel was sent, and ended by itself
    before the second one began. A run that surely went on stays a difference."""
    again = _run(1, ONE, -90, 5, "cancelled", attempt=2)
    history = _history("ci_cancel", _intent("ci_cancel"), {"runs": (again,)})
    assert _judged("ci_cancel", history) == [("not_judged", "state_not_kept")]
    known = replace(history, runs=(_run(1, ONE, -90, -5), again))
    assert _judged("ci_cancel", known) == [("agree", "matched")]
    went = replace(history, runs=(again, _run(2, TWO, -90, 30)))
    assert _judged("ci_cancel", went) == [("unexplained", "partly_followed")]


def test_a_dispatched_run_that_ended_cancelled_is_no_cancel_of_a_departure() -> None:
    """The hub never cancels one; its end after the head was left is another's, and of a run without a kept event nobody
    knows whether it was one."""
    known, unsure = _run(1, ONE, -90, 5, "cancelled"), _run(2, TWO, -90, 4, "cancelled", dispatched=None)
    given = _run(3, TWO, -90, 3, "cancelled", dispatched=True)
    for runs, expected in (
        ((given,), []),
        ((unsure,), [("not_judged", "event_not_kept")]),
        ((unsure, given), [("not_judged", "event_not_kept")]),
        ((unsure, known, given), [("unexplained", "no_intent")]),
    ):
        history = _history("ci_cancel", {"runs": runs})
        assert _judged("ci_cancel", history) == expected, runs
        if known in runs:
            assert [case.at for case in parity.judge(history, AT, _at(60))] == [known.ended]
    for runs, expected in (
        ((given,), [("explained", "run_starter")]),
        ((unsure,), [("not_judged", "event_not_kept")]),
        ((unsure, known), [("agree", "matched")]),
    ):
        assert _judged("ci_cancel", _history("ci_cancel", _intent("ci_cancel"), {"runs": runs})) == expected, runs


def test_a_return_to_draft_at_a_held_head_is_not_judged() -> None:
    """The planner plans none where the pull request does not go back for its hold, which no row keeps. A return to
    draft it refused for another reason still is a difference."""
    fact = _draft(True)(5, A)
    assert _judged("draft_hold", _history("draft_hold", fact)) == [("not_judged", "send_back_not_kept")]
    assert _judged("draft_hold", _history("draft_hold", fact, saw="ready_allowed")) == [("unexplained", "no_intent")]
    refused = Intent("status", A, _at(-900), detail={"description": "review1_missing"})
    held = Intent("status", A, _at(-60), detail={"description": "held:draft_hold:held"})
    earlier = _history("draft_hold", fact, {"intents": (refused, held)}, saw=None, state={})
    assert _judged("draft_hold", earlier) == [("not_judged", "send_back_not_kept")], "a refusal that ended"


def test_a_recorded_hold_nothing_followed_is_explained_and_the_hubs_own_is_not() -> None:
    """The planner's hold is a record alone. A return to draft still agrees with it, the end of its state comes first,
    and what the hub wrote itself (the compensation of its own Ready) stays a difference."""
    for mode, outcomes in (("shadow", ()), ("live", ()), ("live", ("claimed",))):
        record = Intent("draft_hold", A, AT, mode, outcomes=frozenset(outcomes))
        history = _history("draft_hold", {"intents": (record,)})
        assert _judged("draft_hold", history) == [("explained", "hold_recorded")], (mode, outcomes)
        assert _judged("draft_hold", replace(history, changes=_draft(True)(5, A)["changes"])) == [("agree", "matched")]
        left = _history("draft_hold", {"intents": (record,)}, LEFT)
        early = replace(left, changes=(Change("head", _at(20), A, B),))
        assert _judged("draft_hold", early) == [("explained", "head_left")]
    done = Intent("draft_hold", A, AT, "live", outcomes=frozenset({"claimed", "done"}), claimed=AT)
    assert _judged("draft_hold", _history("draft_hold", {"intents": (done,)})) == [NOTHING]
    for outcome, expected in (("done", NOTHING), ("failed", ("unexplained", "write_failed")), ("claimed", NOTHING)):
        own = Intent("draft_hold", A, AT, "hub", outcomes=frozenset({outcome}), claimed=AT)
        assert _judged("draft_hold", _history("draft_hold", {"intents": (own,)})) == [expected], outcome
    ready = _history("ready", _intent("ready"))
    assert _judged("ready", ready) == [NOTHING]


@pytest.mark.parametrize("outcome", ["done", "stale", "failed"])
@pytest.mark.parametrize("name", ["ready", "draft_hold"])
def test_only_the_planners_record_of_the_same_transition_is_the_hubs_own(name: str, outcome: str) -> None:
    """In the same stay, and before the step was undone."""
    into = name == "draft_hold"
    texts = (str(not into).lower(), str(into).lower())
    own = Intent(name, A, _at(50), "hub", outcomes=frozenset({outcome}), claimed=_at(50))
    ended = {
        "done": ("unexplained", "nothing_followed"),
        "stale": ("explained", "stale"),
        "failed": ("unexplained", "write_failed"),
    }[outcome]
    for between, one in (
        ((), True),
        ((Change("closed", _at(30), "open", "closed"), Change("reopened", _at(40), "closed", "open")), False),
        ((Change("head", _at(30), A, B), Change("head", _at(40), B, A)), False),
        ((Change("draft", _at(40), *reversed(texts)),), False),
        ((Change("draft", _at(120), *reversed(texts)),), True),
    ):
        rows: Rows = {"intents": (own,), "changes": between}
        found = _judged(name, _history(name, _intent(name), rows))
        # the record's own hour had not passed when the pull request left it
        gone = ("explained", "head_left") if between and between[0].kind != "draft" else _nothing(name)
        assert found == ([ended] if one else [gone, ended]), between


@pytest.mark.parametrize("step", [-1, 0, 1])
@pytest.mark.parametrize(("outcome", "ended"), [("stale", ("explained", "stale")), ("refused:github_403", FAILED)])
@pytest.mark.parametrize("name", ["ready", "draft_hold"])
def test_a_write_that_was_lost_stands_for_no_record_from_after_its_claim(
    name: str, outcome: str, ended: tuple[str, str], step: int
) -> None:
    """The hub's Ready was stale at -2 minutes; the planner recorded one at 0, and nobody carried it out. One that was
    carried out stands for the planner's record of the next pass as well."""
    claimed = AT + step * SECOND
    own = Intent(name, A, claimed, "hub", outcomes=frozenset({outcome}), claimed=claimed)
    found = _judged(name, _history(name, _intent(name), {"intents": (own,)}))
    assert found == ([ended] if step >= 0 else [ended, _nothing(name)])
    early = replace(own, recorded=_at(-2), claimed=_at(-2))
    assert _judged(name, _history(name, _intent(name), {"intents": (early,)})) == [ended, _nothing(name)]
    # the record it was for is its case, and only the later one is another
    earlier = {"intents": (early, Intent(name, A, _at(-3)))}
    assert _judged(name, _history(name, _intent(name), earlier)) == [ended, _nothing(name)]
    done = replace(early, outcomes=frozenset({"done"}))
    turned = {"changes": (Change("draft", _at(-1.9), str(name == "ready").lower(), str(name != "ready").lower()),)}
    assert _judged(name, _history(name, _intent(name), {"intents": (done,)}, turned)) == [OWN_START]


def _drive(*rows: tuple[float, str, str | None], **more: Any) -> Drive:
    return Drive(tuple(Standing(_at(minutes), name, reason) for minutes, name, reason in rows), **more)


LEFT: Rows = {"changes": (Change("head", _at(90), A, B),)}
WAITED = ("explained", "coordinator_waited")
NOTHING = ("unexplained", "nothing_followed")
TURN = (-5.0, "observe", "turn_open")


@pytest.mark.parametrize(
    ("drives", "expected"),
    [
        ((), ("not_judged", "no_coordinator")),
        ((_drive((-500, "observe", None), (-60, "handed_back", "not_named")),), ("not_judged", "no_coordinator")),
        # it drove the pull request only later: from then on it owed the order
        ((_drive((20, "observe", "turn_open")),), WAITED),
        ((_drive((5, "observe", None)),), NOTHING),
        ((_drive((5, "observe", None), (7, "observe", "turn_open")),), WAITED),
        ((_drive((5, "observe", None), (7.1, "observe", "turn_open")),), NOTHING),
        ((_drive((88.1, "observe", None)),), ("not_judged", "no_coordinator")),  # less than a pass before the end
        ((_drive((88, "observe", None)),), NOTHING),
        ((_drive((88, "observe", "turn_open")),), WAITED),
        # the mode went off and on again: each time is judged on its own
        ((_drive(TURN, (3, "off", None), (5, "observe", None)),), NOTHING),
        ((_drive(TURN, (3, "off", None), (5, "observe", "turn_open")),), WAITED),
        ((_drive((-5, "observe", None), (3, "off", None), (5, "observe", "turn_open")),), NOTHING),
        ((_drive((-5, "observe", None), (1, "off", None), (5, "observe", "turn_open")),), WAITED),
        ((_drive(TURN, (3, "off", None), (5, "observe", None), (6, "off", None)),), WAITED),
        ((_drive((-5, "observe", None), (1, "off", None)),), ("not_judged", "no_coordinator")),
        ((_drive(TURN, (30, "start", None), (50, "observe", None)),), NOTHING),
        # what was not read excuses nothing the rows show, and is no wait
        ((_drive((20, "observe", None), whole=False),), NOTHING),
        ((_drive((20, "observe", "turn_open"), whole=False),), ("not_judged", "jobs_cut")),
        ((_drive((20, "handed_back", None), whole=False),), ("not_judged", "jobs_cut")),
        ((_drive((20, "handed_back", None), whole=False), _drive(TURN)), WAITED),  # another task's coordinator did
        ((_drive((20, "observe", None), whole=False), _drive(TURN)), NOTHING),  # until this one took over
        # one task handed it over to another one, whose coordinator named no wait
        ((_drive(TURN, (10, "handed_back", None)), _drive((10, "observe", None))), NOTHING),
        ((_drive(TURN), _drive((10, "observe", None))), NOTHING),
        ((_drive(TURN), _drive((10, "observe", "merge_unknown"))), WAITED),
        ((_drive(TURN),), WAITED),
        ((_drive(TURN, (40, "handed_back", None)),), WAITED),
        ((_drive(TURN, (40, "observe", None)),), NOTHING),
        ((_drive((-5, "observe", None), (3, "observe", "turn_open")),), NOTHING),
        ((_drive((-5, "review_1", "review_running")), DRIVEN), WAITED),
        ((_drive((-5, "review_2", "review_running")),), ("not_judged", "reason_not_kept")),
        ((_drive((-5, "review_2", "review_running")), DRIVEN), ("not_judged", "reason_not_kept")),
        ((_drive((-5, "checks", "checks_pending")),), NOTHING),  # a wait that forbids another order
        ((DRIVEN,), NOTHING),
    ],
)
def test_an_order_nothing_followed_is_judged_by_what_the_coordinator_did_then(
    drives: tuple[Drive, ...], expected: tuple[str, str]
) -> None:
    """A pull request that waited an hour for the session's turn, one the coordinator had handed back a day before, and
    one that stood for hours without a named reason. An intent that was followed agrees whatever the rows name."""
    history = _history("review_1", _intent("review_1"), LEFT, drives=drives)
    assert _judged("review_1", history) == [expected]
    followed = replace(history, jobs=(("review_1", A, _at(50)),))
    assert _judged("review_1", followed) == [("agree", "matched")]


@pytest.mark.parametrize(
    ("rows", "expected"),
    [
        ((TURN,), WAITED),
        ((TURN, (30, "observe", None)), NOTHING),  # the state came back and nothing named a wait for it
        ((TURN, (30, "observe", None), (41, "observe", "merge_unknown")), WAITED),
        ((TURN, (30, "observe", None), (43, "observe", "merge_unknown")), NOTHING),
        (((-5, "observe", None), (31, "observe", "turn_open")), NOTHING),
    ],
)
def test_a_wait_names_every_time_the_state_of_the_order_stood(
    rows: tuple[tuple[float, str, str | None], ...], expected: tuple[str, str]
) -> None:
    """The head was in conflict for a while; each time before and after it needs its own reason."""
    said = ((30, "conflict"), (40, "review1_missing"))
    seen = tuple(Intent("status", A, _at(at), detail={"description": text}) for at, text in said)
    history = _history("review_1", _intent("review_1"), {"intents": seen}, drives=(_drive(*rows),))
    assert _judged("review_1", history) == [expected]
    # a time too short for a pass of the coordinator needs none
    soon = tuple(replace(status, recorded=_at(at)) for status, at in zip(seen, (1, 40), strict=True))
    short = _history("review_1", _intent("review_1"), {"intents": soon}, drives=(_drive(*rows),))
    assert _judged("review_1", short) == [WAITED if rows[-1] == (31, "observe", "turn_open") else expected]


def test_the_state_of_a_conflict_and_of_a_red_check_ends_with_what_ends_it() -> None:
    """GitHub reported the head clean, or a light run began again: from then on nobody owed the order."""
    clean = {"changes": (Change("mergeable", _at(70), "conflict", "clean"),)}
    again = {"changes": (Change("mergeable", _at(75), "clean", "conflict"),)}
    job = Standing(_at(-5), "conflict", None, "conflict", B, "conflict")
    for drive, more, expected in (
        (_drive((-5, "observe", "auto_fix"), (70, "observe", None)), clean, WAITED),
        (_drive((-5, "observe", "auto_fix"), (70, "observe", None)), {}, NOTHING),
        (_drive((-5, "observe", "auto_fix"), (70, "observe", None)), _merge(clean, again), NOTHING),
        (_drive((-5, "conflict", "fix_running")), clean, WAITED),
        (_drive((-5, "conflict", "fix_running")), _merge(clean, again), NOTHING),  # a second conflict, a second job
        (Drive((job,)), {}, NOTHING),  # the job of another head
    ):
        history = _history("conflict", _intent("conflict"), more, drives=(drive,))
        assert _judged("conflict", history) == [expected], (drive, more)
    rerun: Rows = {"runs": tuple(replace(run, id=run.id + 10) for run in _both(70, 95))}
    waits = _drive((-5, "checks", "rerun_pending"), (70, "checks", "checks_pending"))
    assert _judged("fix_checks", _history("fix_checks", _intent("fix_checks"), rerun, drives=(waits,)))[0] == WAITED
    assert _judged("fix_checks", _history("fix_checks", _intent("fix_checks"), drives=(waits,))) == [NOTHING]


GATED = (-5.0, "checks", "checks_pending")


@pytest.mark.parametrize("merged", [0.5, 30, 60, 70])
@pytest.mark.parametrize(
    ("rows", "said", "expected"),
    [
        ((), (), NOTHING),
        ((GATED, (0.4, "closed", None)), (), NOTHING),  # the wait stood until the merge and ended with it
        ((GATED, (0.4, "handed_back", "not_named")), (), WAITED),
        ((), ((0.2, "light_pending"),), ("explained", "state_ended")),
        ((), ((0.2, "light_pending"), (0.3, "review2_missing")), NOTHING),
        ((GATED,), ((0.2, "light_pending"), (0.3, "review2_missing")), NOTHING),
    ],
)
def test_the_merge_explains_no_review_2_nobody_gave(
    merged: float,
    rows: tuple[tuple[float, str, str | None], ...],
    said: tuple[tuple[float, str], ...],
    expected: tuple[str, str],
) -> None:
    """It may follow the merge (ADR-1153): one ordered minutes before it and never given stays a difference, unless the
    planner's status refused it or the coordinator had let go of the pull request; one given after it agrees."""
    drive = _drive(*((at * merged if at > 0 else at, step, reason) for at, step, reason in rows)) if rows else DRIVEN
    seen = tuple(Intent("status", A, _at(at * merged), detail={"description": text}) for at, text in said)
    history = _history("review_2", _intent("review_2"), _merged(merged, A), {"intents": seen}, drives=(drive,))
    found = _judged("review_2", history)
    if merged == 0.5 and any(at > 0 for at, _, _ in rows):
        assert found == [("not_judged", "no_coordinator")]  # it drove the pull request for less than a pass
    else:
        assert found == [expected]
    given = replace(history, jobs=(("review_2", A, _at(merged + 30)),))
    assert _judged("review_2", given) == [("agree", "matched")]


HAS_REVIEW_2 = Standing(_at(-12), "review_2", "review_running", None, A, "review_2", _at(-13))


@pytest.mark.parametrize(
    ("stood", "more", "expected"),
    [
        ({}, {}, ("explained", "ordered_before")),
        ({"reason": "turn_open"}, {}, ("explained", "ordered_before")),
        ({"job": "review_2", "reason": None}, {}, NOTHING),  # no session had it
        ({"given": None}, {}, NOTHING),  # a row told of it again, and none says since when it was given
        ({"reason": "review2_unread"}, {}, NOTHING),
        ({"head": B}, {}, NOTHING),
        ({"step": "review_1", "own": "review_1"}, {}, NOTHING),
        ({"at": _at(0.1)}, {}, NOTHING),  # not yet when the planner recorded the step
        ({"led": ()}, {}, NOTHING),  # an ended reason would have no row
        ({"led": ((parity.EVER, _at(-1)),)}, {}, NOTHING),
        ({"led": ((_at(-1), None),)}, {}, ("explained", "ordered_before")),
        ({}, {"reviews": (Review(2, A, _at(-10), "invalid"),)}, NOTHING),  # what came of it, before the planner's step
        ({}, {"reviews": (Review(2, B, _at(-10), "invalid"),)}, ("explained", "ordered_before")),
        ({}, {"changes": (Change("head", _at(-8), A, B), Change("head", _at(-7), B, A))}, NOTHING),  # another stay
    ],
)
def test_a_review_2_a_session_had_before_the_planners_step_answers_it_past_the_merge(
    stood: dict[str, Any], more: Rows, expected: tuple[str, str]
) -> None:
    """The coordinator gave it at -13 minutes, before the light checks were green to the planner, and the merge came
    seconds after the planner's step. Only rows that prove all of it explain the step; the job from before the state
    keeps the case of its own it always had, so an order that came too early is never hidden."""
    state: Rows = {"reviews": (Review(1, A, _at(-300)),), "runs": _both(-40, -5)}
    drive = Drive((Standing(parity.EVER, "observe"), HAS_REVIEW_2._replace(**stood)))
    rows = (_intent("review_2"), _merged(0.2, A), _job("review_2")(-13, A), more)
    found = _judged("review_2", _history("review_2", *rows, state=state, drives=(drive,)))
    assert (found[0], found[-1]) == (NO_INTENT, expected)


@pytest.mark.parametrize(
    ("after", "expected"),
    [
        ((), ("explained", "ordered_before")),
        ((HAS_REVIEW_2._replace(at=_at(3), reason="turn_open"),), ("explained", "ordered_before")),
        # its session ended without a result, and nobody gave the job again
        ((HAS_REVIEW_2._replace(at=_at(3), reason="session_ended", job="review_2"),), NOTHING),
        ((HAS_REVIEW_2._replace(at=_at(3), given=_at(3)),), NOTHING),
        ((Standing(_at(3), "observe"),), NOTHING),
        ((Standing(_at(599), "closed"),), ("explained", "ordered_before")),  # the coordinator's own row of the merge
        ((Standing(_at(400), "closed"),), NOTHING),
    ],
)
def test_a_review_2_given_before_the_step_counts_only_while_its_job_stands_until_the_merge(
    after: tuple[Standing, ...], expected: tuple[str, str]
) -> None:
    state: Rows = {"reviews": (Review(1, A, _at(-300)),), "runs": _both(-40, -5)}
    drive = Drive((Standing(parity.EVER, "observe"), HAS_REVIEW_2, *after))
    rows = (_intent("review_2"), _merged(600, A), _job("review_2")(-13, A))
    found = _judged("review_2", _history("review_2", *rows, state=state, drives=(drive,)))
    assert (found[0], found[-1]) == (NO_INTENT, expected)


@pytest.mark.parametrize("name", ["review_1", "review_2"])
@pytest.mark.parametrize("end", ["head", "closed", "merged"])
def test_only_the_merge_and_only_a_review_2_goes_on_after_the_end(name: str, end: str) -> None:
    change = Change("head", _at(30), A, B) if end == "head" else Change(end, _at(30), "open", end)
    found = _judged(name, _history(name, _intent(name), {"changes": (change,)}))
    assert found == [NOTHING if (name, end) == ("review_2", "merged") else ("explained", "head_left")]
    if end == "closed":  # closed first and merged later: the order ended with the close
        later = (change, Change("reopened", _at(40)), Change("merged", _at(50)))
        assert _judged(name, _history(name, _intent(name), {"changes": later})) == [("explained", "head_left")]


def test_a_conflict_job_holds_the_other_orders_of_its_head_until_github_reports_it_clean() -> None:
    """The fix of a red check was planned while the session merged the base, and no job of it came."""
    runs = _drive((-30, "conflict", "fix_running"))
    history = _history("fix_checks", _intent("fix_checks"), LEFT, drives=(runs,))
    assert _judged("fix_checks", history) == [WAITED]
    clean = Change("mergeable", _at(10), "conflict", "clean")
    assert _judged("fix_checks", replace(history, changes=(clean, *history.changes))) == [NOTHING]


@pytest.mark.parametrize(("ended", "expected"), [(None, ("agree", "matched")), (-0.5, NOTHING)])
def test_a_job_right_before_githubs_word_is_of_this_conflict_unless_another_one_ended_since(
    ended: float | None, expected: tuple[str, str]
) -> None:
    """The coordinator's pass began fifteen seconds before the kept report of the conflict it saw."""
    changes = (Change("mergeable", _at(0), "clean", "conflict"),)
    if ended is not None:
        earlier = Change("mergeable", _at(-60), "clean", "conflict")
        changes = (earlier, Change("mergeable", _at(ended), "conflict", "clean"), *changes)  # type: ignore[assignment]
    rows: Rows = {"changes": changes, "intents": (Intent("conflict", A, _at(0.5)),)}
    history = _history("conflict", rows, _job("conflict")(-0.9, A), state={})
    assert _judged("conflict", history)[-1] == expected


def _secs(seconds: float) -> datetime:
    return AT + timedelta(seconds=seconds)


def _write(kind: str, at: float, mode: str = "shadow", claimed: float | None = None) -> Intent:
    """A record of the planner `at` seconds from `AT`; with `claimed` a write the hub claimed then and carried out."""
    outcomes = frozenset({"done"} if claimed is not None else ())
    return Intent(kind, A, _secs(at), mode, {"cycle": "0"}, outcomes, None if claimed is None else _secs(claimed))


def _says(at: float, text: str) -> Intent:
    return Intent("status", A, _secs(at), detail={"description": text})


def _tried(ident: int, began: float, ended: float, conclusion: str = "success", **more: Any) -> Run:
    file = ONE if ident == 1 else TWO
    return replace(_run(ident, file, 0, 0, conclusion, **more), created_at=_secs(began), ended=_secs(ended))


def _reads(**fields: Any) -> History:
    """What the hub kept of a pull request that is still at `A`, its Review 1 clean for hours."""
    given = {"head": A, "runs": (), "light": (ONE, TWO), "drives": (DRIVEN,), "actors": (), "merged_by": APP}
    merged = next((change.at for change in fields.get("changes", ()) if change.kind == "merged"), None)
    return History(**{**given, "merged_at": merged, "reviews": (Review(1, A, _at(-300)),), **fields})


AWAY_AND_BACK = (Change("head", _secs(90), A, B), Change("head", _secs(110), B, A))
CLOSED_AND_REOPENED = (Change("closed", _secs(10), "open", "closed"), Change("reopened", _secs(150), "closed", "open"))
LIVE_RETRY = {
    "changes": (Change("closed", _secs(60), "open", "closed"),),
    "jobs": (("fix_checks", A, AT),),
    "light": (ONE,),
    "runs": (_tried(1, -1800, -1300, "failure"), _tried(1, -1800, -1100, "failure", attempt=2)),
}
OWN, NO_INTENT = ("agree", "own_write"), ("unexplained", "no_intent")
UNKNOWN_OWNER: dict[str, Any] = {"rerunnable": None}
SENT: dict[str, tuple[str, History, list[tuple[str, str]]]] = {
    "a start claimed after the head was left and returned to": (
        "ci_dispatch",
        _reads(
            intents=(_says(-900, "light_missing"), _write("ci_dispatch", 0, "live", 130)),
            changes=AWAY_AND_BACK,
            runs=(_tried(1, 132, 400, dispatched=True), _tried(2, 132, 400, dispatched=True)),
        ),
        [OWN],
    ),
    "a re-run before another run began": (
        "ci_rerun",
        _reads(
            intents=(_write("ci_rerun", 0),),
            runs=(_tried(1, -90, -10, "failure"), _tried(1, -90, 20, attempt=2), _tried(2, 45, 165, "failure")),
        ),
        [("agree", "matched")],
    ),
    "a re-run claimed after another run had failed as well": (
        "ci_rerun",
        _reads(
            intents=(_write("ci_rerun", 0, "live", 180),),
            runs=(_tried(1, -90, -10, "failure"), _tried(1, -90, 300, attempt=2), _tried(2, 70, 150, "failure")),
        ),
        [("unexplained", "partly_followed")],
    ),
    "a fix within the hour but long after the claimed retry": (
        "fix_checks",
        _reads(intents=(_says(-1290, "light_failed"), _write("ci_rerun", -1200, "live", -1190)), **LIVE_RETRY),
        [NO_INTENT],
    ),
    "a fix within the hour a retry nobody saw claimed could run": (
        "fix_checks",
        _reads(intents=(_says(-1290, "light_failed"), _write("ci_rerun", -1200, "live")), **LIVE_RETRY),
        [("not_judged", "between_passes")],
    ),
    "a Ready after a close of the planner's own one": (
        "ready",
        _reads(
            intents=(_says(-5000, "ready_allowed"), _write("ready", -4200), _write("ready", 0, "hub", 180)),
            changes=(*CLOSED_AND_REOPENED, Change("draft", _secs(190), "true", "false")),
        ),
        [NOTHING, OWN],
    ),
    "a re-run of a run nobody knows the owner of": (
        "ci_rerun",
        _reads(
            intents=(_write("ci_rerun", 0),),
            runs=(
                _tried(1, -90, -10, "failure", **UNKNOWN_OWNER),
                _tried(1, -90, 20, attempt=2, **UNKNOWN_OWNER),
            ),
        ),
        [("not_judged", "owner_not_kept")],
    ),
    "a fix for the missing rows after the one of a red check": (
        "fix_checks",
        _reads(
            intents=(
                *(_says(-3600, "light_failed"), _write("fix_checks", -3600)),
                *(_write("ci_rerun", -630), _says(-600, plan.HEAVY_ROWS)),
            ),
            light=(ONE,),
            person_retries=True,
            jobs=(("fix_checks", A, _secs(-3300)), ("fix_checks", A, _secs(-120))),
            runs=(_tried(1, -4000, -3650, "failure"), _tried(1, -4000, -610, attempt=2)),
        ),
        [("agree", "matched"), NO_INTENT],
    ),
}


@pytest.mark.parametrize("name", SENT)
def test_a_step_is_judged_by_when_it_was_sent_and_by_what_it_could_name(name: str) -> None:
    """The findings of the second review of #3542 that show in one kind alone, each with its times."""
    kind, history, expected = SENT[name]
    assert _judged(kind, history) == expected


def test_a_job_from_before_the_clean_review_1_answers_no_review_2_whatever_the_status_estimates() -> None:
    """The platform runs the light checks, so no row says since when they were green; the Review 1 is known."""
    said = (_says(-300, "review1_missing"), _says(0, "review2_missing"))
    given = {"platform_runs": True, "runs": None, "light": (), "reviews": (Review(1, A, _secs(-10)),)}
    for seconds, expected in ((-110, NOTHING), (-71, NOTHING), (-70, ("agree", "matched"))):
        jobs = (("review_2", A, _secs(seconds)),)
        found = _judged("review_2", _reads(intents=(*said, _write("review_2", 0)), jobs=jobs, **given))
        assert found[-1] == expected, seconds


@pytest.mark.parametrize("claimed", [None, 5.0])
def test_the_end_of_a_second_attempt_that_began_after_the_cancel_answers_none(claimed: float | None) -> None:
    left = (Change("head", _secs(-10), A, B),)
    runs = (_tried(1, -90, 20), _tried(1, -90, 600, "cancelled", attempt=2))
    intent = _write("ci_cancel", 0, "shadow" if claimed is None else "live", claimed)
    found = _judged("ci_cancel", _reads(head=B, intents=(intent,), changes=left, runs=runs))
    assert found == [("not_judged", "between_passes"), ("not_judged", "canceller_not_kept")]


@pytest.mark.parametrize("said", [parity.PERSON, parity.EARLIER])
@pytest.mark.parametrize("ended", [parity.PERSON, parity.EARLIER])
def test_only_the_end_of_the_hold_the_status_names_gives_a_merge_its_pass(said: str, ended: str) -> None:
    """Two holds at once: the other one ended half a minute before the merge, and this one goes on."""
    merged: Rows = {"changes": (Change("merged", AT, "open", "merged"),), "requests": (("auto_merge", A),)}
    merged["runs"] = _both(-250, -200)
    history = _reads(intents=(_says(-3600, said),), lifted=((ended, _secs(-30)),), **merged)
    assert _judged("merge_request", history) == [("not_judged", "between_passes") if said == ended else NO_INTENT]


PERSONS = ("explained", "person_merge")


@pytest.mark.parametrize("planned", [True, False])
@pytest.mark.parametrize(
    ("origins", "by", "expected"),
    [
        *((((origin,), APP, PERSONS)) for origin in sorted(parity.PERSON_ORIGINS)),
        (("merge_order", "auto_merge"), APP, PERSONS),  # whichever of the two rows comes first
        (("auto_merge", "merge_order"), APP, PERSONS),
        ((), "dev-one", PERSONS),
        ((), None, ("not_judged", "actor_not_kept")),
        ((), APP, ("agree", "matched")),
        (("auto_merge",), "dev-one", ("agree", "matched")),  # the hub's request says more than the name GitHub shows
        (("coordinator",), APP, ("agree", "own_write")),
    ],
)
def test_who_merged_comes_before_every_agreement(
    planned: bool, origins: tuple[str, ...], by: str | None, expected: tuple[str, str]
) -> None:
    """A person's order minutes after the hub had recorded its merge request: that shows nothing of the hand-over."""
    fields: dict[str, Any] = {"requests": tuple((origin, A) for origin in origins), "merged_by": by}
    rows = (_merged(5, A), *((_intent("merge_request"),) if planned else ()))
    history = _history("merge_request", *rows, **fields)
    assert _judged("merge_request", history) == [expected if planned or expected[0] != "agree" else NO_INTENT]
    if by is None:
        dark = replace(history, actors=None)
        assert _judged("merge_request", dark) == [("not_judged", "mirror_not_current")]


def _lit(*runs: Run) -> tuple[Run, ...]:
    return (_run(1, ONE, -90, -80), *runs)


def _dark(ident: int, ended: float, conclusion: str = "success", file: str = TWO, **more: Any) -> Run:
    """A run of which the mirror keeps no creation."""
    return replace(_run(ident, file, ended, ended, conclusion, **more), created_at=None)


RED_MERGE = ("unexplained", "merged_not_green")
COUNTED = ("not_judged", "merge_counted")
CLOSE_BY, SENT_AGAIN = ("not_judged", "between_passes"), ("not_judged", "state_not_kept")
LIGHTS: dict[str, tuple[tuple[Run, ...], tuple[str, str] | None]] = {
    "none ever ran": ((), RED_MERGE),
    "one of two never ran": (_lit(), RED_MERGE),
    "one of two was red": (_lit(_run(2, TWO, -90, -30, "failure")), RED_MERGE),
    "one was cancelled": (_lit(_run(2, TWO, -90, -30, "cancelled")), RED_MERGE),
    "one still ran": (_lit(_run(2, TWO, -90, 30)), RED_MERGE),
    "one ran the whole time without an end": (_lit(_run(2, TWO, -90, -90, None)), RED_MERGE),
    "one skipped every job": (_lit(_run(2, TWO, -90, -80, "skipped")), RED_MERGE),
    "a red one was green at its second attempt": (
        _lit(_run(2, TWO, -90, -30, "failure"), _run(2, TWO, -90, -20, attempt=2)),
        None,
    ),
    "a skipped one came after a green one": (_lit(_run(2, TWO, -90, -80), _run(3, TWO, -20, -19, "skipped")), None),
    "one was green within the clocks": (_lit(_run(2, TWO, -90, 5.9)), CLOSE_BY),
    "one was red within the clocks": (_lit(_run(2, TWO, -90, 4.1, "failure"), _run(3, TWO, 5.5, 5.9)), CLOSE_BY),
    "one was green right after the clocks": (_lit(_run(2, TWO, -90, 6.1)), RED_MERGE),
    "a green one was run again": (
        _lit(_run(2, TWO, -90, -30), _run(2, TWO, -90, 30, "failure", attempt=2)),
        SENT_AGAIN,
    ),
    # whether it was there or not, it had not ended
    "nobody knows when the one that went began": (_lit(replace(_run(2, TWO, -90, 30), created_at=None)), RED_MERGE),
    # the end of a run is no creation (Review 2 of #3690): the green one may have been made before the red one
    "nobody knows which of two was made last": (_lit(_dark(2, -20), _run(3, TWO, -40, -30, "failure")), SENT_AGAIN),
    "nor where the red one ended later": (_lit(_dark(2, -20, "failure"), _run(3, TWO, -40, -30)), SENT_AGAIN),
    "nor of two that say no begin": (_lit(_dark(2, -20), _dark(3, -30, "failure")), SENT_AGAIN),
    "both of them were red": (_lit(_dark(2, -20, "failure"), _run(3, TWO, -40, -30, "failure")), RED_MERGE),
    "the one without a begin ended before the red one was made": (
        _lit(_dark(2, -41), _run(3, TWO, -40, -30, "failure")),
        RED_MERGE,
    ),
    "the one without a begin ended before the green one was made": (
        _lit(_dark(2, -41, "failure"), _run(3, TWO, -40, -30)),
        None,
    ),
    "nobody knows the first attempt of one": (_lit(_run(2, TWO, -90, 30, attempt=2)), SENT_AGAIN),
    # Review 2 of #3766: the second attempt may have been green at the merge
    "nobody knows the second attempt of a red one": (
        _lit(_run(2, TWO, -90, -30, "failure"), _run(2, TWO, -90, 30, attempt=3)),
        SENT_AGAIN,
    ),
    "nor of one whose third had ended by then": (
        _lit(_run(2, TWO, -90, -30, "failure"), _run(2, TWO, -90, -10, "failure", attempt=3)),
        RED_MERGE,
    ),
    # two runs made in one second: the one with the higher ID decides, each by its latest attempt
    "the older of two was re-run and red": (
        _lit(_run(2, TWO, -90, -80, "failure"), _run(2, TWO, -90, -30, "failure", attempt=2), _run(3, TWO, -90, -60)),
        None,
    ),
    "the newer of two is red": (
        _lit(_run(2, TWO, -90, -80, "failure"), _run(2, TWO, -90, -30, attempt=2), _run(3, TWO, -90, -60, "failure")),
        RED_MERGE,
    ),
}


@pytest.mark.parametrize("lights", LIGHTS)
def test_a_merge_of_a_head_that_was_not_green_is_a_difference_whoever_merged_it(lights: str) -> None:
    """Six merges of one day passed unnoticed, since a person had ordered them. It is a case of the merge, and the
    intent it followed says no more."""
    runs, seen = LIGHTS[lights]
    for origin, green in (("merge_order", PERSONS), ("auto_merge", ("agree", "matched"))):
        for planned in (True, False):
            rows = [_merged(5, A), *([_intent("merge_request")] if planned else [])]
            history = _history("merge_request", *rows, runs=runs, requests=((origin, A),))
            right = [seen or (green if planned or green == PERSONS else NO_INTENT)]
            if planned and seen == RED_MERGE:
                right = [COUNTED, RED_MERGE]
            assert _judged("merge_request", history) == right, (origin, planned)


@pytest.mark.parametrize(
    ("fields", "cause"),
    [
        ({"runs": None}, "mirror_not_current"),
        ({"unsettled": frozenset({A})}, "mirror_not_current"),
        ({"merged_at": None}, "state_not_kept"),
        ({"route": None}, "route_not_kept"),
        ({"elsewhere": frozenset({A})}, "owner_not_kept"),
        # no merge waits for a kept run there
        *(({name: value}, None) for name, value in (("light", ()), ("platform_runs", True))),
        *(({"route": route}, None) for route in ("release", "off_route")),
        ({"unsettled": frozenset({B})}, "merged_not_green"),
    ],
)
def test_a_merge_is_not_judged_where_no_row_proves_what_its_head_showed(
    fields: dict[str, Any], cause: str | None
) -> None:
    given: dict[str, Any] = {"runs": (), "requests": (("merge_order", A),), **fields}
    result = "unexplained" if cause == "merged_not_green" else "not_judged"
    expected = PERSONS if cause is None else (result, cause)
    assert _judged("merge_request", _history("merge_request", _merged(5, A), **given)) == [expected]


@pytest.mark.parametrize(("ended", "first", "expected"), [(30, "success", RED_MERGE), (-30, "failure", PERSONS)])
def test_the_light_checks_of_a_merge_are_those_of_the_time_it_happened(
    ended: float, first: str, expected: tuple[str, str]
) -> None:
    """The hub saw the merge three hours late: a check that ended meanwhile was not green, and one a person ran again
    after the merge, now red, was."""
    runs = _lit(_run(2, TWO, -90, ended))
    runs = runs if first == "success" else (*runs, _run(3, TWO, 60, 70, "failure"))
    late = _history("merge_request", _merged(185, A), runs=runs, merged_at=_at(5), requests=(("merge_order", A),))
    assert _judged("merge_request", late) == [expected]


REDS = _both(-250, -100, "failure")
LIT_LATE: tuple[Run, ...] = (_run(1, ONE, -250, -60), _run(2, TWO, -250, -60))
DARK_START = (_dark(1, 5, file=ONE, dispatched=True), _dark(2, 6, dispatched=True))
OTHER_JOB = (Drive((Standing(_at(-5), "observe", "other_job"),)),)
UNDATED: dict[str, tuple[str, tuple[Rows, ...], dict[str, Any], tuple[str, str]]] = {
    # the red one may be the older one, so nothing says that the check was red
    "a fix nobody planned": (
        "fix_checks",
        (_job("fix_checks")(5, A),),
        {"runs": (*LIT_LATE, _dark(3, -100, "failure", ONE))},
        SENT_AGAIN,
    ),
    "a fix nobody planned of a check that was red anyhow": (
        "fix_checks",
        (_job("fix_checks")(5, A),),
        {"runs": (*REDS, _dark(3, -110, file=ONE))},
        ("unexplained", "no_intent"),
    ),
    # it may have begun right after the intent, which ended the state
    "a fix nobody gave": ("fix_checks", (_intent("fix_checks"),), {"runs": (*REDS, _dark(3, 30))}, SENT_AGAIN),
    "a fix nobody gave before it was surely there": (
        "fix_checks",
        (_intent("fix_checks"),),
        {"runs": (*REDS, _dark(3, -110))},
        ("unexplained", "nothing_followed"),
    ),
    # it may have gone and been red already when the planner recorded the re-run
    "a re-run of one of two": (
        "ci_rerun",
        (_intent("ci_rerun"),),
        {"runs": (_run(1, ONE, -50, -5, "failure"), _dark(2, 5, "failure"), _run(1, ONE, -50, 10, attempt=2))},
        SENT_AGAIN,
    ),
    "a wait for the fix of a red check": (
        "review_1",
        (_intent("review_1"), {"changes": (Change("head", _at(90), A, B),)}),
        {
            "runs": (_dark(1, 5, "failure", ONE), _dark(2, 5, "failure")),
            "drives": (Drive((Standing(_at(-60), "fixing", "fix_running", None, A, "fix_checks"),)),),
        },
        ("not_judged", "reason_not_kept"),
    ),
    # it may have been started before the pull request was closed and reopened
    "a start of the open cycle before": (
        "ci_dispatch",
        (_intent("ci_dispatch"), {"changes": ENDS["the pull request was reopened"]}),
        {"runs": (_dark(1, 85, file=ONE, dispatched=True), _dark(2, 85, dispatched=True))},
        ("not_judged", "event_not_kept"),
    ),
    # Review 2 of #3766: nor does it end a state at its end, which a wait of the coordinator then would explain
    "a wait for the fix nobody gave": (
        "fix_checks",
        (_intent("fix_checks"), {"changes": (Change("head", _at(90), A, B),)}),
        {"runs": (*REDS, _dark(3, 30)), "drives": OTHER_JOB},
        SENT_AGAIN,
    ),
    "a wait for the re-run nobody gave": (
        "ci_rerun",
        (_intent("ci_rerun"), {"changes": (Change("head", _at(90), A, B),)}),
        {"runs": (*REDS, _dark(3, 30)), "drives": OTHER_JOB},
        SENT_AGAIN,
    ),
    "a start of one of two before the head was left": (
        "ci_dispatch",
        (_intent("ci_dispatch"), {"changes": (Change("head", _at(30), A, B),)}),
        {"runs": (_dark(1, 10, file=ONE, dispatched=True),)},
        ("not_judged", "event_not_kept"),
    ),
    "a start of one of two before its state ended": (
        "ci_dispatch",
        (_intent("ci_dispatch"), {"intents": (Intent("status", A, _at(30), detail={"description": "conflict"}),)}),
        {"runs": (_dark(1, 10, file=ONE, dispatched=True),)},
        ("not_judged", "event_not_kept"),
    ),
    # it may have begun only after the intent, and then nobody re-ran anything the intent asked for
    "a re-run of a run that may be younger": (
        "ci_rerun",
        (_intent("ci_rerun"), {"changes": (Change("head", _at(90), A, B),)}),
        {
            "runs": (_run(1, ONE, -50, -5, "failure"), _dark(2, 5, "failure"), _dark(2, 20, attempt=2)),
            "drives": OTHER_JOB,
        },
        SENT_AGAIN,
    ),
    # its second attempt may have followed the re-run in time, and then only the other one was left out
    "a re-run of one of two whose second attempt nobody kept": (
        "ci_rerun",
        (_intent("ci_rerun"), {"changes": (Change("head", _at(9), A, B),)}),
        {"runs": (_run(1, ONE, -50, -20, "failure"), _run(2, TWO, -50, 30, attempt=3))},
        SENT_AGAIN,
    ),
    # a clean run ended at 1, and one without a begin at 20: made at 3, it had broken the green the job answered
    "a Review 2 of checks that may have run again": (
        "review_2",
        ({"intents": (Intent("review_2", A, _at(25)),), "jobs": (("review_2", A, _at(10)),)},),
        {"runs": (_run(1, ONE, -5, 1), _dark(3, 20, file=ONE)), "light": (ONE,)},
        SENT_AGAIN,
    ),
    "a Review 2 after both had surely ended": (
        "review_2",
        ({"intents": (Intent("review_2", A, _at(25)),), "jobs": (("review_2", A, _at(21)),)},),
        {"runs": (_run(1, ONE, -5, 1), _dark(3, 20, file=ONE)), "light": (ONE,)},
        ("agree", "matched"),
    ),
    # a start nobody planned, once each, whatever open cycles it can be of
    "a start nobody planned": ("ci_dispatch", (), {"runs": DARK_START}, ("not_judged", "starter_not_kept")),
    "a start nobody planned of one of two open cycles": (
        "ci_dispatch",
        ({"changes": (Change("closed", _at(-9)), Change("reopened", _at(-8)))},),
        {"runs": DARK_START[:1]},
        ("not_judged", "starter_not_kept"),
    ),
    "a start nobody planned of a fork": (
        "ci_dispatch",
        (),
        {"runs": DARK_START, "fork": True},
        ("explained", "fork_head"),
    ),
}


@pytest.mark.parametrize("name", UNDATED)
def test_the_end_of_a_run_never_stands_for_the_time_it_was_made(name: str) -> None:
    kind, rows, fields, expected = UNDATED[name]
    assert _judged(kind, _history(kind, *rows, **fields)) == [expected]


def test_a_start_counts_by_the_first_kept_attempt_of_each_run() -> None:
    """The mirror lacks the first attempt, but every attempt says when the run was made and what started it."""
    later = _both(1, 30, attempt=2, dispatched=True)
    assert _judged("ci_dispatch", _history("ci_dispatch", _intent("ci_dispatch"), runs=later)) == [("agree", "matched")]
    both = (*_both(1, 9, "failure", dispatched=True), *later)  # and none of them is a second start
    assert _judged("ci_dispatch", _history("ci_dispatch", _intent("ci_dispatch"), runs=both)) == [("agree", "matched")]
    dark = tuple(replace(run, created_at=None) for run in later)
    assert _judged("ci_dispatch", _history("ci_dispatch", runs=dark)) == [("not_judged", "starter_not_kept")]


@pytest.mark.parametrize("planned", [True, False])
@pytest.mark.parametrize("first", [1, 2])
def test_what_started_a_run_is_known_by_any_of_its_attempts(first: int, planned: bool) -> None:
    """Review 2 at 1e01107a: the first kept attempt does not say it, and one of two days later does."""
    kept = _both(1, 30, attempt=first, dispatched=None)
    later = _both(1, 3000, attempt=3, dispatched=True)
    given = (_intent("ci_dispatch"),) if planned else ()
    lone = _judged("ci_dispatch", _history("ci_dispatch", *given, runs=kept))
    assert lone == ([("not_judged", "event_not_kept")] if planned else [])
    found = _judged("ci_dispatch", _history("ci_dispatch", *given, runs=(*kept, *later)))
    assert found == ([("agree", "matched")] if planned else [NO_INTENT])


@pytest.mark.parametrize(
    ("first", "made", "expected"),
    [
        (2, None, SENT_AGAIN),  # its first attempt may have been red before the fix
        (1, None, NOTHING),
        (2, -9.5, SENT_AGAIN),
        (2, -4, NOTHING),  # the run was made only after the fix
    ],
)
def test_a_state_may_stand_since_before_the_first_time_the_rows_name(
    first: int, made: float | None, expected: tuple[str, str]
) -> None:
    began = None if made is None else _at(made)
    red = tuple(replace(run, created_at=began) for run in _both(-9.5, -3, "failure", attempt=first))
    history = _history("fix_checks", _intent("fix_checks"), _job("fix_checks")(-8, A), LEFT, runs=red, drives=(DRIVEN,))
    assert _judged("fix_checks", history)[-1] == expected


def test_each_start_without_a_known_time_is_one_case() -> None:
    again = tuple(replace(run, id=run.id + 10, ended=_at(50)) for run in DARK_START)
    history = _history("ci_dispatch", {"runs": (*DARK_START, *again)})
    assert _judged("ci_dispatch", history) == [("not_judged", "starter_not_kept")] * 2
    # one the planner's own start left over still is one, and a run nobody knows the event of is none
    planned = _history("ci_dispatch", _intent("ci_dispatch"), _started(5, A), {"runs": again})
    assert _judged("ci_dispatch", planned) == [("agree", "matched"), ("not_judged", "starter_not_kept")]
    unsure = tuple(replace(run, dispatched=None) for run in DARK_START)
    assert _judged("ci_dispatch", _history("ci_dispatch", {"runs": unsure})) == []


def test_more_runs_without_a_known_time_than_can_be_judged_in_every_way_are_not_judged(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    runs = tuple(
        _dark(ident, ended, how, file, attempt=attempt)
        for ident, file in ((1, ONE), (2, TWO))
        for attempt, ended, how in ((1, 5, "failure"), (2, 20, "success"))
    )
    history = _history("ci_rerun", _intent("ci_rerun"), runs=runs)
    assert _judged("ci_rerun", history) == [SENT_AGAIN]
    before = replace(history, runs=tuple(replace(run, ended=run.ended - timedelta(minutes=6)) for run in runs))
    assert _judged("ci_rerun", before) == [("agree", "matched")]
    first = replace(before, runs=(*(before.runs or ())[1:],))  # the first attempt of one is not kept
    assert _judged("ci_rerun", first) == [("agree", "matched")]
    monkeypatch.setattr(parity, "WORLDS", 2)
    assert _judged("ci_rerun", first) == [SENT_AGAIN]


def test_a_merge_before_its_intent_is_not_what_followed_it() -> None:
    """The planner still saw the pull request open, since the hub had not seen the merge."""
    history = _history("merge_request", _intent("merge_request"), _merged(5, A), merged_at=_at(-5))
    assert _judged("merge_request", history) == [("explained", "head_left"), NO_INTENT]
    history = replace(history, merged_at=_at(-0.9))  # within the clocks
    assert _judged("merge_request", history) == [("agree", "matched")]


def test_a_late_merge_that_was_not_green_is_a_case_of_its_own_day() -> None:
    """Its intent is of the day before, whose result was written when the merge came."""
    history = _history("merge_request", _intent("merge_request"), _merged(1500, A), runs=_lit())
    yesterday, today = _at(-600), _at(840)
    before = replace(history, changes=(), merged_at=None)
    assert [(c.result, c.cause) for c in parity.judge(before, yesterday, today)] == [NOTHING]
    late = parity.judge(history, today, today + timedelta(days=1))
    assert [(c.kind, c.at, c.result, c.cause) for c in late] == [("merge_request", _at(1500), *RED_MERGE)]
    assert [(c.result, c.cause) for c in parity.judge(history, yesterday, today)] == [COUNTED]


@pytest.mark.parametrize("name", [*parity.RUN_KINDS, "fix_checks"])
def test_no_case_of_the_runs_of_a_head_the_mirror_does_not_prove_is_judged(name: str) -> None:
    """A delivery about one of its runs was not applied: the kept state of the runs may be an old one."""
    for rows in ((_intent(name), KINDS[name].fact(5, A)), (_intent(name),), (KINDS[name].fact(5, A),)):
        history = _history(name, *rows)
        sure = _judged(name, history)
        unsettled = _judged(name, replace(history, unsettled=frozenset({A})))
        assert _judged(name, replace(history, unsettled=frozenset({C}))) == sure
        if name in parity.RUN_KINDS or sure[0][0] == "unexplained":
            assert unsettled == [("not_judged", "mirror_not_current")] * len(sure) or name == "fix_checks"
            assert {result for result, _ in unsettled} == {"not_judged"}


@pytest.mark.parametrize(
    ("drives", "expected"),
    [
        ((), ("not_judged", "no_coordinator")),
        ((_drive((-500, "observe", None), (-60, "handed_back", "not_named")),), ("not_judged", "no_coordinator")),
        ((_drive((20, "observe", "other_job"), whole=False),), ("not_judged", "jobs_cut")),
        ((_drive((20, "observe", None)),), NOTHING),
        ((_drive((-5, "observe", "other_job"), (3, "off", None), (5, "observe", None)),), NOTHING),
        ((_drive((-5, "observe", "other_job")),), WAITED),
        ((_drive((-5, "review_2", "turn_open")),), WAITED),
        ((_drive((-5, "observe", "turn_open")),), ("not_judged", "reason_not_kept")),
        ((_drive((-5, "review_2", "review_running")),), NOTHING),  # a red check comes before the reviews
        ((_drive((-5, "observe", "other_job"), (40, "observe", None)),), NOTHING),
        ((DRIVEN,), NOTHING),
        # the coordinator gave the job itself, so what it waits for since is no reason
        ((Drive((Standing(_at(-5), "rerun", "rerun_pending", None, A, "rerun"),)),), NOTHING),
        ((Drive((Standing(_at(-5), "rerun", "turn_open", None, A, "rerun"),)),), NOTHING),
        ((Drive((Standing(_at(-5), "rerun", None, "rerun", A, "rerun"),)),), NOTHING),
        ((Drive((Standing(_at(-5), "review_1", None, "review_1", A, "review_1"),)),), WAITED),
        ((Drive((Standing(_at(-5), "fixing", "fix_running", None, A, "fix_checks"),)),), WAITED),
    ],
)
def test_a_re_run_nothing_followed_is_judged_by_what_the_coordinator_did_then(
    drives: tuple[Drive, ...], expected: tuple[str, str]
) -> None:
    """The hub only recorded it, so a session does it by the coordinator's job. What the hub sends itself nothing of the
    coordinator excuses, nor a re-run of one of two runs."""
    history = _history("ci_rerun", _intent("ci_rerun"), LEFT, drives=drives)
    assert _judged("ci_rerun", history) == [expected]
    assert _judged("ci_rerun", replace(history, runs=(*(history.runs or ()), *_reran(5, A)["runs"]))) == [
        ("agree", "matched")
    ]
    part = replace(history, runs=(*(history.runs or ()), *_reran(5, A, 1)["runs"]))
    assert _judged("ci_rerun", part) == [("unexplained", "partly_followed")]
    for outcomes, ended in (((), NOTHING), (("done",), NOTHING), (("failed",), ("unexplained", "write_failed"))):
        own = Intent("ci_rerun", A, AT, "live", {"cycle": "0"}, frozenset(outcomes))
        assert _judged("ci_rerun", _history("ci_rerun", {"intents": (own,)}, LEFT, drives=drives)) == [ended]


def _ordered(*rows: tuple[float, str, str | None, str | None], head: str = A, **more: Any) -> Drive:
    """The drive of the rows (when, step, reason, job) of one coordinator, each job of `head`."""
    kept = [Row(_at(at), step, reason, job, None if job is None else head) for at, step, reason, job in rows]
    return Drive.of(kept, 7, (A, B), (Link(7, _at(-9000)),), **more)


FIXED = ((1.5, "fixing", None, "fix_checks"), (3, "fixing", "fix_running", None))
"""The coordinator's wait of 15 minutes ended: the fix, whose wait holds a re-run."""
RERUNS: dict[str, tuple[Drive, tuple[str, str]]] = {
    "ordered, and the fix after its wait": (
        _ordered((-14, "rerun", None, "rerun"), (-13, "rerun", "rerun_pending", None), *FIXED),
        NOTHING,
    ),
    "ordered, told again and never taken": (
        _ordered((-14, "rerun", None, "rerun"), (-9, "rerun", "undelivered", "rerun"), *FIXED),
        NOTHING,
    ),
    "ordered, and the mode ended": (_ordered((-14, "rerun", None, "rerun"), (-1, "off", None, None)), NOTHING),
    "ordered for an earlier red run": (_ordered((-51, "rerun", None, "rerun"), *FIXED), WAITED),
    "ordered for another head": (_ordered((-14, "rerun", None, "rerun"), *FIXED, head=B), NOTHING),
    "never ordered": (_ordered((-60, "observe", "other_job", None), *FIXED), WAITED),
    "told again, and nobody read since when": (
        _ordered((-9, "rerun", "undelivered", "rerun"), (-7, "observe", "other_job", None)),
        ("not_judged", "jobs_cut"),
    ),
    "not every row was read": (_ordered((-9, "observe", "other_job", None), whole=False), ("not_judged", "jobs_cut")),
}


@pytest.mark.parametrize("name", RERUNS)
def test_no_wait_explains_a_re_run_the_coordinator_ordered(name: str) -> None:
    """The planner recorded the step 14 minutes after the coordinator had given the job, and no attempt came."""
    drive, expected = RERUNS[name]
    history = _history("ci_rerun", _intent("ci_rerun"), LEFT, drives=(drive,))
    assert _judged("ci_rerun", history) == [expected]
    # nobody knows of which red run the job was where the mirror does not say when it began
    dark = replace(history, runs=tuple(replace(run, created_at=None) for run in history.runs or ()))
    unknown = ("not_judged", "state_not_kept") if name.startswith("ordered") and "head" not in name else expected
    assert _judged("ci_rerun", dark)[0] in {unknown, ("not_judged", "jobs_cut"), ("not_judged", "no_coordinator")}


MOVED: Rows = {"changes": (Change("head", _at(-5), B, A),)}


@pytest.mark.parametrize(
    ("rows", "expected"),
    [
        (((-60, "review_1", None, "review_1"), (-59, "review_1", "review_running", None)), NOTHING),
        (((-60, "review_1", None, "review_1"), (-59, "review_1", "turn_open", None)), NOTHING),
        (((-60, "review_1", None, "review_1"), (-40, "review_1", "undelivered", "review_1")), NOTHING),
        (((-60, "conflict", None, "conflict"), (-59, "conflict", "fix_running", None)), NOTHING),
        # a reason without a job may have gone on at the new head without a row
        (((-60, "observe", "turn_open", None),), ("not_judged", "reason_not_kept")),
        (((-60, "observe", "turn_open", None), (-4, "observe", "other_job", None)), WAITED),
        (((-60, "observe", "silent", None),), NOTHING),
    ],
)
def test_the_wait_for_a_job_of_the_head_before_explains_nothing_of_the_new_one(
    rows: tuple[tuple[float, str, str | None, str | None], ...], expected: tuple[str, str]
) -> None:
    """The coordinator failed at the new head until its mode ended: it writes a row with its first pass there."""
    ends = (70, "off", None, None)
    history = _history("review_1", _intent("review_1"), MOVED, drives=(_ordered(*rows, ends, head=B),))
    assert _judged("review_1", replace(history, head=A)) == [expected]


def _torn(second: float, *unknown: int, undated: int = 0) -> tuple[Run, ...]:
    """The runs of both light workflows, the first one from the second to the seventh minute after the intent and the
    second one `second` minutes after it; the mirror keeps no event of the `unknown` ones, and no begin of the one that
    is `undated`."""
    runs = [_run(1, ONE, 2, 7, dispatched=True), _run(2, TWO, second, second + 5, dispatched=True)]
    runs = [replace(run, dispatched=None) if n in unknown else run for n, run in enumerate(runs, 1)]
    return tuple(replace(run, created_at=None) if n == undated else run for n, run in enumerate(runs, 1))


HOURS: dict[str, tuple[tuple[Run, ...], tuple[str, str]]] = {
    "both": (_torn(61.9), ("agree", "matched")),
    "the first without its event": (_torn(61.9, 1), ("not_judged", "event_not_kept")),
    "the second without its event": (_torn(61.9, 2), ("not_judged", "event_not_kept")),
    "the first without its event, too late": (_torn(90, 1), ("unexplained", "partly_followed")),
    "the second without its event, too late": (_torn(90, 2), ("unexplained", "partly_followed")),
    "both without their event, too late": (_torn(90, 1, 2), NOTHING),
    "the second without its begin": (_torn(90, undated=2), ("not_judged", "event_not_kept")),
    # it began by its end at 7, so within one hour of the other one only while that began before 67
    "the first without its begin": (_torn(66.9, undated=1), ("not_judged", "event_not_kept")),
    "the first without its begin, too late": (_torn(67.1, undated=1), ("unexplained", "partly_followed")),
    "the first without its begin, long too late": (_torn(100, undated=1), ("unexplained", "partly_followed")),
    "the first without its begin, the other without its event, too late": (_torn(100, 2, undated=1), NOTHING),
}


@pytest.mark.parametrize("name", HOURS)
@pytest.mark.parametrize("kind", parity.STARTS)
def test_a_start_is_whole_only_within_one_hour_of_all_its_runs(kind: str, name: str) -> None:
    runs, expected = HOURS[name]
    assert _judged(kind, _history(kind, _intent(kind), {"runs": runs})) == [expected]


def test_a_row_that_tells_of_a_job_again_gives_none() -> None:
    """The first fix waited for a session when the second review found defects: the hub's reminder is no fix of it."""
    told = ((-100, None), (20, "undelivered"), (25, "session_ended"))
    rows = Kept([(60 * at, "fixing", reason, "fix_review", A) for at, reason in told])
    since = AT - timedelta(days=1)
    drive = parity_store._driven(rows, (UUID(int=1), 7), UUID(int=2), (A,), since, led=parity_waits.ALWAYS)
    assert drive.jobs == (("fix_review", A, _at(-100)),)
    flawed: Rows = {"reviews": (Review(1, A, _at(-5), "defects"),)}
    history = _history("fix_review", _intent("fix_review"), flawed, LEFT, jobs=drive.jobs, drives=(drive,))
    assert _judged("fix_review", history) == [NO_INTENT, WAITED]  # the fix of 100 minutes before had none


SHARED: dict[str, tuple[dict[int, set[str]], int | None, list[tuple[str, str]], list[tuple[str, str]]]] = {
    "only this one had the head": ({7: {A}, 8: {B}}, None, [("agree", "matched")], [("unexplained", "no_intent")]),
    "both had it, so it is the newest one's": ({7: {A}, 8: {A}}, None, [NOTHING], []),
    "both had it, and it is the newest one": ({6: {A}, 7: {A}}, None, [("agree", "matched")], [NO_INTENT]),
    # the task may have taken the newest one back (ADR-3398): no row says of which of the two the job is
    "both had it, and the newest one was handed back": (
        {7: {A}, 8: {A}},
        8,
        [("not_judged", "jobs_cut")],
        [("not_judged", "jobs_cut")],
    ),
}


@pytest.mark.parametrize("name", SHARED)
def test_one_job_answers_the_intent_of_one_pull_request_of_the_task(name: str) -> None:
    """Review 2 of #3690: one Review 1 job without a number was an agreement of two pull requests with one head."""
    holders, handed, planned, without = SHARED[name]

    def drive(number: int) -> Drive:
        rows = Kept([(-9000, "observe", None, None, None), (60, "review_1", None, "review_1", A)], holders, handed)
        about, since = (UUID(int=1), number), AT - timedelta(days=2)
        return parity_store._driven(rows, about, UUID(int=2), holders[number], since, led=parity_waits.ALWAYS)

    own = drive(7)
    # whichever of them is read, one alone has the job, or nobody knows of either
    given = [len(drive(number).jobs) for number in holders]
    unclear = [len(drive(number).unclear) for number in holders]
    assert (sum(given), unclear) == ((1, [0, 0]) if handed is None else (0, [1, 1]))
    history = _history("review_1", _intent("review_1"), jobs=own.jobs, drives=(own, DRIVEN))
    assert _judged("review_1", history) == planned
    alone = _history("review_1", jobs=own.jobs, drives=(own, DRIVEN))
    assert _judged("review_1", alone) == without


HERE, THERE = UUID(int=1), UUID(int=9)
"""The two repositories of a task."""
TWO_REPOS: dict[str, tuple[int, int | None, tuple[int, int]]] = {
    # the number of the pull request in the other one and the number the job names; the jobs of each, None: unclear
    "the other one is the newest": (8, None, (0, 1)),
    "this one is the newest": (6, None, (1, 0)),
    "both have the same number": (7, None, (-1, -1)),
    "both have the same number, which the job names": (7, 7, (-1, -1)),
    "the job names the number of this one": (8, 7, (1, 0)),
}


@pytest.mark.parametrize("name", TWO_REPOS)
def test_one_job_is_of_one_pull_request_of_the_task_in_whatever_repository(name: str) -> None:
    """Review 2 of #3766: both hold the same commit, and each claimed the job for itself."""
    other, named, whose = TWO_REPOS[name]
    told = [(-9000, "observe", None, None, None), (60, "review_1", None, "review_1", A)]
    for (repo, number), jobs in zip(((HERE, 7), (THERE, other)), whose, strict=True):
        rows = Kept(told, {7: {A}}, elsewhere={other: {A}}, named=named)
        since = AT - timedelta(days=2)
        drive = parity_store._driven(rows, (repo, number), UUID(int=2), (A,), since, led=parity_waits.ALWAYS)
        assert (len(drive.jobs), len(drive.unclear)) == ((0, 1) if jobs < 0 else (jobs, 0)), (repo, number)
        history = _history("review_1", _intent("review_1"), jobs=drive.jobs, drives=(drive, DRIVEN))
        expected = [("not_judged", "jobs_cut"), NOTHING, ("agree", "matched")][jobs + 1]
        assert _judged("review_1", history) == [expected]


@pytest.mark.parametrize("named", [None, 7])
@pytest.mark.parametrize(("job", "there"), [(0, (0, 0)), (10, (0, 1))])
def test_no_job_from_before_the_task_was_linked_to_a_pull_request_is_of_it(
    job: float, there: tuple[int, int], named: int | None
) -> None:
    """The task drove the pull request with that number and commit in one repository, and was linked to its double in
    the other one only at 5: the job at 0 is of the first one, and whose the one at 10 is nobody knows."""
    told = [(-300, "observe", None, None, None), (int(60 * job), "review_1", None, "review_1", A)]
    linked = {(HERE, 7): _at(-10), (THERE, 7): _at(5)}
    for repo, jobs in ((HERE, there if job else (1, 0)), (THERE, there)):
        rows = Kept(told, {7: {A}}, elsewhere={7: {A}}, named=named, linked=linked)
        since = AT - timedelta(days=2)
        drive = parity_store._driven(rows, (repo, 7), UUID(int=2), (A,), since, led=parity_waits.ALWAYS)
        assert (len(drive.jobs), len(drive.unclear)) == jobs, repo


@pytest.mark.parametrize("delivered", [True, False])
@pytest.mark.parametrize("name", parity.ORDERS)
def test_a_job_of_the_pass_in_which_the_pull_request_was_linked_is_its_own(name: str, delivered: bool) -> None:
    """Every row of a pass has the time the pass began, so the first job may seem older than the link."""
    step = "fixing" if name in {"fix_review", "fix_checks"} else name
    told = [(-30, step, None, name, A), *([(36, step, parity_waits.DELIVERED[step], None, None)] if delivered else [])]
    rows, since = Kept(told, {7: {A}}, linked={(HERE, 7): _at(-0.3)}), AT - timedelta(days=2)
    drive = parity_store._driven(rows, (HERE, 7), UUID(int=2), (A,), since, led=parity_waits.ALWAYS)
    history = _history(name, _intent(name), LEFT, jobs=drive.jobs, drives=(drive,))
    assert _judged(name, history) == [("agree", "matched")]


@pytest.mark.parametrize("named", [None, 7])
@pytest.mark.parametrize("before", [-10, -0.2])
def test_a_job_of_the_pass_in_which_its_double_was_linked_is_of_nobody(before: float, named: int | None) -> None:
    """The one in the other repository was linked while the pass went, and the first one long before or then as well."""
    linked = {(HERE, 7): _at(before), (THERE, 7): _at(-0.3)}
    for repo in (HERE, THERE):
        rows = Kept([(-30, "review_1", None, "review_1", A)], {7: {A}}, elsewhere={7: {A}}, named=named, linked=linked)
        since = AT - timedelta(days=2)
        drive = parity_store._driven(rows, (repo, 7), UUID(int=2), (A,), since, led=parity_waits.ALWAYS)
        assert (len(drive.jobs), len(drive.unclear)) == (0, 1), repo


def test_a_change_of_a_head_that_is_read_twice_counts_once() -> None:
    moves = [(_at(-30), False), (_at(-20), True), (_at(-10), False)]
    found = [
        parity_store._beside(Kept([], {7: {A}}, moves={(HERE, 7): kept}), (HERE, 7), [(7, AT, HERE, None)])[:2]
        for kept in (moves, [move for move in moves for _ in range(2)])
    ]
    assert found[0] == found[1] == ({}, {(A, None): [(parity.EVER, _at(-30)), (_at(-20), _at(-10))]})


LATER_HEAD: dict[str, tuple[dict[int, list[tuple[datetime | None, bool]]], dict[int, tuple[int, int]]]] = {
    # when each of two pull requests came to the head of the job, given at 1, or left it; the jobs and unclear ones of
    # each
    "the newest one came to the head later": (
        {6: [(None, True)], 7: [(_at(30), True), (None, True)]},
        {6: (1, 0), 7: (0, 0)},
    ),
    "the newest one had left the head": ({6: [(None, True)], 7: [(_at(-30), False)]}, {6: (1, 0), 7: (0, 0)}),
    "it came back only later": (
        {6: [(None, True)], 7: [(_at(-30), False), (_at(30), True), (None, True)]},
        {6: (1, 0), 7: (0, 0)},
    ),
    "it left the head later": ({6: [(None, True)], 7: [(_at(30), False)]}, {6: (0, 0), 7: (1, 0)}),
    "it came within the pass": ({6: [(None, True)], 7: [(_at(2), True), (None, True)]}, {6: (0, 0), 7: (1, 0)}),
    "no change says that one had it then": ({6: [(_at(30), True)], 7: [(_at(30), True)]}, {6: (0, 0), 7: (1, 0)}),
}


@pytest.mark.parametrize("name", LATER_HEAD)
def test_only_a_pull_request_that_had_the_head_when_the_job_was_given_can_be_meant(name: str) -> None:
    """Review 2 of #3766: a pull request that came to the head after the job made its owner unclear, or took it."""
    moves, expected = LATER_HEAD[name]
    told = [(-9000, "observe", None, None, None), (60, "review_1", None, "review_1", A)]
    for number, jobs in expected.items():
        rows = Kept(told, {6: {A}, 7: {A}}, moves={(HERE, n): own for n, own in moves.items()})
        since = AT - timedelta(days=2)
        drive = parity_store._driven(rows, (HERE, number), UUID(int=2), (A,), since, led=parity_waits.ALWAYS)
        assert (len(drive.jobs), len(drive.unclear)) == jobs, number


def test_a_later_head_of_another_pull_request_makes_no_job_unclear() -> None:
    """The newest one was handed back, so while both had the head nobody knew which of them the task took again."""
    told = [(-9000, "observe", None, None, None), (60, "review_1", None, "review_1", A)]
    for moves, jobs in (({}, (0, 1)), ({(HERE, 8): [(_at(30), True), (None, True)]}, (1, 0))):
        rows = Kept(told, {7: {A}, 8: {A}}, 8, moves=moves)
        drive = parity_store._driven(rows, (HERE, 7), UUID(int=2), (A,), AT, led=parity_waits.ALWAYS)
        assert (len(drive.jobs), len(drive.unclear)) == jobs


def test_the_same_number_in_two_repositories_with_different_commits_is_told_by_the_commit() -> None:
    told = [(-9000, "observe", None, None, None), (60, "review_1", None, "review_1", A)]
    for repo, own, jobs in ((HERE, A, 1), (THERE, B, 0)):
        rows = Kept(told, {7: {A}}, elsewhere={7: {B}})
        since = AT - timedelta(days=2)
        drive = parity_store._driven(rows, (repo, 7), UUID(int=2), (own,), since, led=parity_waits.ALWAYS)
        assert (len(drive.jobs), len(drive.unclear)) == (jobs, 0)


@pytest.mark.parametrize(
    ("job", "expected"), [(-25, {NOTHING, ("not_judged", "jobs_cut")}), (1, {("not_judged", "jobs_cut")})]
)
def test_a_job_of_an_unclear_owner_counts_in_its_own_stay_alone(job: float, expected: set[tuple[str, str]]) -> None:
    """The head was left and returned to before the intent: a job of the first stay answers it for no owner."""
    away: Rows = {"changes": (Change("head", _at(-15), A, B), Change("head", _at(-5), B, A))}
    drive = replace(DRIVEN, unclear=(("review_1", A, _at(job)),))
    history = _history("review_1", _intent("review_1"), away, drives=(drive,))
    assert set(_judged("review_1", history)) == expected


def test_the_state_of_a_re_run_ends_with_the_next_light_run() -> None:
    waits = _drive((-5, "observe", "other_job"), (70, "observe", None))
    anew: Rows = {"runs": tuple(replace(run, id=run.id + 10) for run in _both(70, 95))}
    for more, expected in ((anew, WAITED), ({}, NOTHING)):
        assert _judged("ci_rerun", _history("ci_rerun", _intent("ci_rerun"), more, drives=(waits,))) == [expected]


def _fixes(own: str) -> tuple[Drive, ...]:
    return (Drive((Standing(_at(-60), "fixing", "fix_running", None, A, own),)),)


def _second(minutes: float, result: str = "defects") -> Rows:
    return {"reviews": (Review(2, A, _at(minutes), result),)}


@pytest.mark.parametrize(
    ("more", "expected"),
    [
        (_second(-90), WAITED),
        (_second(-59), WAITED),  # the pass that gave the fix had begun right before the review
        ({}, NOTHING),  # the fix of a Review 1: the red check comes before it
        (_second(-90, "invalid"), NOTHING),
        (_merge(_second(-120), _second(-90, "no_defect")), NOTHING),
        (_merge(_second(-90), _second(30, "invalid")), NOTHING),
        (_merge(_second(-90), _second(89, "invalid")), WAITED),  # the coordinator had no pass since
    ],
)
@pytest.mark.parametrize("name", ["fix_checks", "ci_rerun"])
def test_the_fix_of_a_review_2_holds_the_steps_of_a_red_check(name: str, more: Rows, expected: tuple[str, str]) -> None:
    """The fix of a red check was planned while the one of the Review 2 ran, and no job of it came."""
    history = _history(name, _intent(name), LEFT, more, drives=_fixes("fix_review"))
    assert _judged(name, history) == [expected]


@pytest.mark.parametrize(
    ("runs", "expected"),
    [
        (_both(-250, -100, "failure"), WAITED),
        (_both(-250, 5, "failure"), WAITED),  # a red job shows the check red before its run ends
        # no light run was red, so the job was for another red check of the head, whose end no row keeps
        (_both(-250, -100), ("not_judged", "reason_not_kept")),
        ((), ("not_judged", "reason_not_kept")),
        (_both(-30, 5, "failure"), WAITED),  # red for all of the judged time, though only after the job
        (_both(10, 20, "failure"), ("not_judged", "reason_not_kept")),  # red only within the judged time
        ((*_both(-250, -100, "failure"), *_both(-250, -70, attempt=2)), NOTHING),
        ((*_both(-250, -100, "failure"), *_both(-250, 30, attempt=2)), NOTHING),
        ((*_both(-250, -100, "failure"), *_both(-250, 89, attempt=2)), WAITED),
        (None, ("not_judged", "reason_not_kept")),
    ],
)
@pytest.mark.parametrize("own", ["fix_checks", "rerun"])
def test_the_job_of_a_red_check_holds_a_review_1_while_the_check_is_red(
    own: str, runs: tuple[Run, ...] | None, expected: tuple[str, str]
) -> None:
    drives = _fixes(own)
    if own == "rerun":
        drives = (Drive((Standing(_at(-60), "rerun", "rerun_pending", None, A, own),)),)
    history = _history("review_1", _intent("review_1"), LEFT, drives=drives, runs=runs)
    assert _judged("review_1", history) == [expected]
    if runs is not None:
        platform = replace(history, platform_runs=True)
        assert _judged("review_1", platform) == [("not_judged", "reason_not_kept")]


def _ready(seconds: float, outcome: str = "done") -> Intent:
    return Intent("ready", A, _secs(seconds), "hub", outcomes=frozenset({outcome}), claimed=_secs(seconds + 1))


@pytest.mark.parametrize("name", ["ready", "draft_hold"])
@pytest.mark.parametrize("recorded", [True, False])
def test_several_writes_of_one_transition_are_one_case(name: str, recorded: bool) -> None:
    """Three updates of a session within ten seconds; the writer ends the further ones as done. A refused one is a case
    of its own, and so is one after the draft was turned back or the head was away."""
    into = name == "draft_hold"

    def turn(seconds: float, *, back: bool = False) -> Change:
        new = into != back
        return Change("draft", _secs(seconds), str(not new).lower(), str(new).lower())

    away = (Change("closed", _secs(30), "open", "closed"), Change("reopened", _secs(40), "closed", "open"))
    for writes, changes, expected in (
        ((_ready(0), _ready(4), _ready(9)), (turn(3),), [OWN]),
        ((_ready(0), _ready(4), _ready(9)), (turn(20),), [OWN]),
        ((_ready(0), _ready(4)), (), [NOTHING]),
        ((_ready(0), _ready(4, "failed")), (turn(3),), [OWN, ("unexplained", "write_failed")]),
        ((_ready(0, "failed"), _ready(4)), (turn(6),), [("unexplained", "write_failed"), OWN]),
        ((_ready(0), _ready(50)), (turn(3), turn(30, back=True)), [OWN, NOTHING]),
        ((_ready(0), _ready(50)), (turn(3), turn(30, back=True), turn(52)), [OWN, OWN]),
        ((_ready(0), _ready(50)), (turn(3), *away), [OWN, NOTHING]),
    ):
        intents = tuple(replace(write, kind=name) for write in writes)
        intents += (Intent(name, A, _secs(-20)),) if recorded else ()
        found = _judged(name, _reads(intents=intents, changes=changes))
        assert sorted(found) == sorted(expected), (writes, changes)


def _unexplained(*groups: tuple[str, str, int]) -> list[tuple[int, parity.Case]]:
    cases = [parity.Case(kind, A, AT, "unexplained", cause) for kind, cause, count in groups for _ in range(count)]
    return list(enumerate([*cases, parity.Case("ready", A, AT, "agree", "matched")], 1))


@pytest.mark.parametrize(
    ("groups", "listed"),
    [
        ((("ci_dispatch", "write_failed", 9), ("ready", "no_intent", 1), ("ready", "write_failed", 2)), (3, 1, 2)),
        ((("ci_dispatch", "write_failed", 9), ("ready", "no_intent", 9)), (3, 3)),
        ((("ci_dispatch", "write_failed", 4), ("ready", "no_intent", 2)), (4, 2)),
        ((), ()),
    ],
)
def test_every_kind_and_cause_has_a_fair_share_of_the_rows_and_the_rest_is_counted(
    groups: tuple[tuple[str, str, int], ...], listed: tuple[int, ...], monkeypatch: pytest.MonkeyPatch
) -> None:
    """The first hundred cases of a day had hidden 83, whole kinds of them."""
    monkeypatch.setattr(parity_store, "LISTED", 6)
    repo = parity_store.Repo(UUID(int=1), UUID(int=2), "a/b", "a/b", UUID(int=3))
    rows = parity_store.rows_of(repo, AT.date(), AT, _unexplained(*groups), judged=5, unread=range(1, 9))
    details: list[dict[str, Any]] = [dict(row.detail) for row in rows]
    differences = [d for d in details if d["event"] == "difference"]
    assert [d["number"] for d in differences] == sorted(d["number"] for d in differences)
    shown = Counter((d["kind"], d["cause"]) for d in differences)
    assert shown == {(kind, cause): n for (kind, cause, _), n in zip(groups, listed, strict=True)}
    left = {(d["kind"], d["cause"]): d["unlisted"] for d in details if d.get("result") == "unexplained"}
    assert left == {(kind, cause): count - n for (kind, cause, count), n in zip(groups, listed, strict=True)}
    assert [d for d in details if d.get("result") == "agree" and "unlisted" in d] == []
    last = details[-1]
    assert (last["event"], last["listed"], last["unread"]) == ("compared", sum(listed), 8)
    assert last["unlisted"] == sum(left.values()) + 2
    assert [d["event"] for d in details].count("unread") == 6


@pytest.mark.parametrize("outcome", ["failed", "refused:github_403", "refused:unsent_throttled", "done", "stale"])
def test_the_row_of_a_lost_write_names_the_code_it_ended_with(outcome: str) -> None:
    """Eighty starts of a day were `write_failed`, and no row said what GitHub had answered."""
    history = _history("ci_dispatch", _intent("ci_dispatch", "claimed", outcome))
    cases = parity.judge(history, AT, AT + timedelta(days=1))
    repo = parity_store.Repo(UUID(int=1), UUID(int=2), "a/b", "a/b", UUID(int=3))
    rows = parity_store.rows_of(repo, AT.date(), AT, [(7, case) for case in cases], judged=1, unread=())
    found = [(row.detail["cause"], row.detail.get("outcome")) for row in rows if row.detail["event"] == "difference"]
    lost = {"done": [("nothing_followed", None)], "stale": []}
    assert found == lost.get(outcome, [("write_failed", outcome)])
    pattern = DETAIL_SCHEMAS["pr.parity"]["properties"]["outcome"][0]["pattern"]
    assert all(code is None or re.search(pattern, str(code)) for _, code in found)
    assert all("outcome" not in row.detail for row in rows if row.detail["event"] != "difference")


def test_only_an_intent_itself_reads_when_it_was_recorded() -> None:
    """Everything else asks when it was `sent` or `expires`, so no place can take the record for the claim."""
    for module in (parity, parity_store, parity_waits):
        tree = ast.parse(inspect.getsource(module))
        own = [node for node in ast.walk(tree) if isinstance(node, ast.ClassDef) and node.name == "Intent"]
        inside = {id(node) for found in own for node in ast.walk(found)}
        reads = [node for node in ast.walk(tree) if isinstance(node, ast.Attribute) and node.attr == "recorded"]
        assert not [node.lineno for node in reads if id(node) not in inside], module.__name__
        assert bool(reads) is (module is parity)
    assert "at" not in Intent.__dataclass_fields__


STALE = ("explained", "stale")


@pytest.mark.parametrize("name", ["ready", "draft_hold"])
@pytest.mark.parametrize(
    ("claimed", "stands"),
    [(5, True), (60, True), (61, False), (600, False)],
)
def test_a_stale_write_stands_for_no_record_that_could_not_run_any_more(
    name: str, claimed: float, stands: bool
) -> None:
    """The planner recorded the step at 0 and nobody carried it out; hours later the hub's own write was stale."""
    late = Intent(name, A, _at(claimed), "hub", {"cycle": "0"}, frozenset({"stale"}), _at(claimed))
    found = _judged(name, _history(name, _intent(name), {"intents": (late,)}))
    assert sorted(found) == sorted([STALE] if stands else [STALE, _nothing(name)])


LONG_GREEN: list[tuple[Rows, tuple[str, str]]] = [
    ({"runs": _both(-60, -50)}, NOTHING),  # green for all of the time the order was owed
    ({"runs": _both(-60, 20)}, NOTHING),  # for more than an hour of it
    ({"runs": (*_both(-60, -50), *_both(70, 80, first=11))}, NOTHING),  # and they ran again only after it
    ({"runs": _both(-60, 40)}, WAITED),  # not long enough to be sure the coordinator read it
    ({"runs": _both(-60, 95)}, WAITED),
    ({"runs": (*_both(-60, -50), *_both(20, 50, first=11))}, WAITED),  # they ran again in between
    # an attempt whose begin nobody knows
    ({"runs": (*_both(-60, -50), *_both(-60, 85, attempt=2))}, ("not_judged", "reason_not_kept")),
]


@pytest.mark.parametrize(("runs", "expected"), LONG_GREEN)
def test_checks_pending_explains_no_review_2_of_a_head_that_is_green_for_long(
    runs: Rows, expected: tuple[str, str]
) -> None:
    drive = _drive((-5, "checks", "checks_pending"))
    clean: Rows = {"reviews": KINDS["review_2"].state["reviews"]}
    history = _history("review_2", _intent("review_2"), runs, LEFT, state=clean, drives=(drive,))
    assert _judged("review_2", history) == [expected]
    # the mirror does not say the runs: nobody knows whether the coordinator still waited for them
    for dark in (replace(history, runs=None), replace(history, unsettled=frozenset({A}))):
        assert _judged("review_2", dark) == [("not_judged", "reason_not_kept")]


def _again(name: str, history: History, seen: float) -> list[tuple[str, str]]:
    kinds = parity.STARTS if name in parity.STARTS else (name,)
    span = (AT - timedelta(days=30), AT + timedelta(days=30))
    return [(c.result, c.cause) for c in parity.judge_again(history, *span, _at(seen)) if c.kind in kinds]


@pytest.mark.parametrize("name", KINDS)
def test_what_came_after_the_first_comparison_takes_no_difference_away(name: str) -> None:
    """The fact was kept only after it: the later comparison does not judge the case, and one that saw it does. A hold
    nothing followed was none."""
    history = _history(name, _intent(name), KINDS[name].fact(5, A))
    old = {run.id for run in _history(name, _intent(name)).runs or ()}
    runs = tuple(r if r.id in old and r.ended < AT else replace(r, written=_at(6)) for r in history.runs or ())
    history = replace(history, runs=runs)
    assert _judged(name, history) == [("agree", "matched")]
    assert _again(name, history, 5000) == [("agree", "matched")]
    assert _again(name, history, 4) == [("agree", "matched") if name == "draft_hold" else ("not_judged", "seen_later")]


SEEN_LATER = ("not_judged", "seen_later")


@pytest.mark.parametrize("origin", ["auto_merge", "merge_order"])
@pytest.mark.parametrize("merged", [6, 1500])
def test_the_difference_of_a_merge_stays_where_it_was_once_a_later_row_makes_the_merge_green(
    merged: float, origin: str
) -> None:
    """Review 2 of #3690: intent 12:00, merge 12:05 seen 12:06, and a green run from before it delivered after the first
    comparison. The merge then was judged at 12:00 with its intent, and its own case was gone, also on another day."""
    history = _history(
        "merge_request",
        _intent("merge_request"),
        _merged(merged, A),
        merged_at=_at(merged - 1),
        requests=((origin, A),),
    )
    seen = _at(merged + 1000)
    first = replace(history, runs=())
    late = replace(history, runs=tuple(replace(run, written=seen + SECOND) for run in history.runs or ()))
    assert _judged("merge_request", first) == [COUNTED, RED_MERGE]
    assert _judged("merge_request", late) == [PERSONS if origin == "merge_order" else ("agree", "matched")]
    assert _again("merge_request", late, merged + 1000) == [SEEN_LATER, SEEN_LATER]
    # each day by itself
    for at in (0.0, merged):
        day = parity.judge_again(late, _at(at), _at(at + 1), seen)
        assert [(c.at, c.result, c.cause) for c in day if c.kind == "merge_request"] == [(_at(at), *SEEN_LATER)]
    # the first comparison had the run already
    assert _again("merge_request", late, merged + 2000) == _judged("merge_request", late)


def test_a_difference_stays_one_when_it_is_compared_again() -> None:
    history = _history("review_1", _intent("review_1"), LEFT)
    for seen in (5, 5000):
        assert _again("review_1", history, seen) == _judged("review_1", history) == [NOTHING]


def test_a_run_whose_state_is_newer_counts_as_one_that_still_went() -> None:
    """The mirror kept only its newest state: it may have gone on when the first comparison saw it."""
    history = _history("ci_cancel", _intent("ci_cancel"), KINDS["ci_cancel"].fact(5, A))
    late = replace(history, runs=tuple(replace(run, written=_at(700)) for run in history.runs or ()))
    assert _judged("ci_cancel", late) == [("agree", "matched")]
    assert _again("ci_cancel", late, 600) == [("not_judged", "seen_later")]


def test_each_run_whose_state_is_newer_may_have_been_there_or_not(monkeypatch: pytest.MonkeyPatch) -> None:
    """Review 2 of #3766: without both attempts the wait of the coordinator explained the re-run, with both it was
    followed, but with one of them it was followed in part."""
    history = _history("ci_rerun", _intent("ci_rerun"), LEFT, _reran(5, A), drives=OTHER_JOB)
    late = tuple(replace(run, written=_at(600)) if run.attempt == 2 else run for run in history.runs or ())
    history = replace(history, runs=late)
    assert _judged("ci_rerun", history) == [("agree", "matched")]
    absent = replace(history, runs=tuple(run for run in late if run.attempt == 1))
    assert _judged("ci_rerun", absent) == [WAITED]
    assert _again("ci_rerun", history, 700) == [("agree", "matched")]
    assert _again("ci_rerun", history, 500) == [SEEN_LATER]
    # of a single run neither world shows a difference
    alone = replace(history, runs=tuple(run for run in late if run.file == ONE), light=(ONE,))
    assert _again("ci_rerun", alone, 500) == [("agree", "matched")]
    # one that ended green after the merge may have gone before it: then the merge was not green
    regreen = (*_both(-90, -30), replace(_run(2, TWO, -90, 30, attempt=2), written=_at(600)))
    merged = _history("merge_request", _intent("merge_request"), _merged(5, A), runs=regreen)
    assert SEEN_LATER in _again("merge_request", merged, 500)
    # one without a kept begin that ended right after the cancel may have gone long before it, and stayed for a while
    dark = replace(_run(1, ONE, -90, 5, "cancelled"), created_at=None, written=_at(600))
    ended = _history("ci_cancel", _intent("ci_cancel"), runs=(dark, _run(2, TWO, -90, 6, "cancelled")))
    assert _judged("ci_cancel", ended) == [("agree", "matched")]
    assert _again("ci_cancel", ended, 500) == [SEEN_LATER]
    # both second attempts ended after the head was left, but one may have gone before that while the other one was not
    # there: then the re-run was followed in part
    second = tuple(replace(_run(n, file, -90, 50, attempt=2), written=_at(600)) for n, file in ((1, ONE), (2, TWO)))
    sent = Intent("ci_rerun", A, AT, "live", {"cycle": "0"}, frozenset({"done"}), _at(1))
    gone = {"changes": (Change("head", _at(30), A, B),), "runs": (*_both(-90, -30, "failure"), *second)}
    left = _history("ci_rerun", {"intents": (sent,)}, gone)
    assert _judged("ci_rerun", left) == _again("ci_rerun", left, 700) == [("explained", "head_left")]
    assert _again("ci_rerun", left, 500) == [SEEN_LATER]
    # of more late runs than are judged one by one nobody knows it
    monkeypatch.setattr(parity, "WORLDS", 1)
    assert _again("ci_rerun", alone, 500) == [SEEN_LATER]
    assert _again("ci_rerun", alone, 700) == [("agree", "matched")]


def test_what_no_row_dates_explains_nothing_once_the_pull_request_changed() -> None:
    """Its route, and the measured results its head holds, may be newer than the first comparison."""
    history = _history("review_1", _job("review_1")(5, A), updated=_at(600))
    assert _judged("review_1", history) == [("unexplained", "no_intent")]
    for held in (replace(history, route="release"), replace(history, measured=True)):
        explained = _judged("review_1", held)
        assert [result for result, _ in explained] == ["explained"]
        assert _again("review_1", held, 700) == explained
        assert _again("review_1", held, 500) == [("not_judged", "seen_later")]
    unknown = replace(history, route=None)
    assert _again("review_1", unknown, 500) == _judged("review_1", unknown) == [("not_judged", "route_not_kept")]


def _led(drive: Drive, led: parity_waits.Led = ()) -> Drive:
    """The `drive` of a task whose workgroup the hub led at the times `led` alone."""
    return Drive(tuple(one._replace(led=led) for one in drive.stood), drive.whole)


def test_a_day_led_in_part_is_judged_for_that_part() -> None:
    """The order stood from 10:00 to 11:30, and the hub led until 10:40."""
    until = [((_at(-600), _at(minutes)),) for minutes in (40, 90)]
    waits = _history("review_1", _intent("review_1"), LEFT, drives=(_led(_drive(TURN), until[0]),))
    assert _judged("review_1", waits) == [("not_judged", "reason_not_kept")]
    assert _judged("review_1", replace(waits, drives=(_led(DRIVEN, until[0]),))) == [NOTHING]
    assert _judged("review_1", replace(waits, drives=(_led(_drive(TURN), until[1]),))) == [WAITED]


def test_no_kept_reason_explains_an_order_while_the_hub_does_not_lead() -> None:
    history = _history("review_1", _intent("review_1"), LEFT, drives=(_drive(TURN),))
    assert _judged("review_1", history) == [WAITED]
    unled = replace(history, drives=(_led(_drive(TURN)),))
    assert _judged("review_1", unled) == [("not_judged", "reason_not_kept")]
    assert _judged("review_1", replace(unled, jobs=(("review_1", A, _at(50)),))) == [("agree", "matched")]
    # a job the session got stands until a row of its end
    given = Drive((Standing(_at(-5), "review_1", "review_running", None, A, "review_1"),))
    assert _judged("review_1", replace(unled, drives=(_led(given),))) == [WAITED]
    # nothing says that nothing held the order
    assert _judged("review_1", replace(unled, drives=(_led(DRIVEN),))) == [("not_judged", "reason_not_kept")]
