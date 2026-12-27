"""U-HUB-prflow parity (rules): every kind of intent against histories built the same way (`agent_hub.prflow.parity`,
ADR-1661 section 6 step 3).

`KINDS` says of each judged kind what the planner answers (`state`), what carries the step out (`fact`) and what does so
only in part (`part`). From that every history is built: an intent with its fact, without one, with a part of it, with
one from before the intent, from after the head was left, from another open cycle or for something else; and a fact
without an intent where the planner covers the step and where it does not. Two things hold for all of them: nothing that
is not proven is `agree`, and nothing the planner does not cover, or the kept rows do not decide, is `unexplained`.

What each status of the planner says of each kind is taken from the planner itself: `_plan` asks `plan.plan` for every
assessment it can tell apart, and the table `parity.PLANNED`, the list of statuses and the result of every kind at every
status, with and without the state it answers, are held against its answers.
"""

from __future__ import annotations

import ast
import inspect
from collections.abc import Callable, Iterator
from dataclasses import dataclass, replace
from datetime import datetime, timedelta
from functools import cache
from itertools import product
from typing import Any, get_args

import pytest

from agent_hub.automerge import holds
from agent_hub.automerge.conditions import NOT_ADMIN
from agent_hub.prflow import parity, plan, routes, unled
from agent_hub.prflow.events import View
from agent_hub.prflow.parity import Change, History, Intent, Review, Run
from agent_hub.prflow.plan import Assessment, Done, LightState, ReviewState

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
    "draft_hold": Kind({}, _draft(True), "held:label", _before("draft_hold", True)),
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


def _views(repo: str, step: str) -> Iterator[tuple[View, Assessment]]:
    """Every view and assessment of an open pull request the planner tells apart, at the head `A` after `B`."""
    base = "develop" if step == "ordinary" else "staging"
    ref = "feature" if step == "ordinary" else "develop"
    waits = ((None, ""), (holds.WAITS_FOR, ""), (holds.EARLIER_OPEN, ""), (None, NOT_ADMIN))
    truth = (False, True)
    states = product(get_args(ReviewState), get_args(ReviewState), get_args(LightState), truth, truth, truth)
    for (first, second, light, held, conflict, draft), (allowed, after, both), (wait, why) in product(
        states, product(truth, truth, truth), waits
    ):
        view = View(
            repo, 7, A, base, ref, "open", draft=draft, fork=False, labels=(), at=AT, previous_head=B, conflict=conflict
        )
        assessment = Assessment(
            *(A, first, second, light),
            ready_allowed=allowed,
            merge_allowed=allowed,
            holds=("label",) if held else (),
            explanation=why,
            light_timed_out=True,
            review2_after=after,
            waits=wait,
            summary_both=both,
        )
        yield view, assessment
        yield view, replace(assessment, heavy_rows_open=True)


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
    merge it refuses is a difference as well, and one it had recorded before is none while it still wants it. A hold is
    due again once the one before it was shown."""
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
        due = said == "forbids" or (known and (shown or name == "draft_hold"))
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
    """The planner records a fix once for each run of the review, and a review once more after an invalid one."""
    again = {"changes": (Change("closed", _at(-50)), Change("reopened", _at(-40)))}
    for name, second, saw in (
        ("fix_review", Review(2, A, _at(-30), "defects"), "review2_defects"),
        ("review_1", Review(1, A, _at(-60), "invalid"), "review1_invalid"),
    ):
        first = {"intents": (Intent(name, A, _at(-90)),), "reviews": (second,)}
        history = _history(name, first, again, KINDS[name].fact(5, A), saw=saw)
        assert _judged(name, history)[-1] == ("unexplained", "no_intent"), name
        same = replace(history, reviews=tuple(review for review in history.reviews if review != second))
        assert _judged(name, same)[-1] == ("not_judged", "recorded_once"), name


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
