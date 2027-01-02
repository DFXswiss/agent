"""U-HUB-prflow parity (waits): what the coordinator's kept rows say of one pull request
(`agent_hub.prflow.parity_waits`, ADR-1417 section 3), without a database.

The table `FORBIDS` is held against the coordinator's own machine (`coordinator.machine.decide`): `WANTS` says of every
order the facts that make the machine give it, `WAITS` how each reason comes about, and every pair of them is asked.
The rows of `Drive.of` are invented ones in the forms the coordinator writes.
"""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Sequence
from dataclasses import replace
from datetime import timedelta
from typing import Any, NamedTuple

import pytest

from agent_hub.audit.detail_schemas import DETAIL_SCHEMAS
from agent_hub.coordinator import jobs, machine, store
from agent_hub.coordinator.machine import Order, Review, State
from agent_hub.prflow import parity, parity_led, parity_waits
from agent_hub.prflow.parity_waits import (
    EVER,
    FORBIDS,
    LIGHT_RED,
    OFF,
    PASS,
    RETRY,
    REVIEW_2_FLAWED,
    UNREAD,
    Drive,
    Link,
    Row,
    Standing,
    together,
)
from tests.platform.hub.coordinator.test_leads_machine import led
from tests.platform.hub.coordinator.test_machine import (
    HEAD,
    NOW,
    OTHER,
    REPO,
    clean,
    delivered,
    facts,
    make_id,
    step,
)

MINUTE = timedelta(minutes=1)
WANTS: dict[str, dict[str, Any]] = {
    "review_1": {},
    "review_2": {"review1": clean(1), "ci": "success"},
    "fix_review": {"review1": Review(machine.DEFECTS, 201, NOW)},
    "fix_checks": {"review1": clean(1), "ci": "failure"},
    "conflict": {"mergeable": "conflict"},
    RETRY: {"review1": clean(1), "ci": "failure", "rerun": ((5, 1),)},
}
"""The facts of a head the machine gives each order for."""


def _asked(reason: str, run: int | None = None) -> State:
    """The state after a question to the person was ordered, which no session got yet."""
    order = Order(id=make_id(), kind="ask", head=HEAD, at=NOW, reason=reason, run=run, leads=True)
    return State(step="asked", repo=REPO, number=7, head=HEAD, since=NOW, order=order)


def _ident(state: State) -> object:
    return None if state.order is None else state.order.id


def _given(kind: str) -> State:
    """The state after the job `kind` of the head was given, which no session got yet."""
    return step(led(**WANTS[kind]), State())


OPEN: dict[str, Any] = {"turn_ended": False}
WORKS: dict[str, Any] = {"helpers_read": True, "helper_busy_since": NOW, "reviewing_since": NOW}
FLAWED: dict[str, Any] = {"review1": clean(1), "review2": Review(machine.DEFECTS, 202, NOW)}
GOING: tuple[tuple[dict[str, Any], timedelta], ...] = (
    ({}, MINUTE),
    *((work, machine.FIX_WAIT + 60 * MINUTE) for work in ({"checking": True}, {"operating": True})),
)
"""What still goes a minute and hours after a fix was given."""
AGAIN: dict[str, Any] = {"ci": "pending", "light_ran": True}
CHECKED = ("review_2", "fix_checks", RETRY)
UNSEEN = ("read_throttled", "read_failed", "not_tied", "not_core", "not_read_yet")
"""Why the coordinator has not read the checks of a head."""


class Wait(NamedTuple):
    """A state of the machine and facts beside those of an order that make it wait, `later` after the job of the
    state; `kinds`: the orders that can be wanted then."""

    state: State
    holds: dict[str, Any]
    later: timedelta = MINUTE
    kinds: tuple[str, ...] = tuple(WANTS)


WAITS: tuple[Wait, ...] = (
    *(
        Wait(State(), holds)
        for holds in (
            *({"unchanged": True}, {"change_read": False}, OPEN, {"writing": True}, WORKS),
            *({"mergeable": "unknown"}, {"scopable": True}, {"review2_unread": True}),
            {"mergeable": "conflict", "fix_open": True},
        )
    ),
    # a pull request with many rounds waits before the first Review 1 of its head (ADR-4718)
    Wait(State(total=machine.ROUNDS), {}),
    # a limit refused the subagent of a delivered review job, which comes again (ADR-4700)
    Wait(delivered(_given("review_1")), {"helpers_read": True, "review_refused": NOW}),
    *(
        Wait(delivered(_given(kind)), holds)
        for kind in WANTS
        # GitHub reports a head clean and ends its conflict job (`Drive.cleared`)
        for holds in (OPEN, {"mergeable": "unknown"}, *(() if kind == "conflict" else ({}, {"writing": True}, WORKS)))
    ),
    *(
        Wait(delivered(_asked(reason, run)), holds)
        for reason, run in (("no_verdict", 1), ("no_verdict", 2), ("checks", None), ("rounds", None), ("no_push", None))
        for holds in ({}, OPEN)
    ),
    # the questions of a finished head, whose Review 1 is there
    *(
        Wait(
            delivered(_asked(reason)),
            {"hold_read": True, "hold": None if reason == machine.NOT_MERGED else reason},
            kinds=tuple(kind for kind in WANTS if kind != "review_1"),
        )
        for reason in (*machine.JOB_HOLDS, machine.NOT_MERGED)
    ),
    # a running fix holds more than its own kind
    *(
        Wait(delivered(step(led(**FLAWED), State())), {**FLAWED, **more}, later, ("fix_review", "fix_checks", RETRY))
        for more, later in GOING
    ),
    *(
        Wait(delivered(_given("fix_checks")), {"ci": "failure", **more}, later, ("review_1", "fix_checks", RETRY))
        for more, later in GOING
    ),
    # and so does the re-run of a red check, which comes before the first Review 1 like its fix
    Wait(delivered(_given(RETRY)), {"ci": "failure", "rerun": ((5, 1),)}, kinds=("review_1", RETRY)),
    # one lost with its session holds it also while the checks are pending
    Wait(delivered(_given(RETRY)), {"ci": "pending", "lost": True}, kinds=("review_1",)),
    # every red check is red on the base as well
    Wait(State(), {"review1": clean(1), "base_checks": (("tests", "red"),)}, kinds=CHECKED),
    # the checks of the head are pending again while the fix of a red one runs
    *(
        Wait(delivered(_given("fix_checks")), {**AGAIN, "wait": (why, None, ())}, MINUTE, CHECKED)
        for why in ("checks_pending", "light_missing")
    ),
    # the coordinator has not read them, so they count as pending to it whatever GitHub shows
    *(
        Wait(state, {**AGAIN, "wait": (why, None, ())}, MINUTE, CHECKED)
        for why in UNSEEN
        for state in (State(), delivered(_given("fix_checks")))
    ),
    *(Wait(delivered(_given("conflict")), {"mergeable": "unknown", **more}, later) for more, later in GOING[1:]),
)


Shown = frozenset[str]
"""What the head shows (`parity_waits.BESIDE_FIX`)."""


def _shown(facts: dict[str, Any]) -> Shown:
    flawed = getattr(facts.get("review2"), "result", None) == machine.DEFECTS
    said = {REVIEW_2_FLAWED: flawed, LIGHT_RED: facts.get("ci") == "failure"}
    return frozenset(fact for fact, shows in said.items() if shows)


def _answers(*, leads: bool) -> dict[tuple[str, str | None, str | None], dict[tuple[str, Shown], set[bool]]]:
    """Per step, reason and job given last, for each order at a head that shows some facts: whether the machine gives
    it, or waits for that reason instead; while the hub does not lead also without one, as long as its job stands."""
    found: dict[tuple[str, str | None, str | None], dict[tuple[str, Shown], set[bool]]]
    found = defaultdict(lambda: defaultdict(set))
    for state, holds, later, kinds in WAITS:
        if state.order is not None:
            state = replace(state, order=replace(state.order, leads=leads))  # noqa: PLW2901 - the same job
        answers = {}
        for kind in kinds:
            shows = {**WANTS[kind], **holds, **(WANTS[kind] if kind == "conflict" else {})}
            answers[kind, _shown(shows)] = step(facts(leads=leads, **shows), state, later)
        given = {key for key, after in answers.items() if after.order is not None and _ident(after) != _ident(state)}
        for key, after in answers.items():
            stands = not leads and after.step == state.step and _ident(after) == _ident(state) is not None
            if after.wait_reason is None and not stands:
                continue
            own = None if state.order is None or after.step != state.step else state.order.kind
            for other in {key, *given}:  # the orders that come although the reason stands for another one
                found[after.step, after.wait_reason, own][other].add(other == key)
    return found


def test_the_machine_gives_no_order_the_table_forbids_and_the_table_names_every_wait() -> None:
    """Where the machine always waits for a reason the table may forbid the order, and only there."""
    seen = set()
    for (at, reason, own), answers in _answers(leads=True).items():
        one = Standing(NOW, at, reason, None, HEAD, own)
        for (kind, shows), waits in answers.items():
            held = one.held(kind, HEAD, shows.__contains__)
            if (kind, own) == (RETRY, machine.RERUN):
                assert held is False  # its own job, which proves no attempt and excuses none
            elif waits == {True}:
                assert held is not False, (at, reason, own, kind)
                seen.add(reason)
            else:
                assert held is not True, (at, reason, own, kind)
    named = {"no_change_yet", "change_unread", "turn_open", "work_running", "review_running", "auto_fix"}
    named |= {"merge_unknown", "carry_pending", "review2_unread", "fix_running", "session_asked", "checks_pending"}
    named |= {"light_missing", "rerun_pending", "rounds_pause", "review_refused", *UNSEEN}
    assert seen >= named


@pytest.mark.parametrize(("waits", "reason"), [(False, "review_running"), (True, "review_waits_device")])
@pytest.mark.parametrize("fix", ["fix_review", "fix_checks"])
def test_only_a_review_created_after_the_result_of_review_1_holds_review_2(fix: str, waits: bool, reason: str) -> None:
    """One that is older is the Review 1 itself, whose subagent runs on, so the machine gives Review 2 beside it. No
    row says which of them runs, so the table calls the missing Review 2 neither explained nor owed."""
    fixing = delivered(_given(fix))
    works = {**WORKS, "review_waits": waits}
    older = step(led(**WANTS["review_2"], **works), fixing, MINUTE)
    assert older.order is not None
    assert (older.step, older.order.kind) == ("review_2", "review_2")
    created = NOW + MINUTE / 2
    works |= {"helper_busy_since": created, "reviewing_since": created}
    newer = step(led(**WANTS["review_2"], **works), fixing, MINUTE)
    assert (newer.step, newer.wait_reason) == ("fixing", reason)
    one = Standing(NOW, "fixing", reason, None, HEAD, fix)
    assert [one.held(kind, HEAD) for kind in ("review_1", "review_2")] == [True, None]


@pytest.mark.parametrize("why", UNSEEN)
@pytest.mark.parametrize("at", ["checks", "observe", "fixing"])
def test_checks_the_coordinator_has_not_read_are_neither_red_nor_green_to_it(at: str, why: str) -> None:
    """GitHub showed a red check for hours that no read of the coordinator had brought: it could order nothing of it."""
    one = Standing(NOW, at, why)
    assert [kind for kind in WANTS if one.held(kind, HEAD, lambda fact: True)] == ["review_2", "fix_checks", RETRY]


def test_the_re_run_of_a_red_check_holds_the_first_review_as_long_as_it_is_red() -> None:
    """The review comes once the check runs again, or is no longer red, unless the re-run was lost with its session
    (`machine._rerun_held`). No row says which, so that case is not judged. Red on the old state: the table said that
    nothing held the review then."""
    one = Standing(NOW, "rerun", "rerun_pending", None, HEAD, machine.RERUN, NOW)
    said = [one.held("review_1", HEAD, {LIGHT_RED: red}.get) for red in (True, False, None)]
    assert said == [True, None, None]
    lost = step(led(ci="pending", lost=True), delivered(_given(RETRY)), MINUTE)
    assert (lost.step, lost.wait_reason) == ("rerun", "rerun_pending")
    assert one.held("review_1", HEAD, lambda fact: True, leads=False) is None
    assert Standing(NOW, "rerun", "checks_pending", None, HEAD, machine.RERUN, NOW).held("review_1", HEAD) is False


def test_while_the_hub_does_not_lead_only_a_job_holds_an_order_and_nothing_is_free() -> None:
    """The machine gives four orders then that it does not give while the hub leads, and ends a reason without a
    row: so no reason explains an order, and none that is missing makes one owed."""
    given, sure = set(), set()
    for (at, reason, own), answers in _answers(leads=False).items():
        one = Standing(NOW, at, reason, None, HEAD, own)
        for (kind, shows), waits in answers.items():
            if (kind, own) == (RETRY, machine.RERUN):
                continue
            held = one.held(kind, HEAD, shows.__contains__, leads=False)
            assert held is not False, (at, reason, own, kind)
            assert held is None or waits == {True}, (at, reason, own, kind)
            sure |= {(own, kind)} if held else set()
            led_too = one._replace(reason=reason or parity_waits.DELIVERED[at]).held(kind, HEAD, shows.__contains__)
            given |= {(own, kind)} if led_too and waits != {True} else set()
    assert given == parity_waits.UNLED
    assert {(kind, kind) for kind in WANTS} - sure == {(RETRY, RETRY)}  # every job holds its own kind
    assert Standing(NOW, "observe", "turn_open").held("review_1", HEAD, leads=False) is None
    drive = _of((0, "observe", {"reason": "turn_open"}))
    assert drive.waited("review_1", HEAD, NOW, None) is True
    assert _unled(drive).waited("review_1", HEAD, NOW, None) is None


def test_the_coordinator_lets_go_of_a_job_with_a_row_at_a_new_head_and_of_a_reason_without_one() -> None:
    """So a job of the head before that still stands is no word on the new head, and of a reason nobody knows."""
    unseen = set()
    for leads in (True, False):
        for state, holds, later, kinds in WAITS:
            if state.order is not None:
                state = replace(state, order=replace(state.order, leads=leads))  # noqa: PLW2901 - the same job
            for kind in kinds:
                shows = {**WANTS[kind], **holds, **(WANTS[kind] if kind == "conflict" else {})}
                before = step(facts(leads=leads, **shows), state, later)
                after = step(facts(leads=leads, head=OTHER, **shows), before, later + MINUTE)
                if before.order is not None:
                    assert store._rows(before, after, extra={}, started=False)[0], (kind, before.step)
                    assert after.order is None or after.order.head == OTHER
                elif not store._rows(before, after, extra={}, started=False)[0]:
                    unseen.add(before.wait_reason)
    assert unseen >= {"turn_open", "work_running", "change_unread"}
    given = Standing(NOW, "review_1", "review_running", None, HEAD, "review_1", NOW)
    assert [given.held("review_1", head, leads=leads) for head in (HEAD, OTHER) for leads in (True, False)] == [
        *(True, True),
        *(False, None),
    ]
    waits = Drive((Standing(NOW, "observe", "turn_open"),))
    assert waits.waited("review_1", OTHER, NOW + 10 * MINUTE, None) is True
    assert waits.waited("review_1", OTHER, NOW + 10 * MINUTE, None, came=NOW + 9 * MINUTE) is None


def _reasons(before: State, shows: dict[str, Any], later: timedelta, *, leads: bool) -> set[str]:
    """The reasons of the rows the hub writes of the decision."""
    after = step(facts(leads=leads, **shows), before, later)
    return {row["reason"] for row in store._rows(before, after, extra={}, started=False)[0] if "reason" in row}


def test_only_a_hub_that_leads_names_a_reason_that_proves_it() -> None:
    """Also one that ceased to lead and still holds a state with such a reason names none in a new row."""
    undecided = {machine.QUICK_RUNNING, machine.WORK_RUNNING, machine.OTHER_JOB, machine.HEAVY_QUEUE}
    assert set(machine.NAMED) - undecided == parity_led.PROOFS
    named, unled = set(), set()
    finished: dict[str, Any] = {"review1": clean(1), "review2": clean(2), "ci": "success"}
    done = step(led(**finished), delivered(step(led(**finished), State())), MINUTE)
    ended: list[dict[str, Any]] = [{"held": True}, {"hold": "not_admin"}, {"hold": machine.EARLIER_OPEN}]
    ended += [{"draft": True}, {"draft": False}]
    waits = [(state, {**WANTS[kind], **holds}, later) for state, holds, later, kinds in WAITS for kind in kinds]
    waits += [(done, {**finished, **shows}, MINUTE) for shows in ended]
    waits += [(done, shows, MINUTE) for shows in WANTS.values()]
    for state, shows, later in waits:
        for before in (state, replace(state, wait_reason=None)):
            named |= _reasons(before, shows, later, leads=True)
        for reason in (state.wait_reason, *sorted(parity_led.PROOFS)):
            unled |= _reasons(replace(state, wait_reason=reason), shows, later, leads=False)
    assert not unled & parity_led.PROOFS
    # an error of the machine itself, the word of the rows before ADR-4700, and a wait none of these facts has
    assert named >= parity_led.PROOFS - {machine.SILENT, machine.PERSON_ASKED, machine.REVIEW_WAITS_DEVICE}


def _unled(drive: Drive, led: parity_waits.Led = ()) -> Drive:
    """The `drive` of a task whose workgroup the hub led at the times `led` alone."""
    return Drive(tuple(one._replace(led=led) for one in drive.stood), drive.whole)


PARTS: list[tuple[parity_waits.Led, float, float | None, list[tuple[float, float | None, bool]]]] = [
    (parity_waits.ALWAYS, 0, None, [(0, None, True)]),
    ((), 0, None, [(0, None, False)]),
    (((NOW, NOW + 9 * MINUTE),), 0, 9, [(0, 9, True)]),
    (((NOW, NOW + 9 * MINUTE),), 3, 4, [(3, 4, True)]),  # shorter than a pass by itself
    (((NOW, NOW + 9 * MINUTE),), 8, 20, [(8, 20, False)]),  # by the cut
    (((NOW, NOW + 9 * MINUTE),), 5, 20, [(5, 9, True), (9, 20, False)]),
    (((NOW + 5 * MINUTE, None),), 0, 20, [(0, 5, False), (5, 20, True)]),
    (((NOW + 5 * MINUTE, None),), 0, None, [(0, 5, False), (5, None, True)]),
    (((NOW, NOW + 4 * MINUTE), (NOW + 8 * MINUTE, None)), 1, 20, [(1, 4, True), (4, 8, False), (8, 20, True)]),
    (((NOW, NOW + 4 * MINUTE), (NOW + 8 * MINUTE, None)), 5, 7, [(5, 7, False)]),
]


@pytest.mark.parametrize(("led", "since", "until", "expected"), PARTS)
def test_a_time_the_hub_led_in_part_is_cut_where_that_changed(
    led: parity_waits.Led, since: float, until: float | None, expected: list[tuple[float, float | None, bool]]
) -> None:
    found = parity_waits._parts(led, NOW + since * MINUTE, None if until is None else NOW + until * MINUTE)
    assert [((a - NOW) / MINUTE, None if b is None else (b - NOW) / MINUTE, leads) for a, b, leads in found] == expected


def test_a_wait_counts_for_the_part_of_its_time_the_hub_led() -> None:
    turn = _of((0, "observe", {"reason": "turn_open"}))
    free = _of((0, "observe", {}))
    end = NOW + 60 * MINUTE
    whole, first = ((NOW, end),), ((NOW, NOW + 30 * MINUTE),)
    said = [_unled(d, led).waited("review_1", HEAD, NOW, end) for d in (turn, free) for led in (whole, first, ())]
    assert said == [True, None, None, False, False, None]


def test_each_task_counts_for_the_time_the_hub_led_its_own_workgroup() -> None:
    """The first task's workgroup is led, the second's is not: from the second one's first row on nobody knows it."""
    turn = {"reason": "turn_open"}
    first, second = _of((0, "observe", turn)), _unled(_of((60, "observe", turn)))
    both = parity_waits.together((first, second))
    assert [one.led for one in both.stood] == [parity_waits.ALWAYS, ()]
    assert both.waited("review_1", HEAD, NOW, NOW + 60 * MINUTE) is True
    assert both.waited("review_1", HEAD, NOW, NOW + 90 * MINUTE) is None
    assert parity_waits.together((_unled(first), second)).waited("review_1", HEAD, NOW, NOW + 60 * MINUTE) is None
    rows = [parity_waits.Row(NOW, "observe", "turn_open")]
    led = ((NOW, None),)
    assert [one.led for one in Drive.of(rows, 7, (HEAD,), (Link(7, NOW),), led=led).stood] == [led]


@pytest.mark.parametrize("kind", WANTS)
def test_a_job_no_session_got_holds_every_order_while_the_hub_does_not_lead(kind: str) -> None:
    state = step(facts(**WANTS[kind]), State())
    assert state.order is not None
    one = Standing(NOW, state.step, None, state.order.kind, HEAD, state.order.kind)
    for other, wants in WANTS.items():
        # a job `rerun` ends once its retry has shown, also before a session got it (`machine._rerun_over`)
        ended = kind == RETRY and other in parity_waits.RERUN_ENDS
        # and it makes room for the fix of a review while nobody knows its red attempts (`machine._rerun_hidden`)
        gone = ended or (kind, other) == (RETRY, "fix_review")
        assert (_ident(step(facts(**wants), state, MINUTE)) == _ident(state)) is not gone, other
        own = (kind, other) == (RETRY, RETRY)
        unsaid = ended or (kind == RETRY and other in parity_waits.RERUN_UNSAID)
        assert one.held(other, HEAD, leads=False) is (None if unsaid else not own), other
    assert one.held("review_1", OTHER, leads=False) is None


@pytest.mark.parametrize("leads", [True, False])
def test_a_rerun_no_session_got_ends_once_its_retry_has_shown(leads: bool) -> None:
    """The machine ends a job `rerun` nobody got yet once the checks are known and none of its runs is red at its
    attempt any more (`machine._rerun_over`), led or not: green checks bring the Review 2, a head red at another
    attempt the fix. The table says the same: such a job holds the Review 2 only while the light checks were not
    green, and of the fix no kept row says it. Every other job no session got still holds both.

    Red on the old state: the table held every order but a conflict beside that job, so a Review 2 the coordinator
    owed after green checks counted as excused."""
    make = led if leads else facts
    state = step(make(**WANTS[RETRY]), State())
    assert state.order is not None
    assert state.order.delivered_at is None
    one = Standing(NOW, state.step, None, state.order.kind, HEAD, state.order.kind)
    for other in sorted(parity_waits.RERUN_ENDS):
        after = step(make(**WANTS[other]), state, MINUTE).order
        assert after is not None
        assert (after.kind, after.id == state.order.id) == (other, False)
        assert one.held(other, HEAD, leads=leads) is None
    green = one.held("review_2", HEAD, {parity_waits.LIGHT_GREEN: True}.get, leads=leads)
    assert green is (False if leads else None)  # unled nothing is free: the turn of the session may still hold it
    assert one.held("review_2", HEAD, {parity_waits.LIGHT_GREEN: False}.get, leads=leads) is True
    assert one.held("fix_checks", HEAD, {parity_waits.LIGHT_GREEN: True}.get, leads=leads) is None
    assert one.held("review_1", HEAD, {parity_waits.LIGHT_GREEN: True}.get, leads=leads) is None
    fix = Standing(NOW, "fixing", None, "fix_checks", HEAD, "fix_checks")
    assert fix.held("review_2", HEAD, {parity_waits.LIGHT_GREEN: True}.get, leads=leads) is True


def test_a_rerun_given_before_a_clean_review_1_holds_neither_that_review_nor_its_fix() -> None:
    """While the hub leads a red light check ends the wait for the reviews before a clean Review 1
    (`machine._ends_wait`), so the job `rerun` can stand without one. Once its runs are green the machine ends it and
    the Review 1 follows, or the fix of a review that found defects. No kept row says whether the retry had shown, so
    the table judges neither beside that job.

    Red on the old state: the table held both, so a missing Review 1 counted as excused."""
    red = {"ci": "failure", "rerun": ((5, 1),)}
    state = step(led(**red), State())
    assert state.order is not None
    assert (state.order.kind, state.order.delivered_at) == (machine.RERUN, None)
    one = Standing(NOW, state.step, None, state.order.kind, HEAD, state.order.kind)
    follows = {"review_1": {}, "fix_review": {"review1": Review(machine.DEFECTS, 201, NOW)}}
    assert set(follows) == parity_waits.RERUN_UNSAID
    for other, wants in follows.items():
        after = step(led(ci="success", **wants), state, MINUTE).order
        assert after is not None
        assert (after.kind, after.id == state.order.id) == (other, False)
        for leads in (True, False):
            assert one.held(other, HEAD, leads=leads) is None
            assert one.held(other, HEAD, {parity_waits.LIGHT_GREEN: True}.get, leads=leads) is None
    asked = Standing(NOW, "asked", None, "ask", HEAD)
    assert [asked.held(other, HEAD) for other in sorted(follows)] == [True, True]  # every other job still holds both


@pytest.mark.parametrize("at", ["checks", "observe", "fixing", "conflict"])
def test_checks_that_are_green_for_long_hold_no_review_2(at: str) -> None:
    one = Standing(NOW, at, "checks_pending")
    assert one.held("review_2", HEAD) is (True if at == "conflict" else None)
    assert one.held("review_2", HEAD, {parity_waits.LIGHT_GREEN: False}.get) is True
    green = one.held("review_2", HEAD, {parity_waits.LIGHT_GREEN: True}.get)
    assert green is (at == "conflict")  # its job stands until GitHub reports the head clean


@pytest.mark.parametrize("reason", ["fix_running", "checks_pending", "work_running"])
def test_a_running_fix_holds_the_orders_the_state_of_the_head_says(reason: str) -> None:
    """Of what no kept row says the case is not judged, and of work that may not be the fix's never explained."""
    sure = None if reason == "work_running" else True
    for (own, kind), fact in parity_waits.BESIDE_FIX.items():
        if own == machine.RERUN:  # a step of its own, in the test above
            continue
        one = Standing(NOW, "fixing", reason, None, HEAD, own)
        asked: list[str] = []

        def shows(name: str, asked: list[str] = asked) -> bool:
            asked.append(name)
            return True

        assert one.held(kind, HEAD, shows) is sure, (own, kind)
        assert asked == ([] if fact is None else [fact]) or kind == "review_1"
        if fact is not None:
            assert one.held(kind, HEAD) is None
            lifted = one.held(kind, HEAD, lambda name: False)
            assert lifted is (None if (reason, kind) == ("work_running", "review_1") else False)
        assert Drive((one,)).waited(kind, HEAD, NOW, None) is (True if fact is None and sure else None)
    # while the checks are pending again the Review 2 waits; once they are green it comes, the fix or not
    pending = Standing(NOW, "fixing", reason, None, HEAD, "fix_checks")
    assert pending.held("review_2", HEAD, lambda name: False) is (reason == "checks_pending")


@pytest.mark.parametrize("kind", WANTS)
def test_the_machine_gives_nothing_but_a_conflict_beside_a_job_no_session_got(kind: str) -> None:
    state = _given(kind)
    assert state.order is not None
    one = Standing(NOW, state.step, None, state.order.kind, HEAD, state.order.kind)
    for other, wants in WANTS.items():
        after = step(led(**wants), state, MINUTE).order
        assert after is not None
        ours = (kind, other) == (RETRY, RETRY)  # the coordinator's own job is no excuse of the missing attempt
        stays = after.id == state.order.id
        if kind == RETRY and other in parity_waits.RERUN_ENDS:
            # its retry has shown, so the job is over and the head's steps go on (`machine._rerun_over`); whether it
            # had shown no kept row says here
            assert not stays, other
            assert one.held(other, HEAD) is None, other
            continue
        if kind == RETRY and other in parity_waits.RERUN_UNSAID:
            # with these facts the job stays hidden before a Review 1 and makes room for the fix of a review
            # (`machine._rerun_hidden`), but no kept row says whether its retry had shown (the test above)
            assert stays is (other == "review_1"), other
            assert one.held(other, HEAD) is None, other
            continue
        assert one.held(other, HEAD) is (stays and not ours), other
    assert [one.held(other, OTHER) for other in WANTS] == [False] * len(WANTS)
    question = _asked("rounds")
    assert _ident(step(led(**WANTS[kind]), question, MINUTE)) == _ident(question)
    assert Standing(NOW, "asked", None, "ask", HEAD).held(kind, HEAD) is (None if kind == "conflict" else True)


@pytest.mark.parametrize(
    ("held", "reason"),
    [
        ({"hold": "not_admin"}, "person_merge"),
        ({"hold": "earlier_open"}, "earlier_open"),
        ({"hold": "no_change_yet"}, "no_change_yet"),
        ({"hold": None, "held": True}, "person_wait"),
    ],
)
def test_the_wait_of_a_finished_head_holds_no_order(held: dict[str, Any], reason: str) -> None:
    """Whatever keeps the hub from the merge, the machine gives each order as soon as the head asks for it."""
    done = State(step="done", repo=REPO, number=7, head=HEAD, since=NOW, closed_head=True)
    held = {"hold_read": True, **held}
    waits = step(led(review1=clean(1), review2=clean(2), ci="success", **held), done, MINUTE)
    assert (waits.step, waits.wait_reason, waits.order) == ("done", reason, None)
    for kind, wants in WANTS.items():
        assert step(led(**wants, **held), waits, MINUTE).order is not None, kind
        assert Standing(NOW, "done", reason).held(kind, HEAD) is False


@pytest.mark.parametrize("kind", WANTS)
def test_a_wait_for_a_person_holds_only_what_it_held_when_the_row_was_written(kind: str) -> None:
    """Since ADR-3398 the machine orders everything before Ready also then; a row of another step than `done` is from
    before that."""
    after = step(led(**WANTS[kind], held=True), State())
    assert after.order is not None
    assert after.wait_reason != "person_wait"
    assert Standing(NOW, "observe", "person_wait").held(kind, HEAD) is True


def test_every_reason_the_coordinator_can_write_is_in_the_table() -> None:
    """A reason the coordinator newly names fails here, and so does one of the audit's contract."""
    kept = DETAIL_SCHEMAS["task.mode_driver"]["properties"]["reason"]
    assert set(FORBIDS) == {reason for form in kept for reason in form["enum"]}
    assert set(FORBIDS) >= set(machine.WAITS)
    assert parity_waits.ALL == {*parity.ORDERS, RETRY} == set(WANTS)
    assert {kind for _, kind in parity_waits.BESIDE_FIX} <= parity_waits.ALL
    for always, in_step in FORBIDS.values():
        for held in (always, *in_step.values()):
            assert held.orders | held.unsure <= {*parity_waits.ALL, parity_waits.OWN}
            assert not held.orders & held.unsure
    assert dict(parity_waits.DELIVERED) == {**machine._BY_STEP, machine.QUICK: machine.QUICK_RUNNING}
    assert parity_waits.NOT_SAID in parity.NOT_JUDGED


def test_a_pass_of_the_coordinator_is_twice_its_interval() -> None:
    assert timedelta(seconds=2 * jobs.SWEEP_INTERVAL_SECONDS) == PASS


# --- the rows in their order


LINKED = ((7, -90),)


def _link(*link: float | None) -> Link:
    number, linked, *more = link
    assert number is not None
    assert linked is not None
    rival, closed, reopened, *_ = (*(None if at is None else NOW + at * MINUTE for at in more), None, None, None)
    return Link(int(number), NOW + linked * MINUTE, rival, closed, reopened)


def _of(
    *rows: tuple[float, str, dict[str, Any]], links: Sequence[tuple[float | None, ...]] = LINKED, **more: Any
) -> Drive:
    """`links`: number, since when, since when another task could drive it, and when it was closed for good."""
    named = {"handed_back": {"number": 7}}  # a hand-back names its pull request
    kept = [Row(NOW + minutes * MINUTE, name, **{**named.get(name, {}), **fields}) for minutes, name, fields in rows]
    named_links = [_link(*link) for link in links]
    return Drive.of(kept, 7, (HEAD,), named_links, **more)


def _told(drive: Drive) -> list[tuple[float, str, str | None]]:
    return [((one.at - NOW) / MINUTE, one.step, one.job or one.reason) for one in drive.stood]


JOB = {"job": "review_1", "head": HEAD}


def test_a_row_stands_until_the_next_one_of_the_same_pull_request() -> None:
    drive = _of(
        (0, "observe", {}),
        (0, "observe", {"reason": "turn_open"}),
        (5, "review_1", JOB),
        (6, "review_1", {**JOB, "reason": "undelivered"}),
        (7, "review_1", {}),  # a session got it
        (8, "review_1", {"reason": "review_late"}),
        (9, "review_1", {"reason": "review_running"}),
        (20, "review_1", {"reason": "turn_open", "number": 8}),  # another pull request of the task
        (30, "checks", {}),
    )
    assert _told(drive) == [
        (0, "observe", "turn_open"),
        (5, "review_1", "review_1"),
        (6, "review_1", "review_1"),
        (7, "review_1", "review_running"),
        (9, "review_1", "review_running"),
        (30, "checks", None),
    ]
    assert drive.at(NOW - MINUTE) is None
    assert drive.at(NOW + 6.5 * MINUTE) == Standing(
        NOW + 6 * MINUTE, "review_1", None, "review_1", HEAD, "review_1", NOW + 5 * MINUTE
    )
    # what stands after its delivery keeps the head of the job and when it was given
    kept = drive.at(NOW + 10 * MINUTE)
    assert kept is not None
    assert kept[3:7] == (None, HEAD, "review_1", NOW + 5 * MINUTE)
    # without a job in the step a row without a reason says nothing
    assert _told(_of((0, "review_1", {}))) == [(0, "review_1", None)]


def test_a_row_without_a_number_is_of_the_newest_pull_request() -> None:
    """The highest number linked by then that was not handed back, or the one whose head the row names."""
    links = ((7, -90), (9, 10), (3, -90))
    drive = _of(
        (0, "observe", {}),
        (20, "review_1", {"job": "review_1", "head": OTHER}),  # of #9
        (21, "review_1", {"number": 7, "reason": "turn_open"}),
        (30, "handed_back", {"number": 9}),
        (31, "checks", {}),  # #7 is the newest one again
        (32, "handed_back", {"number": 7}),
        (33, "observe", {}),  # of #3
        links=links,
    )
    assert _told(drive) == [
        (0, "observe", None),
        (21, "review_1", "turn_open"),
        (31, "checks", None),
        (32, "handed_back", None),
    ]
    # a row that names the head of #7 while a higher one is linked: the coordinator does not drive that one
    assert _told(_of((20, "review_1", JOB), (21, "review_1", {}), links=links))[0] == (20, "review_1", "review_1")
    # the numbered row of the pull request with the highest number says that it is not the newest one
    beside = _of((0, "observe", {"number": 7}), (1, "checks", {}), links=((7, -90), (3, -90)))
    assert _told(beside) == [(0, "observe", None)]
    # a job of a head the pull request never had is of another one with that number
    assert _told(_of((0, "review_1", {"job": "review_1", "head": OTHER, "number": 7}))) == []


SHARED: dict[str, tuple[list[tuple[float, str, dict[str, Any]]], tuple[tuple[float, ...], ...], int | None]] = {
    # rows, links, and whose the job of the last row is; None: nobody knows it
    "the newest one had the head": ([(5, "review_1", JOB)], ((7, -90), (8, -80)), 8),
    "the newer one was linked only later": ([(5, "review_1", JOB)], ((7, -90), (8, 7.5)), 7),
    "the newer one was linked while the pass went": ([(5, "review_1", JOB)], ((7, -90), (8, 6)), None),
    "another task could drive the newest one": ([(5, "review_1", JOB)], ((7, -90), (8, -80, -70)), None),
    "the newest one was handed back": (
        [(4, "handed_back", {"number": 8}), (5, "review_1", JOB)],
        ((7, -90), (8, -80)),
        None,
    ),
    # Review 2 of #3766: the task may have taken either of them again
    "both were handed back": (
        [(3, "handed_back", {"number": 7}), (4, "handed_back", {"number": 8}), (5, "review_1", JOB)],
        ((7, -90), (8, -80)),
        None,
    ),
    "both were handed back, and a number says it": (
        [(3, "handed_back", {"number": 7}), (4, "handed_back", {"number": 8}), (5, "review_1", {**JOB, "number": 7})],
        ((7, -90), (8, -80)),
        7,
    ),
    # so the lower one, which the task had taken again, is its newest one: it has the job, or the other one is back
    "the newest one was handed back after the lower one was taken again": (
        [
            (1, "handed_back", {"number": 7}),
            (2, "observe", {"number": 7}),
            (3, "handed_back", {"number": 8}),
            (5, "review_1", JOB),
        ],
        ((7, -90), (8, -80)),
        None,
    ),
    "a number says it": ([(5, "review_1", {**JOB, "number": 7})], ((7, -90), (8, -80)), 7),
    # the newest one of the task, which had another head: one of the two others had this one's
    "neither is the newest one": ([(5, "review_1", JOB)], ((7, -90), (8, -80), (9, -70)), None),
}


@pytest.mark.parametrize("name", SHARED)
def test_whose_a_row_is_that_names_a_shared_head_is_the_same_for_each_that_had_it(name: str) -> None:
    """Before, each pull request with the head took the job and the wait after it for its own."""
    rows, links, owner = SHARED[name]
    kept = [Row(NOW + at * MINUTE, step, **more) for at, step, more in rows]
    linked = [_link(*link) for link in links]
    job = ("review_1", HEAD, NOW + 5 * MINUTE)
    for number, other in ((7, 8), (8, 7)):
        drive = Drive.of(kept, number, (HEAD,), linked, beside={HEAD: {other}})
        own = () if owner != number else (job,)
        assert (drive.jobs, drive.unclear) == (own, (job,) if owner is None else ())
        last = drive.at(NOW + 5 * MINUTE)
        assert (last is not None and last.step == "review_1") is (owner == number)
        assert (last is not None and last.step == UNREAD) is (owner is None)
        gave = parity_waits.gave([drive], "review_1", HEAD, NOW, NOW + 9 * MINUTE)
        assert gave is (None if owner is None else owner == number)


def test_a_lower_pull_request_is_the_newest_again_once_the_higher_one_is_handed_back() -> None:
    drive = _of(
        (1, "handed_back", {"number": 7}),
        (2, "observe", {"number": 7}),
        (3, "handed_back", {"number": 8}),
        (4, "checks", {}),
        links=((7, -90), (8, -80)),
    )
    assert _told(drive) == [(1, "handed_back", None), (2, "observe", None), (4, "checks", None)]


def test_a_pull_request_handed_back_a_second_time_can_be_the_one_taken_again() -> None:
    """Both are handed back in the end, and the last row names neither a number nor a head."""
    told = (("handed_back", 6), ("observe", 6), ("handed_back", 6), ("handed_back", 7), ("observe", None))
    rows = [Row(NOW + at * MINUTE, step, number=number) for at, (step, number) in enumerate(told, 1)]
    links = [_link(number, -90) for number in (6, 7)]
    for number in (6, 7):
        last = Drive.of(rows, number, (HEAD,), links).at(NOW + 5 * MINUTE)
        assert last is not None, number
        assert last.step == UNREAD, number


@pytest.mark.parametrize("closed_first", [True, False])
def test_a_close_is_of_the_one_of_two_with_one_number_that_was_closed(closed_first: bool) -> None:
    """Review 2 at 7344f3d9 of #3903: the task was linked to both at the same time, and each took the close."""
    rows = [Row(NOW + 3 * MINUTE, "closed")]
    for own_closed in (True, False):
        links = [_link(7, -90, None, 2)._replace(own=own_closed), _link(7, -90)._replace(own=not own_closed)]
        drive = Drive.of(rows, 7, (HEAD,), links if closed_first else links[::-1], since=NOW - 90 * MINUTE)
        assert _told(drive) == ([(3, "closed", None)] if own_closed else []), own_closed


def test_the_heads_of_those_with_one_number_are_read_once_for_a_row(monkeypatch: pytest.MonkeyPatch) -> None:
    """Review 2 at 7344f3d9 of #3903: 100 repositories with a #7 share one history, which was read for each."""
    read: list[object] = []
    had = parity_waits._had

    def counted(times: Sequence[parity_waits.Time] | None, row: Row) -> bool:
        read.append(times)
        return had(times, row)

    monkeypatch.setattr(parity_waits, "_had", counted)
    others = [_link(7, index / 100 - 80) for index in range(100)]
    links = [_link(7, -90)._replace(own=True), *others, _link(8, -90)]
    times = {(HEAD, None): [(EVER, None)], (HEAD, 7): [(EVER, None)], (HEAD, 8): [(NOW + 60 * MINUTE, None)]}
    rows = [Row(NOW + 5 * MINUTE, "review_1", None, "review_1", HEAD)]
    drive = Drive.of(rows, 7, (HEAD,), links, beside={HEAD: {7, 8}}, times=times)
    assert len(read) == 3
    assert (drive.jobs, len(drive.unclear)) == ((), 1)


@pytest.mark.parametrize(("number", "owner"), [(None, None), (8, 8)])
def test_a_row_ends_the_hand_back_of_the_one_pull_request_it_names_alone(number: int | None, owner: int | None) -> None:
    """Both were handed back and the job at 3 took #7 again. Whether #8 is back as well when #7 has come to its head, no
    row without a number says."""
    rows = [
        Row(NOW + MINUTE, "handed_back", number=7),
        Row(NOW + 2 * MINUTE, "handed_back", number=8),
        Row(NOW + 3 * MINUTE, "review_1", None, "review_1", OTHER),
        Row(NOW + 15 * MINUTE, "review_1", None, "review_1", HEAD, number),
    ]
    links = [_link(7, -90), _link(8, -80)]
    came = {7: [(NOW + 10 * MINUTE, None)], 8: [(EVER, None)]}
    first, last = ("review_1", OTHER, NOW + 3 * MINUTE), ("review_1", HEAD, NOW + 15 * MINUTE)
    for own, other, heads in ((7, 8, (OTHER, HEAD)), (8, 7, (HEAD,))):
        times = {(HEAD, None): came[own], (HEAD, other): came[other]}
        drive = Drive.of(rows, own, heads, links, beside={HEAD: {other}}, times=times)
        before = (first,) if own == 7 else ()
        assert drive.jobs == (*before, *((last,) if own == owner else ())), own
        assert drive.unclear == ((last,) if owner is None else ()), own


def test_a_hand_back_from_before_the_link_of_a_double_is_of_the_first_one() -> None:
    """The task was linked to a pull request of another repository with the same number only at 5: that one is its
    newest one, and the first one was handed back."""
    links = ((6, -90), (7, -90), (7, 5))
    rows: tuple[tuple[float, str, dict[str, Any]], ...] = ((0, "handed_back", {}), (10, "observe", {}))
    assert _told(_of(*rows, links=links, since=NOW + 5 * MINUTE)) == [(10, "observe", None)]
    assert _told(_of(*rows, links=links, since=NOW - 90 * MINUTE)) == [(0, "handed_back", None)]


def test_a_job_no_session_got_yet_is_told_once() -> None:
    drive = _of((5, "review_1", JOB), (9, "review_1", {**JOB, "reason": "undelivered"}), (12, "review_1", JOB))
    assert drive.jobs == tuple(("review_1", HEAD, NOW + at * MINUTE) for at in (5, 12))
    assert drive.unclear == ()


def test_the_row_of_the_mode_s_end_is_no_job_and_leaves_the_end_the_last_word() -> None:
    """The hub's row of the end of the mode (`coordinator.store.end_rows`): it has the time of the end, and it names no
    number of the task's newest pull request, whose later rows without one would be nobody's then."""
    end: tuple[float, str, dict[str, Any]] = (10, OFF, {})
    on = (20, "review_1", {"reason": "review_running"})
    drive = _of((5, "review_1", JOB), (10, "observe", {"head": HEAD}), end, on)
    assert _told(drive) == [(5, "review_1", "review_1"), (10, OFF, None), (20, "review_1", "review_running")]
    assert drive.jobs == (("review_1", HEAD, NOW + 5 * MINUTE),)
    numbered = _of((5, "review_1", JOB), (10, "observe", {"head": HEAD, "number": 7}), end, on)
    assert _told(numbered) == [(5, "review_1", "review_1"), (10, OFF, None)]


BACK: tuple[float, str, dict[str, Any]] = (10, "handed_back", {})


@pytest.mark.parametrize(
    ("rows", "links", "driven"),
    [
        # the task has no other pull request, or its other one is closed
        ([BACK, (20, "observe", {}), (30, "checks", {})], LINKED, 20),
        ([BACK, (15, "start", {}), (20, "observe", {})], LINKED, 20),
        ([BACK, (12, "closed", {}), (20, "observe", {})], ((3, -90, None, 11), *LINKED), 20),
        # it is not, or it was closed itself: until the row of that came
        ([BACK, (12, "closed", {}), (20, "observe", {})], ((3, -90), *LINKED), None),
        # its other one goes on: until a row says who the newest one is again
        ([BACK, (12, "observe", {}), (20, "checks", {})], ((3, -90), *LINKED), None),
        ([BACK, (12, "observe", {}), (20, "review_1", JOB), (21, "review_1", {})], ((3, -90), *LINKED), 20),
        ([BACK, (12, "observe", {}), (20, "checks", {"number": 3}), (21, "observe", {})], ((3, -90), *LINKED), 21),
        # it is not the newest one any more: its rows name it, and the higher one has those without a number
        ([BACK, (20, "observe", {"number": 7}), (21, "handed_back", {"number": 9})], (*LINKED, (9, 15)), 20),
        ([BACK, (20, "observe", {"number": 7}), (21, "closed", {})], (*LINKED, (9, 15)), 20),
        # one handed back before it stays handed back while a row says nothing else
        ([(5, "handed_back", {"number": 3}), BACK, (20, "observe", {"number": 3})], ((3, -90), *LINKED), None),
    ],
)
def test_a_handed_back_pull_request_is_driven_again_from_the_first_row_that_says_so(
    rows: list[tuple[float, str, dict[str, Any]]], links: Sequence[tuple[int, float]], driven: float | None
) -> None:
    """No row says that the hand-back ended (ADR-3398)."""
    drive = _of((0, "observe", {}), *rows, links=links)
    begun = [(began - NOW) / MINUTE for began, _ in drive.periods(NOW + 10 * MINUTE, None)]
    assert begun == ([] if driven is None else [driven])


def test_a_hand_back_that_names_no_pull_request_ends_no_drive() -> None:
    """The coordinator names each one it knows (`coordinator.store.hand_backs`), so it is of another one."""
    drive = _of((0, "observe", {"reason": "silent"}), (10, "handed_back", {"number": None, "reason": "not_named"}))
    assert _told(drive) == [(0, "observe", "silent")]
    assert drive.waited("review_1", HEAD, NOW, None) is False


def test_without_facts_of_the_newest_pull_request_the_coordinator_decides_none() -> None:
    drive = _of(
        (0, "observe", {"number": 7}),
        (5, "start", {"reason": "not_read_yet"}),
        (6, "checks", {"number": 7}),  # still paused
        (9, "observe", {}),  # the newest one has facts again
        links=((7, -90), (9, -90)),
    )
    assert _told(drive) == [(0, "observe", None), (5, "start", None), (9, "checks", None)]
    assert drive.waited("review_1", HEAD, NOW + 5 * MINUTE, NOW + 9 * MINUTE) is True
    assert _told(_of((0, "start", {}), (1, "observe", {}))) == [(0, "start", None), (1, "observe", None)]
    handed = _of((0, "start", {}), (1, "handed_back", {"number": 7}))
    assert _told(handed) == [(0, "start", None), (1, "handed_back", None)]


@pytest.mark.parametrize("ends", ["handed_back", "closed", OFF])
def test_a_pull_request_is_driven_until_the_coordinator_lets_go_of_it(ends: str) -> None:
    drive = _of((0, "observe", {"reason": "turn_open"}), (60, ends, {}))
    for minutes, expected in (
        *((-5, False), (-2, False), (-1.9, True), (0, True)),
        *((57.9, True), (58, True), (58.1, False), (60, False), (70, False)),
    ):
        assert drive.driven(NOW + minutes * MINUTE) is expected, minutes
    # what was read begins with a row of that time: nobody knows what stood before
    assert replace(drive, whole=False).driven(NOW - MINUTE) is None
    assert replace(drive, whole=False).driven(NOW) is True
    assert Drive().driven(NOW) is False
    assert Drive(whole=False).driven(NOW) is None
    # a row of another step in between makes no gap, and one of another task's end none either
    parts = _of((0, "observe", {}), (1, "checks", {}), (1.5, "observe", {}))
    assert parts.driven(NOW) is True


def test_an_order_waits_only_while_the_reasons_name_it_without_a_gap() -> None:
    since, until = NOW, NOW + 90 * MINUTE

    def waited(*rows: tuple[float, str, dict[str, Any]], kind: str = "review_1", end: Any = until) -> bool | None:
        return _of(*rows).waited(kind, HEAD, since, end)

    turn = {"reason": "turn_open"}
    assert waited((-5, "observe", turn)) is True
    assert waited((-5, "observe", turn), end=None) is True
    assert waited((-5, "observe", {}), (2, "observe", turn)) is True  # a pass after the intent
    assert waited((-5, "observe", {}), (2.1, "observe", turn)) is False
    # it began to drive the pull request only then: a pass later it owes the order
    assert waited((2.1, "observe", turn)) is True
    assert waited((5, "observe", {}), (7, "observe", turn)) is True
    assert waited((5, "observe", {}), (7.1, "observe", turn)) is False
    assert waited() is True  # nobody drove it
    assert waited((-5, "observe", turn), (40, "observe", {"reason": "silent"})) is False
    assert waited((-5, "observe", turn), (40, "observe", {"reason": "merge_unknown"})) is True
    assert waited((-5, "observe", turn), (89, "observe", {})) is False  # it had begun to go on
    assert waited((-5, "observe", turn), (90, "observe", {})) is True
    # from the hand-back on nobody owes the order until the coordinator drives the pull request again
    assert waited((-5, "observe", turn), (40, "handed_back", {})) is True
    assert waited((-5, "observe", turn), (40, "handed_back", {}), (50, "observe", {"number": 7})) is False
    assert waited((-5, "observe", turn), (40, OFF, {}), (50, "observe", turn)) is True
    assert waited((-5, "observe", turn), (3, OFF, {}), (5, "observe", {})) is False
    assert waited((-5, "observe", turn), (3, OFF, {}), (88.1, "observe", {})) is True  # for less than a pass
    assert waited((-5, "handed_back", {})) is True
    # the wait for a turn names a fix of red checks in some of its cases only
    assert waited((-5, "observe", turn), kind="fix_checks") is None
    assert waited((-5, "observe", turn), (40, "observe", {}), kind="fix_checks") is False


def test_one_coordinator_drives_the_pull_request_at_a_time() -> None:
    """The one with the newest row; one another task took the pull request from writes no row of that."""
    first = _of((0, "observe", {"reason": "turn_open"}), (30, "checks", {}), (60, "handed_back", {}))
    second = _of((10, "observe", {}), (20, "handed_back", {}), (40, "review_1", JOB))
    assert _told(together([first, second])) == [
        *((0, "observe", "turn_open"), (10, "observe", None), (20, "observe", "turn_open"), (30, "checks", None)),
        (40, "review_1", "review_1"),
    ]
    assert together([first]) == first
    assert together([]) == Drive()
    assert together([first, second]).periods(NOW, None) == [(NOW, None)]
    assert first.periods(NOW - MINUTE, None) == [(NOW, NOW + 60 * MINUTE)]
    # what one task's rows from before the first one read say stays unknown until another one drives the pull request
    late = replace(_of((30, "handed_back", {})), whole=False)
    known = together([late, second])
    assert [one.step for one in known.stood] == [UNREAD, "observe", UNREAD, "handed_back", "review_1"]
    assert (known.driven(NOW), known.driven(NOW + 10 * MINUTE), known.driven(NOW + 25 * MINUTE)) == (None, True, None)
    assert known.periods(NOW, NOW + 30 * MINUTE, unread=True) == [
        (NOW, NOW + 10 * MINUTE),
        (NOW + 20 * MINUTE, NOW + 30 * MINUTE),
    ]


def test_a_conflict_job_holds_the_head_until_github_reports_it_clean() -> None:
    job = {"job": "conflict", "head": HEAD}
    drive = _of((0, "conflict", job), (1, "conflict", {}), (2, "conflict", {"reason": "fix_running"}))
    for kind in parity.ORDERS:
        assert drive.waited(kind, HEAD, NOW, None) is True, kind
        assert drive.cleared([NOW + 30 * MINUTE]).waited(kind, HEAD, NOW, None) is False, kind
        assert drive.cleared([NOW + 30 * MINUTE]).waited(kind, HEAD, NOW, NOW + 31 * MINUTE) is True, kind
    # the coordinator went on within the pass, or stood in another step then
    after = _of((0, "conflict", job), (31, "observe", {"reason": "turn_open"}))
    assert after.cleared([NOW - MINUTE, NOW + 30 * MINUTE, NOW + 40 * MINUTE]) == after


@pytest.mark.parametrize(
    ("rows", "links", "told"),
    [
        # taken over later: until then it was the task's, whoever is responsible today
        ([(0, "observe", {}), (20, "checks", {})], ((7, -90, 10), (3, -90)), [(0, "observe"), (20, UNREAD)]),
        # nobody knows whether the row is of #9 or of #7
        ([(0, "observe", {}), (20, "checks", {})], ((7, -90), (9, 5, 10)), [(0, "observe"), (20, UNREAD)]),
        # a head says which one it is of
        ([(20, "review_1", JOB)], ((7, -90), (9, 5, 10)), [(20, "review_1")]),
        ([(20, "review_1", {"job": "review_1", "head": OTHER})], ((7, -90), (9, 5, 10)), []),
        # it is the only one the row can be of
        ([(20, "observe", {})], ((7, -90, 10),), [(20, "observe")]),
        ([(20, "observe", {})], ((9, -90, 10), (8, -90), (7, -90)), []),
        # a number says it itself
        ([(20, "observe", {"number": 7})], ((7, -90), (9, 5, 10)), [(20, "observe")]),
        # the other task's link comes after the row
        ([(20, "observe", {})], ((7, -90, 22.1), (3, -90)), [(20, "observe")]),
        # or in the pass of the row
        ([(20, "observe", {})], ((7, -90, 21), (3, -90)), [(20, UNREAD)]),
    ],
)
def test_a_row_without_a_number_is_unknown_where_another_task_could_drive_the_newest_one(
    rows: list[tuple[float, str, dict[str, Any]]], links: Sequence[tuple[float, ...]], told: list[tuple[float, str]]
) -> None:
    """No row keeps which of several tasks with the mode drove a pull request then (`coordinator.store.SOLE`)."""
    drive = _of(*rows, links=links)
    assert [(at, name) for at, name, _ in _told(drive)] == told
    if told and told[-1][1] == UNREAD:
        assert drive.driven(NOW + 30 * MINUTE) is None
