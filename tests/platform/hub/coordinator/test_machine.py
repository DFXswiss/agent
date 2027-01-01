"""U-HUB-coordinator machine: the state machine of the working mode `coordinator` and the texts of its jobs
(ADR-1417 sections 3 to 5; `agent_hub.coordinator.machine`, `agent_hub.coordinator.texts`), without a database."""

from __future__ import annotations

import itertools
import json
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any, cast
from uuid import UUID

import pytest

from agent_hub.audit.detail_schemas import DETAIL_SCHEMAS
from agent_hub.automerge import declared, ignores
from agent_hub.coordinator import machine, store, texts
from agent_hub.coordinator.machine import Facts, Order, Review, State, decide
from agent_hub.pulls import a38_reviews
from agent_hub.supervision.rules import DELIVERY_BOUND

NOW = datetime(2026, 12, 16, 12, 0, tzinfo=UTC)
ROOT = Path(__file__).resolve().parents[4]
HEAD = "a" * 40
OTHER = "b" * 40
REPO = "invented-org/invented-core"
_ids = itertools.count(1)


def make_id() -> UUID:
    return UUID(int=(0x0193 << 112) | (0x7 << 76) | (0x2 << 62) | next(_ids))


def facts(**changes: object) -> Facts:
    base = Facts(
        repo=REPO,
        number=7,
        open=True,
        head=HEAD,
        draft=True,
        labels=("platform",),
        private=False,
        mergeable="clean",
        ci="none",
        review1=None,
        review2=None,
        turn_ended=True,
        fixer=False,
        carry_on=True,  # the switch `coordinator_review_carry` on; without a judgement it changes nothing
    )
    return replace(base, **changes)  # type: ignore[arg-type]


def clean(run: int, at: datetime = NOW) -> Review:
    return Review(machine.NO_DEFECT, 100 + run, at)


def step(found: Facts | None, state: State, later: timedelta = timedelta()) -> State:
    return decide(found, state, NOW + later, make_id)


def delivered(state: State) -> State:
    """The state after the device handed its job to the session."""
    assert state.order is not None
    return replace(state, order=replace(state.order, delivered_at=NOW, session_id=UUID(int=7)))


def test_without_a_pull_request_the_machine_waits_in_start() -> None:
    assert step(None, State()) == State()
    rounds = replace(State(), step=machine.CHECKS, rounds=3)
    assert step(None, rounds) == State(rounds=3)  # the pull request is gone from the hub's state: start again


def test_without_a_pull_request_the_start_names_why() -> None:
    """The second live test of the mode (2026-12-21): a task that stays in `start` names why the hub has no pull
    request of it, with auto-merge's reasons; a new reason is a new state, the same one is none."""
    tied = decide(None, State(), NOW, make_id, ("not_tied", None, ()))
    assert (tied.step, tied.start_reason, tied.start_code, tied.start_read) == (machine.START, "not_tied", None, ())
    assert decide(None, tied, NOW, make_id, ("not_tied", None, ())) == tied
    unread = decide(None, tied, NOW, make_id, ("read_failed", "not_configured", ()))
    assert (unread.step, unread.start_reason, unread.start_code) == (machine.START, "read_failed", "not_configured")
    assert State.of(unread.json(NOW)) == unread
    assert State.of({key: value for key, value in unread.json(NOW).items() if not key.startswith("start_")}) == State()
    gone = decide(None, replace(State(), step=machine.CHECKS, rounds=3), NOW, make_id, ("not_read_yet", None, ()))
    assert gone == State(rounds=3, start_reason="not_read_yet")
    observed = step(facts(turn_ended=False), unread)  # the pull request is read: the reason is gone
    assert (observed.step, observed.start_reason, observed.start_code) == (machine.OBSERVE, None, None)
    closed = step(facts(open=False), unread)  # read first when it is closed already: no reason either
    assert (closed.step, closed.start_reason, closed.start_code) == (machine.CLOSED, None, None)


def test_the_start_keeps_the_failed_read_and_starts_anew_only_for_a_new_reason_or_code() -> None:
    """E-88 (Review 2 of #1880): GitHub's error and the account's quota stay on the state of `read_throttled` and
    `read_failed`; a moving time or count of the same failed read only updates them, a new code is a new start."""
    at, reset = ("read_at", "2026-12-21T07:40:00.000Z"), ("read_reset_at", "2026-12-21T08:00:00.000Z")
    first = (at, ("read_remaining", 0), reset)
    throttled = decide(None, State(), NOW, make_id, ("read_throttled", "rate_limited", first))
    assert (throttled.start_reason, throttled.start_code) == ("read_throttled", "rate_limited")
    assert throttled.start_read == first
    assert decide(None, throttled, NOW, make_id, ("read_throttled", "rate_limited", first)) == throttled
    later = (
        ("read_at", "2026-12-21T07:50:00.000Z"),
        ("read_remaining", 0),
        ("read_reset_at", "2026-12-21T08:10:00.000Z"),
    )
    moved = decide(None, throttled, NOW, make_id, ("read_throttled", "rate_limited", later))
    assert moved == replace(throttled, start_read=later)  # the same reason and code: only the read moves
    status = (("read_status", 503),)
    failed = decide(None, replace(moved, rounds=2), NOW, make_id, ("read_failed", "unavailable", status))
    assert failed == State(rounds=2, start_reason="read_failed", start_code="unavailable", start_read=status)
    assert State.of(failed.json(NOW)) == failed
    assert failed.json(NOW)["start_read"] == {"read_status": 503}
    assert State.of({**failed.json(NOW), "start_read": "not an object"}).start_read == ()
    assert step(facts(open=False), failed).start_read == ()  # closed: no failed read either
    assert step(facts(turn_ended=False), failed).start_read == ()  # observed: none


def test_a_silent_wait_names_its_reason() -> None:
    """Item 6b of the second live test: a step that waits without a job names why; a new reason or code is a new
    state, a moved failed read alone only updates it, and a job, a new step or `closed` clears it."""
    pending = facts(review1=clean(1), review2=clean(2), ci="pending", wait=("read_failed", "not_configured", ()))
    waiting = step(pending, State())
    assert (waiting.step, waiting.wait_reason, waiting.wait_code, waiting.order) == (
        machine.CHECKS,
        "read_failed",
        "not_configured",
        None,
    )
    assert step(pending, waiting, timedelta(minutes=5)) == waiting  # the same reason: nothing new
    read = (("read_at", "2026-12-21T16:44:00.000Z"), ("read_status", 500))
    moved = step(replace(pending, wait=("read_failed", "not_configured", read)), waiting, timedelta(minutes=6))
    assert moved == replace(waiting, wait_read=read)  # the failed read moved: kept, no new reason
    later = step(replace(pending, wait=(machine.CHECKS_PENDING, None, ())), moved, timedelta(minutes=7))
    assert (later.step, later.wait_reason, later.wait_code, later.wait_read) == (
        machine.CHECKS,
        "checks_pending",
        None,
        (),
    )
    assert State.of(later.json(NOW)) == later
    old = {key: value for key, value in later.json(NOW).items() if not key.startswith("wait_")}
    assert State.of(old) == replace(later, wait_reason=None)  # a state stored before the wait reasons reads as before
    closing = step(replace(pending, ci="success", wait=machine.NO_WHY), later, timedelta(minutes=8))
    assert closing.order is not None
    assert (closing.order.kind, closing.wait_reason) == ("closing", None)  # a job is the reason now
    asked = step(pending, waiting, machine.CHECKS_WAIT * 2)
    assert asked.order is not None
    assert (asked.step, asked.wait_reason) == (machine.ASKED, None)
    fixer = step(facts(mergeable="conflict", fixer=True), State())
    assert (fixer.step, fixer.wait_reason, fixer.order) == (machine.CONFLICT, "auto_fix", None)
    listing = step(facts(mergeable="conflict", overlap_pending=True), State())
    assert (listing.step, listing.wait_reason) == (machine.CONFLICT, "conflict_list")
    assert step(facts(mergeable="conflict", overlap_pending=True), listing, timedelta(minutes=1)) == listing
    closed = step(facts(open=False), later)
    assert (closed.step, closed.wait_reason, closed.wait_read) == (machine.CLOSED, None, ())
    # the session's turn opens during the wait (Review 1 of #1944): the reason before may not hold, `turn_open`
    busy = step(replace(pending, ci="success", turn_ended=False), later, timedelta(minutes=9))
    assert (busy.step, busy.wait_reason, busy.order) == (machine.CHECKS, "turn_open", None)
    unread = step(replace(pending, turn_ended=False), later, timedelta(minutes=9))
    assert unread.wait_reason == "turn_open"  # unreadable facts too: nothing is decided while the turn runs
    again = step(pending, busy, timedelta(minutes=10))  # the turn ended: the step names its own reason again
    assert (again.step, again.wait_reason, again.wait_code) == (machine.CHECKS, "read_failed", "not_configured")
    reviewing = delivered(step(facts(), State()))
    assert step(facts(turn_ended=False), reviewing, timedelta(minutes=1)) == reviewing  # a job is its reason


def test_a_new_head_starts_the_head_s_steps_and_waits_for_the_turn() -> None:
    state = step(facts(turn_ended=False), State())
    assert (state.step, state.head, state.repo, state.number, state.order) == (machine.OBSERVE, HEAD, REPO, 7, None)
    assert step(facts(turn_ended=False), state) == state  # the session's turn runs: nothing is decided


def test_review_1_is_ordered_retried_once_and_then_asked() -> None:
    first = step(facts(), State())
    assert first.order is not None
    assert (first.step, first.tries, first.order.kind, first.order.run, first.order.head) == (
        "review_1",
        1,
        "review_1",
        1,
        HEAD,
    )
    assert step(facts(), first) == first  # not delivered yet
    first = delivered(first)
    assert step(facts(), first, timedelta(hours=1)) == first  # within REVIEW_WAIT
    second = step(facts(), first, machine.REVIEW_WAIT + timedelta(seconds=1))
    assert (second.step, second.tries) == ("review_1", 2)
    asked = step(facts(), delivered(second), machine.REVIEW_WAIT * 3)
    assert asked.order is not None
    assert (asked.step, asked.order.kind, asked.order.reason, asked.order.run) == ("asked", "ask", "no_verdict", 1)
    assert step(facts(), delivered(asked), timedelta(days=1)) == delivered(asked)  # asked: waits for a person


def test_a_state_nobody_can_read_goes_on_as_the_wait_for_a_review_that_may_run() -> None:
    """`machine.rebuilt` (ADR-1417, addendum "One failing pull request stops no other")."""
    stored = delivered(replace(step(facts(), State()), rounds=3, closed_head=True, conflict_given=True)).json(NOW)
    broken = {key: value for key, value in stored.items() if key != "since"} | {"carry": "no list of runs"}
    found = machine.rebuilt(broken, facts(), NOW)
    assert (found.step, found.order, found.tries, found.since) == ("review_1", None, 1, NOW)
    assert (found.rounds, found.closed_head, found.conflict_given, found.carry) == (3, True, True, ())
    assert State.of(found.json(NOW)) == found
    assert step(facts(), found, timedelta(hours=1)).order is None  # the hub does not know that no review runs
    again = step(facts(), found, machine.REVIEW_WAIT + timedelta(seconds=1))
    assert again.order is not None
    assert (again.order.kind, again.tries) == ("review_1", 2)
    # a result the hub holds moves it on: Review 2 may be running then
    second = machine.rebuilt(broken, facts(review1=clean(1)), NOW)
    assert (second.step, second.order) == ("review_2", None)
    # another head: nothing of the head before counts for it
    other = machine.rebuilt(broken, facts(head=OTHER), NOW)
    assert (other.head, other.closed_head, other.conflict_given, other.rounds) == (OTHER, False, False, 3)
    assert machine.rebuilt(broken, None, NOW) == State()
    assert machine.rebuilt({}, facts(), NOW).step == "review_1"
    assert step(facts(open=False), found).step == "closed"


@pytest.mark.parametrize(
    ("named", "running"),
    [
        ({"step": "review_2"}, False),
        ({"order": {"kind": "review_2"}}, False),
        ({"step": "rerun", "running": 2}, False),
        ({}, True),
    ],
    ids=["its step", "its job", "a run that goes on", "a review that runs"],
)
def test_a_review_2_that_may_run_is_not_ordered_again_while_a_light_check_runs_again(
    named: dict[str, object], running: bool
) -> None:
    """Red before: the state became the wait for Review 1, whose result was there, so Review 2 was ordered a second time
    once the light check was green again."""
    broken = {"repo": REPO, "number": 7, "head": HEAD, **named}
    first = clean(1, NOW - timedelta(minutes=10))
    known = facts(leads=True, records=True, helpers_read=True, review1=first, ci="pending")
    if running:
        known = replace(known, reviewing_since=NOW - timedelta(minutes=9), helper_busy_since=NOW - timedelta(minutes=9))
    found = machine.rebuilt(broken, known, NOW)
    assert (found.step, found.order) == ("review_2", None)
    waiting = step(known, found)
    green = step(replace(known, ci="success"), waiting, timedelta(minutes=5))
    assert (green.step, green.order) == ("review_2", None)
    # without a sign of a Review 2 it waits for the light checks, as for every head
    plain = facts(leads=True, records=True, helpers_read=True, review1=clean(1), ci="pending")
    unsigned = step(plain, machine.rebuilt({**broken, "step": "checks", "order": None, "running": None}, plain, NOW))
    assert (unsigned.step, unsigned.order) == ("checks", None)
    # nor does what the state says of another head count
    other = replace(plain, head=OTHER)
    assert machine.rebuilt({**broken, "step": "review_2"}, other, NOW).step == "review_1"
    # nor of another pull request with this head; a state without its number may be of this one
    assert machine.rebuilt({**broken, "number": 8, "step": "review_2"}, plain, NOW).step == "review_1"
    assert machine.rebuilt({**broken, "number": None, "step": "review_2"}, plain, NOW).step == "review_2"


@pytest.mark.parametrize("minutes", [9, 0], ids=["before the result", "with the result"])
def test_the_helper_of_a_clean_review_1_is_no_review_2_when_the_state_cannot_be_read(minutes: int) -> None:
    """Review 1 has its result, its helper still runs, and a light check is pending. Red before: the helper was taken
    for a Review 2, and once it ended Review 2 was ordered before the check was green."""
    began, broken = NOW - timedelta(minutes=minutes), {"repo": REPO, "number": 7, "head": HEAD, "step": "review_1"}
    ended = facts(leads=True, records=True, helpers_read=True, review1=clean(1), ci="pending")
    runs = replace(ended, reviewing_since=began, helper_busy_since=began)
    found = machine.rebuilt(broken, runs, NOW)
    assert (found.step, found.order) == ("review_1", None)
    waiting = step(runs, found)
    assert (waiting.step, waiting.order) == ("checks", None)
    later = step(ended, waiting, machine.REVIEW_IDLE * 2)  # the helper ended, the light check did not
    assert (later.step, later.order) == ("checks", None)
    green = step(replace(ended, ci="success"), later, machine.REVIEW_IDLE * 2 + timedelta(minutes=1)).order
    assert green is not None
    assert green.kind == "review_2"


def test_a_new_head_nobody_counted_is_observed_when_the_state_cannot_be_read() -> None:
    """Red before: it became the wait for a Review 1 nobody ordered, which an empty head then got."""
    broken = {"step": "review_1", "head": HEAD}
    unread = facts(head=OTHER, change_read=False)
    found = machine.rebuilt(broken, unread, NOW)
    assert (found.step, found.head, found.order, found.tries) == ("observe", OTHER, None, 0)
    waiting = step(unread, found)
    assert (waiting.step, waiting.order) == ("observe", None)
    empty = step(facts(head=OTHER, unchanged=True), waiting, machine.REVIEW_WAIT + timedelta(seconds=1))
    assert (empty.step, empty.order) == ("observe", None)
    counted = step(facts(head=OTHER), waiting, timedelta(minutes=1)).order
    assert counted is not None
    assert (counted.kind, counted.head) == ("review_1", OTHER)
    # the head the state names may have a review that runs, counted or not
    assert machine.rebuilt(broken, facts(change_read=False), NOW).step == "review_1"
    # but not while it names another pull request with that head
    assert machine.rebuilt({**broken, "number": 8}, facts(change_read=False), NOW).step == "observe"


def test_a_head_only_observed_stays_so_while_nobody_counted_it_and_its_state_cannot_be_read() -> None:
    """Red before: the same head became the wait for a Review 1 nobody ordered, for the whole `REVIEW_IDLE`."""
    unread = facts(change_read=False)
    broken = {"repo": REPO, "number": 7, "head": HEAD, "step": "observe", "order": None, "carry": "no list of runs"}
    found = machine.rebuilt(broken, unread, NOW)
    assert (found.step, found.head, found.order, found.tries) == ("observe", HEAD, None, 0)
    counted = step(facts(), found, timedelta(minutes=1)).order
    assert counted is not None
    assert (counted.kind, counted.head) == ("review_1", HEAD)
    late = step(unread, found, machine.REVIEW_IDLE + timedelta(seconds=1)).order
    assert late is not None
    assert (late.kind, late.reason) == ("review_1", counted.reason)
    empty = step(facts(unchanged=True), found, machine.REVIEW_IDLE + timedelta(seconds=1))
    assert (empty.step, empty.order) == ("observe", None)  # the count came late and says that nothing changed
    # whatever may stand for a job or a review that runs keeps the wait for it
    jobs: list[dict[str, object]] = [{"order": "no order"}, {"running": 1}, {"tries": 1}, {"held_run": 1}]
    signs: list[dict[str, object]] = [*jobs, {"step": "review_1"}]
    for sign in signs:
        assert machine.rebuilt({**broken, **sign}, unread, NOW).step == "review_1", sign
    # and so does a review that runs by the facts: no second one is ordered beside it
    began = NOW - timedelta(minutes=5)
    busy = replace(unread, helpers_read=True, helper_busy_since=began)
    for runs in (busy, replace(busy, leads=True, reviewing_since=began)):
        waiting = machine.rebuilt(broken, runs, NOW)
        assert waiting.step == "review_1", runs.leads
        assert step(runs, waiting, machine.REVIEW_IDLE + timedelta(seconds=1)).order is None, runs.leads
    # and so does a state that does not say which pull request it is of
    assert machine.rebuilt({**broken, "number": None}, unread, NOW).step == "review_1"


def test_a_review_the_session_started_itself_keeps_its_wait_when_the_state_cannot_be_read() -> None:
    """ADR-1417, "The way back for a state the machine cannot read". Red before: the hub ties such a review to no pull
    request yet, so the head was only observed again, with the reason `change_unread`."""
    began = NOW - timedelta(minutes=5)
    broken = {"repo": REPO, "number": 7, "head": HEAD, "step": "observe", "order": None, "carry": "no list of runs"}
    runs = facts(leads=True, change_read=False, helpers_read=True, helper_busy_since=began, own_review_since=began)
    waits = replace(runs, review_waits=True, review_began=began, review_created=began)
    for found, reason in ((waits, "review_waits_device"), (runs, "review_running")):
        state = machine.rebuilt(broken, found, NOW)
        assert (state.step, state.order) == ("review_1", None), reason
        for later in (timedelta(), machine.REVIEW_IDLE + timedelta(seconds=1)):
            waiting = step(found, state, later)
            assert (waiting.step, waiting.order, waiting.wait_reason) == ("review_1", None, reason)
    # without the lead the hub reads no such review
    assert machine.rebuilt(broken, replace(runs, leads=False, helper_busy_since=None), NOW).step == "observe"


def test_a_head_without_a_change_is_observed_again_when_its_state_cannot_be_read() -> None:
    """Red before: it became the wait for a Review 1 nobody ordered, which was then ordered for an empty head."""
    empty = facts(unchanged=True)
    found = machine.rebuilt({"step": "observe", "head": HEAD}, empty, NOW)
    assert (found.step, found.order, found.tries, found.since) == ("observe", None, 0, NOW)
    later = step(empty, found, machine.REVIEW_WAIT + timedelta(seconds=1))
    assert (later.step, later.order) == ("observe", None)
    pushed = step(facts(head=OTHER), later, machine.REVIEW_WAIT * 2).order
    assert pushed is not None
    assert (pushed.kind, pushed.head) == ("review_1", OTHER)


def test_a_closing_job_no_session_got_comes_again_after_a_state_nobody_can_read() -> None:
    """`machine.rebuilt` drops the job, so the head must not count as closed: red before, it became `done` and nobody
    was told to close it. A job a session got closes the head, and an undelivered job of another kind changes nothing
    of it."""
    reviewed = facts(review1=clean(1), review2=clean(2), ci="success")
    closing = step(reviewed, State())
    assert closing.order is not None
    assert (closing.order.kind, closing.closed_head) == (machine.CLOSING, True)

    def rebuilt(state: State) -> State:
        value = {key: item for key, item in state.json(NOW).items() if key != "since"}
        return machine.rebuilt(value, reviewed, NOW)

    lost = rebuilt(closing)
    assert (lost.order, lost.closed_head) == (None, False)
    again = step(reviewed, lost)
    assert again.order is not None
    assert (again.order.kind, again.closed_head) == (machine.CLOSING, True)
    assert rebuilt(delivered(closing)).closed_head
    asked = replace(closing, order=replace(closing.order, kind=machine.ASK, reason=machine.NOT_MERGED))
    assert rebuilt(asked).closed_head


def test_a_closing_job_that_comes_again_gives_the_hub_no_second_closing_comment() -> None:
    """The hub's own writes of the head are taken over with the rebuilt state (`machine._REBUILT_OF_HEAD`); where they
    do not read, the closing job of the hub's own comment does not come again."""
    reviewed = facts(review1=clean(1), review2=clean(2), ci="success", hub_writes=True)
    closing = step(reviewed, State())
    [write] = closing.writes
    value = {key: item for key, item in closing.json(NOW).items() if key != "since"}
    again = step(reviewed, machine.rebuilt(value, reviewed, NOW))
    assert again.order is not None
    assert (again.order.kind, again.order.hub, again.writes) == (machine.CLOSING, True, (write,))
    unread = machine.rebuilt({**value, "writes": "no list of writes"}, reviewed, NOW)
    assert (unread.closed_head, unread.writes) == (True, ())
    other = machine.rebuilt(value, facts(head=OTHER), NOW)
    assert (other.closed_head, other.writes) == (False, ())
    # the hub cannot write at the moment: the session does not post what the hub recorded
    paused = replace(reviewed, hub_writes=False)
    for kept in (write, replace(write, claimed_at=NOW, outcome="done")):
        state = machine.rebuilt({**value, "writes": [kept.json()]}, paused, NOW)
        given = step(paused, state)
        assert given.order is not None
        assert (given.order.kind, given.order.hub, given.writes) == (machine.CLOSING, True, (kept,))
    # one the hub ended unwritten, because it no longer applied, is no comment: the session posts it
    stale = replace(write, claimed_at=NOW, outcome="stale")
    given = step(paused, machine.rebuilt({**value, "writes": [stale.json()]}, paused, NOW))
    assert given.order is not None
    assert (given.order.kind, given.order.hub) == (machine.CLOSING, False)


@pytest.mark.parametrize("case", ["empty", "null", "missing", "another kind", "another head"])
def test_a_closing_job_of_the_hub_s_comment_comes_again_only_with_its_write(case: str) -> None:
    """Red before for every case but the missing field: a list that reads was enough, also an empty or null one without
    any write, so the closing job came again and recorded a second closing comment."""
    reviewed = facts(review1=clean(1), review2=clean(2), ci="success", hub_writes=True)
    closing = step(reviewed, State())
    [write] = closing.writes
    writes: dict[str, Any] = {
        "empty": [],
        "null": None,
        "another kind": [replace(write, kind=machine.LABEL_CI).json()],
        "another head": [replace(write, head=OTHER).json()],
    }
    value = {key: item for key, item in closing.json(NOW).items() if key not in ("since", "writes")}
    if case in writes:
        value["writes"] = writes[case]
    found = machine.rebuilt(value, reviewed, NOW)
    assert found.closed_head
    after = step(reviewed, found)
    assert after.order is None
    assert after.writes == found.writes  # nothing recorded for this head


def test_a_state_nobody_can_read_passes_nothing_of_its_head_to_another_pull_request() -> None:
    """Two pull requests with one head. Red before: the head alone was compared, so a state without its number gave the
    other pull request its scope, its carried review and the hub's writes."""
    reviewed = facts(review1=clean(1), review2=clean(2), ci="success", hub_writes=True)
    closing = step(reviewed, State())
    full = replace(
        closing,
        scope=machine.Scope(machine.FULL, OTHER, 301, NOW, reason="wide"),
        carry=(machine.Carry(1, machine.CARRIED, OTHER, 302, NOW, "tree", "c" * 40),),
        own_review1=True,
        conflict_given=True,
    )
    value = {key: item for key, item in full.json(NOW).items() if key != "since"}
    unnumbered = {key: item for key, item in value.items() if key != "number"}

    def of_head(state: State) -> tuple[object, ...]:
        return state.scope, state.carry, state.writes, state.own_review1, state.conflict_given

    mine = machine.rebuilt(value, reviewed, NOW)
    assert of_head(mine) == (full.scope, full.carry, full.writes, True, True)
    other = replace(reviewed, number=8)
    elsewhere = replace(reviewed, repo="invented-org/invented-other")
    nothing = (None, (), (), False, False)
    for broken, found in (
        (value, other),
        (value, elsewhere),
        (unnumbered, other),
        (unnumbered, elsewhere),
        ({**value, "number": None}, other),
        ({**value, "number": "7"}, other),
        ({**value, "repo": None}, elsewhere),
        (unnumbered, reviewed),  # nothing proves that it is the same one
    ):
        state = machine.rebuilt(broken, found, NOW)
        assert (state.repo, state.number) == (found.repo, found.number)
        assert of_head(state) == nothing
    # a closed head is passed to no pull request the state does not name either
    assert not machine.rebuilt(value, other, NOW).closed_head
    assert not machine.rebuilt(unnumbered, elsewhere, NOW).closed_head


def test_a_closed_head_without_its_number_gets_no_second_closing_comment() -> None:
    """The state may be of this pull request, whose closing comment the hub or the session may have posted, so the head
    stays closed; while the hub's closing record alone counts there is no comment to repeat, and it is closed anew."""
    for hub_writes in (True, False):
        reviewed = facts(review1=clean(1), review2=clean(2), ci="success", hub_writes=hub_writes)
        closing = delivered(step(reviewed, State()))
        value = {key: item for key, item in closing.json(NOW).items() if key != "number"}
        found = machine.rebuilt(value, reviewed, NOW)
        assert (found.closed_head, found.writes) == (True, ())
        after = step(reviewed, found)
        assert (after.order, after.writes) == (None, ())
        recorded = replace(reviewed, records_decide=True)
        assert not machine.rebuilt(value, recorded, NOW).closed_head


def test_a_write_given_back_to_no_session_is_given_back_again_after_a_state_nobody_can_read() -> None:
    """Hint of Review 1 of #4856: red before, `machine.rebuilt` dropped the job `write_back` while its write still
    counted as given back, so nobody was asked for it again. A job a session got stays given."""
    found = facts(review1=clean(1), hub_writes=True)
    labelled = delivered(step(found, State()))
    [label] = labelled.writes
    failed = replace(labelled, writes=(replace(label, claimed_at=NOW, outcome="refused:http_404"),))
    given = step(found, failed)
    assert given.order is not None
    assert (given.order.kind, given.writes[0].back) == (machine.WRITE_BACK, True)

    def rebuilt(state: State) -> State:
        value = {key: item for key, item in state.json(NOW).items() if key != "since"}
        return machine.rebuilt(value, found, NOW)

    again = step(found, rebuilt(given))
    assert again.order is not None
    assert (again.order.kind, again.order.reason) == (machine.WRITE_BACK, machine.LABEL_CI)
    assert rebuilt(delivered(given)).writes == given.writes


def test_light_checks_nobody_could_read_hold_review_2_and_are_no_held_checks() -> None:
    """ADR-1468, amendment of 2026-12-31: red before, Review 2 was ordered. The checks look held, but the next build
    may read them, so the question of `LIGHT_WAIT` for held checks does not come; `CHECKS_WAIT` still ends the wait."""
    held = facts(leads=True, records=True, helpers_read=True, review1=clean(1), ci="pending", light_ran=True)
    held = replace(held, wait=(machine.CHECKS_HELD, None, ()))
    unread = replace(held, light_unread=True)
    waiting = step(unread, State())
    assert (waiting.step, waiting.order) == (machine.CHECKS, None)
    later = step(unread, waiting, machine.LIGHT_WAIT * 2)
    assert (later.step, later.order) == (machine.CHECKS, None)
    asked = step(unread, later, machine.CHECKS_WAIT + timedelta(minutes=1))
    assert asked.order is not None
    assert (asked.order.kind, asked.order.reason) == (machine.ASK, machine.CHECKS_REASON)
    read = step(held, State())  # checks that are held do not hold Review 2 (module docstring)
    assert read.order is not None
    assert read.order.kind == "review_2"


def test_an_unconfirmed_job_counts_its_result_or_becomes_overdue_once() -> None:
    """The second live test of the mode (2026-12-21): a job the device never confirmed holds the machine only for
    `DELIVERY_BOUND`; then a review comment of its run posted after the job counts as its delivery, else it is
    overdue."""
    ordered = step(facts(), State())
    order = ordered.order
    assert order is not None
    assert (order.overdue, order.woken) == (False, None)
    answered = facts(review1=clean(1, NOW + timedelta(minutes=5)))
    assert step(answered, ordered, DELIVERY_BOUND) == ordered  # within the wait: nothing
    moved = step(answered, ordered, DELIVERY_BOUND + timedelta(seconds=1))
    assert moved.order is not None
    assert (moved.step, moved.order.kind, moved.order.run) == ("review_2", "review_2", 2)  # decided on
    older = facts(review1=Review(machine.INVALID, 5, NOW - timedelta(minutes=1)))  # from before the job: no result
    overdue = step(older, ordered, DELIVERY_BOUND + timedelta(seconds=1))
    assert overdue.order is not None
    assert (overdue.step, overdue.order.id, overdue.order.overdue, overdue.waiting) == (
        "review_1",
        order.id,
        True,
        True,
    )
    assert step(older, overdue, timedelta(minutes=45)) == overdue  # nothing new until the next telling (ADR-3370)
    later = step(older, overdue, timedelta(hours=3)).order
    assert later == replace(overdue.order, told=2)  # told again after 45 and 105 minutes; the job stays the same
    assert State.of(overdue.json(NOW)) == overdue
    woken = replace(overdue, order=replace(overdue.order, woken=UUID(int=9)))
    assert State.of(woken.json(NOW)) == woken
    old = {key: value for key, value in order.json().items() if key not in ("overdue", "woken")}
    assert Order.of(old) == order  # a job stored before the delivery wait reads as before
    fix = step(facts(review1=clean(1), review2=Review(machine.DEFECTS, 41, NOW + timedelta(minutes=1))), State())
    fixed = step(facts(), fix, DELIVERY_BOUND * 2)  # a fix job's result is a new head: no answer read here
    assert fixed.order is not None
    assert (fixed.order.kind, fixed.order.overdue, fixed.waiting) == (
        "fix_review",
        True,
        True,
    )


def test_an_invalid_record_after_the_job_starts_the_run_again_at_once() -> None:
    ordered = delivered(step(facts(), State()))
    older = facts(review1=Review(machine.INVALID, 5, NOW - timedelta(minutes=1)))
    assert step(older, ordered, timedelta(minutes=5)) == ordered  # a record from before the job is no result
    fresh = facts(review1=Review(machine.INVALID, 6, NOW + timedelta(minutes=1)))
    again = step(fresh, ordered, timedelta(minutes=5))
    assert (again.step, again.tries) == ("review_1", 2)


def test_a_late_delivery_starts_the_wait() -> None:
    """A job waits for a session whose turn has ended; its wait counts from its delivery, not from its order."""
    ordered = step(facts(), State())
    assert ordered.order is not None
    handed = replace(ordered.order, delivered_at=NOW + timedelta(hours=5), session_id=UUID(int=7))
    late = replace(ordered, order=handed)
    assert step(facts(), late, timedelta(hours=8)) == late  # 3 hours after the delivery: within REVIEW_WAIT
    assert step(facts(), late, timedelta(hours=9, seconds=1)).tries == 2


def test_review_2_findings_in_its_comment_are_fixed_and_a_missing_push_is_asked() -> None:
    """Review 1 posts only a clean record (its findings go to the session in the review job's loop); a Review 2 record
    may carry defects, and so may any record a person posts."""
    found = facts(review1=clean(1), review2=Review(machine.DEFECTS, 41, NOW))
    fixing = step(found, State())
    assert fixing.order is not None
    assert (fixing.step, fixing.rounds, fixing.order.kind, fixing.order.comment_id) == ("fixing", 1, "fix_review", 41)
    fixing = delivered(fixing)
    assert step(found, fixing, timedelta(hours=1)) == fixing
    asked = step(found, fixing, machine.FIX_WAIT + timedelta(seconds=1))
    assert asked.order is not None
    assert (asked.order.kind, asked.order.reason) == ("ask", "no_push")
    pushed = step(replace(found, head=OTHER, review1=None, turn_ended=False), delivered(asked))
    assert (pushed.step, pushed.rounds, pushed.head) == ("observe", 0, OTHER)  # a new head after asked: rounds from 0


@pytest.mark.parametrize("leads", [False, True])
@pytest.mark.parametrize(
    ("work", "ended", "reason"),
    [
        ({"checking": True}, "checked_at", "checks_pending"),
        ({"operating": True}, "operated_at", "work_running"),
        ({"helpers_read": True, "helper_busy_since": NOW}, None, "work_running"),
        ({"helpers_read": True, "helping": True}, None, "work_running"),
    ],
    ids=["check run", "operation", "review subagent", "writing subagent"],
)
def test_work_on_the_pull_request_is_no_missing_head(
    work: dict[str, object], ended: str | None, reason: str, leads: bool
) -> None:
    """A run whose result the session pushes worked longer than `FIX_WAIT` after the fix job, and the coordinator
    stopped with "no new head came": the work goes on, `DELIVERY_BOUND` after its end is left for the push (a subagent's
    end wakes the session at once), and an end that never comes is bounded by `CHECKS_WAIT`. Then the session gets the
    job `ask`, or, while the hub leads, the same fix job once more (ADR-3364)."""
    found = facts(review1=clean(1), review2=Review(machine.DEFECTS, 41, NOW), leads=leads, helpers_read=True)
    fixing = delivered(step(found, State()))
    late = machine.FIX_WAIT + timedelta(minutes=1)
    running = step(replace(found, **work), fixing, late)  # type: ignore[arg-type]
    assert (running.order, running.step, running.wait_reason) == (fixing.order, "fixing", reason)
    assert step(replace(found, **work), running, machine.CHECKS_WAIT).order == fixing.order  # type: ignore[arg-type]
    over, pushing = found, running
    if ended is not None:
        over = replace(found, **{ended: NOW + late})  # type: ignore[arg-type]
        pushing = step(over, running, late + DELIVERY_BOUND)
        assert (pushing.order, pushing.wait_reason) == (fixing.order, "work_running")
    endless = replace(found, **work)  # type: ignore[arg-type]
    for facts_then, before, at in (
        (over, pushing, late + DELIVERY_BOUND + timedelta(seconds=1)),
        (endless, running, machine.CHECKS_WAIT + timedelta(seconds=1)),
    ):
        stuck = step(facts_then, before, at)
        assert stuck.order is not None
        assert fixing.order is not None
        text = texts.text(stuck.order, REPO, 7)
        if leads:
            again = (stuck.order.kind, stuck.order.reason, stuck.order.rested, stuck.order.delivered_at)
            assert (*again, stuck.wait_reason) == ("fix_review", None, 1, None, None)
            assert (stuck.order.id != fixing.order.id, stuck.rounds) == (True, fixing.rounds)
            assert texts.AGAIN in text
        else:
            assert (stuck.order.kind, stuck.order.reason, stuck.wait_reason) == ("ask", "no_push", None)
            assert "Ask nothing and decide yourself" in text
        # once: the next pass keeps the job that waits for its delivery
        assert step(facts_then, stuck, at + timedelta(minutes=1)).order == stuck.order


def test_review_2_names_review_1_the_label_and_the_report() -> None:
    draft = step(facts(review1=clean(1), private=True), State())
    assert draft.order is not None
    order = draft.order
    assert (order.kind, order.run, order.comments, order.labels, order.report) == (
        "review_2",
        2,
        (101,),
        ("platform", "ci"),
        True,
    )
    labelled = step(facts(review1=clean(1), labels=(" CI ",)), State())
    assert labelled.order is not None
    assert (labelled.order.labels, labelled.order.report) == (None, False)
    ready = step(facts(review1=clean(1), draft=False), State())
    assert ready.order is not None
    assert ready.order.labels is None
    found = facts(review1=clean(1), review2=Review(machine.DEFECTS, 52, NOW))
    fixing = step(found, State())
    assert fixing.order is not None
    assert (fixing.order.kind, fixing.order.run, fixing.order.comment_id) == ("fix_review", 2, 52)


def test_the_review_2_job_names_the_base_and_so_the_model() -> None:
    """Second live test of the mode (2026-12-21): the job `review_2` named no model, because its order lacked the base
    by which the text finds the policy's model (`texts.review2_model`); every Review 2 job of a head now names it."""
    ordered = step(facts(review1=clean(1), base="develop"), State())
    assert ordered.order is not None
    assert (ordered.order.kind, ordered.order.base) == ("review_2", "develop")
    assert Order.of(ordered.order.json()).base == "develop"
    again = step(facts(review1=clean(1), base="develop"), delivered(ordered), machine.REVIEW_WAIT * 2)
    assert again.order is not None
    assert (again.order.kind, again.order.base, again.tries) == ("review_2", "develop", 2)  # the second start too
    unknown = step(facts(review1=clean(1)), State()).order
    assert unknown is not None
    assert unknown.base is None  # no base known: the job asks for an explicit model as before
    model = texts.review2_model("DFXswiss/agent", "develop")
    assert model is not None  # the shipped policy names the model of Review 2 for develop
    text = texts.text(ordered.order, "DFXswiss/agent", 7)
    assert f'Request subagent.request with the model_id "{model}"' in text
    assert "an explicit model_id" not in text


def test_the_review_2_job_names_the_model_of_a_task_that_cannot_start_the_preferred_one() -> None:
    """ADR-1882 second amendment of 2026-12-23: the facts' `review2_model` (`store.unstartable_model`) is the model the
    `review_2` job names (`_review_facts`), for the first start and the repeated one; without it the job names none
    apart and the text names the base's decision."""
    base_model = "claude-other-1"
    ordered = step(facts(review1=clean(1), base="develop", review2_model=base_model), State())
    assert ordered.order is not None
    assert (ordered.order.kind, ordered.order.review2) == ("review_2", base_model)
    assert Order.of(ordered.order.json()).review2 == base_model
    assert f'model_id "{base_model}"' in texts.text(ordered.order, "DFXswiss/agent", 7)
    again = step(
        facts(review1=clean(1), base="develop", review2_model=base_model), delivered(ordered), machine.REVIEW_WAIT * 2
    )
    assert again.order is not None
    assert (again.order.kind, again.order.review2, again.tries) == ("review_2", base_model, 2)
    plain = step(facts(review1=clean(1), base="develop"), State()).order
    assert plain is not None
    assert plain.review2 is None


def test_only_a_review_2_of_the_policy_s_model_counts() -> None:
    """Second live test of the mode (2026-12-21): a Review 2 of another model than the base's moved the machine on.
    Of the head's comments (`store._REVIEWS`, the newest of each run first) the newest Review 2 counts only with the
    model the policy requires, and no older one stands in for it, as the guard and auto-merge choose it (ADR-1153
    decision 3; Review 1 of #1947 on c8a6164); an invalid record still counts as the run's result (it starts the run
    again), Review 1 names no model, and without a model of the policy every Review 2 counts as before."""
    rows = [
        (1, machine.NO_DEFECT, 11, NOW, None),
        (2, machine.NO_DEFECT, 23, NOW, "claude-opus-5-5"),
        (2, machine.DEFECTS, 22, NOW - timedelta(minutes=1), "claude-fable-5-2"),
        (2, machine.NO_DEFECT, 21, NOW - timedelta(minutes=2), None),
    ]
    found = store.reviews_of(rows, "claude-fable-5-2")
    assert found[1].comment_id == 11
    assert 2 not in found  # the newest names another model: the older one of the model does not stand in
    newest = store.reviews_of(rows[2:], "claude-fable-5-2")[2]  # the newest Review 2 is of the model: it counts
    assert (newest.comment_id, newest.result) == (22, machine.DEFECTS)
    assert store.reviews_of(rows, None)[2].comment_id == 23  # no model of the policy: the newest counts
    invalid = [(2, machine.INVALID, 31, NOW, None), *rows[1:]]
    assert store.reviews_of(invalid, "claude-fable-5-2")[2].result == machine.INVALID
    # a valid Review 2 row stored before the column names no model: no Review 2 of the head (fail closed), while
    # without a model of the policy it still counts
    before = [(1, machine.NO_DEFECT, 11, NOW, None), (2, machine.NO_DEFECT, 21, NOW, None)]
    assert 2 not in store.reviews_of(before, "claude-fable-5-2")
    assert store.reviews_of(before, None)[2].comment_id == 21


def test_a_review_2_whose_model_was_not_read_holds_the_machine() -> None:
    """Review 1 of #1947 on e087fb9: a valid Review 2 row written before its model was read (`model_read` false) counts
    as no Review 2 of the policy's model, but its model is unknown, not another one: the machine orders no Review 2 on
    it and waits until the reader read the pull request once more (`store.review2_unread`)."""
    model = "claude-fable-5-2"
    unread = [(1, machine.NO_DEFECT, 11, NOW, None, True), (2, machine.NO_DEFECT, 21, NOW, None, False)]
    assert store.review2_unread(unread, model)
    assert not store.review2_unread(unread, None)  # no model of the policy: the row counts as before
    read = [unread[0], (2, machine.NO_DEFECT, 21, NOW, None, True)]
    assert not store.review2_unread(read, model)  # read, and the lanes name no model alike: no Review 2, ordered
    older = [*unread, (2, machine.NO_DEFECT, 22, NOW - timedelta(minutes=1), model, True)]
    assert store.review2_unread(older, model)  # the newest decides: an older one of the model does not stand in
    newer = [unread[0], (2, machine.NO_DEFECT, 22, NOW, model, True), (2, machine.NO_DEFECT, 21, NOW, None, False)]
    assert not store.review2_unread(newer, model)  # the newest is read and of the model
    invalid = [unread[0], (2, machine.INVALID, 23, NOW, None, False)]
    assert not store.review2_unread(invalid, model)
    held = step(facts(review1=clean(1), base="develop", review2_unread=True), State())
    assert (held.step, held.order) == (machine.OBSERVE, None)  # no job on unread data
    ordered = step(facts(review1=clean(1), base="develop"), held)
    assert ordered.order is not None
    assert ordered.order.kind == "review_2"  # read: the model is another one, Review 2 is ordered


def test_clean_reviews_wait_for_the_checks_and_close_once() -> None:
    reviewed = {"review1": clean(1), "review2": clean(2)}
    waiting = step(facts(**reviewed, ci="pending"), State())
    assert (waiting.step, waiting.order) == ("checks", None)
    assert step(facts(**reviewed, ci="pending"), waiting, timedelta(hours=1)) == waiting
    asked = step(facts(**reviewed, ci="none"), waiting, machine.CHECKS_WAIT + timedelta(seconds=1))
    assert asked.order is not None
    assert (asked.order.kind, asked.order.reason) == ("ask", "checks")
    # a fork's head, whose light checks the hub never starts: the reason stands, without a limit and without a job
    fork = facts(**reviewed, ci="none", wait=(machine.FORK_HEAD, None, ()))
    named = step(fork, waiting, machine.CHECKS_WAIT * 2)
    assert (named.step, named.wait_reason, named.order) == ("checks", "fork_head", None)
    assert step(fork, named, machine.CHECKS_WAIT * 9) == named
    closing = step(facts(**reviewed, ci="success"), waiting)
    assert closing.order is not None
    assert (closing.step, closing.closed_head, closing.order.kind, closing.order.comments) == (
        "closing",
        True,
        "closing",
        (101, 102),
    )
    done = step(facts(**reviewed, ci="success"), delivered(closing))
    assert (done.step, done.order) == ("done", delivered(closing).order)
    assert step(facts(**reviewed, ci="success"), done) == done  # one closing comment per head


def _on_a_fork(**changes: object) -> Facts:
    """A fork's head with both reviews clean, whose light workflows have no run unless `changes` say otherwise."""
    waits: dict[str, object] = {"ci": "pending", "wait": (machine.FORK_HEAD, None, ())}
    return facts(review1=clean(1), review2=clean(2), **{**waits, **changes})


def test_the_wait_for_the_checks_of_a_fork_s_head_starts_with_their_run() -> None:
    late = machine.CHECKS_WAIT * 3
    named = step(_on_a_fork(), step(_on_a_fork(), State()), late)
    assert (named.wait_reason, named.fork_wait, named.order) == ("fork_head", True, None)
    assert State.of(named.json(NOW)) == named  # the wait outlives the pass
    running = _on_a_fork(wait=(machine.CHECKS_PENDING, None, ()))
    began = step(running, named, late)
    assert (began.wait_reason, began.fork_wait, began.since, began.order) == ("checks_pending", False, NOW + late, None)
    assert step(running, began, late + machine.CHECKS_WAIT) == began
    asked = step(running, began, late + machine.CHECKS_WAIT + timedelta(seconds=1)).order
    assert asked is not None
    assert (asked.kind, asked.reason) == ("ask", "checks")


def test_a_pass_without_facts_never_ends_the_wait_of_a_fork_s_head() -> None:
    late = machine.CHECKS_WAIT * 3
    named = step(_on_a_fork(), State())
    unread = step(_on_a_fork(wait=("read_throttled", None, ())), named, late)
    assert (unread.step, unread.wait_reason, unread.fork_wait, unread.order) == ("checks", "read_throttled", True, None)
    # a turn of the session names its own reason meanwhile
    turned = step(_on_a_fork(turn_ended=False), unread, late)
    assert (turned.wait_reason, turned.fork_wait, turned.order) == ("turn_open", True, None)
    again = step(_on_a_fork(), turned, late)
    assert (again.wait_reason, again.order) == ("fork_head", None)
    moved = step(facts(head="9" * 40), again, late)
    assert (moved.step, moved.head, moved.fork_wait) == ("review_1", "9" * 40, False)  # a new head starts over


def test_a_hub_that_leads_names_the_person_once_nobody_started_the_checks_of_a_fork_s_head() -> None:
    """Gap 25 of docs/platform/coordinator-investigation.md: the wait had no end and named nobody. Only a person may
    start these checks, so no job comes, however long it lasts, and the head is never closed as if they were green."""
    fork, second = _on_a_fork(records=True, leads=True), timedelta(seconds=1)
    named = step(fork, State())
    assert (named.step, named.wait_reason, named.wait_until) == ("checks", "fork_head", NOW + machine.LIGHT_WAIT)
    assert step(fork, named, machine.LIGHT_WAIT) == named
    over = step(fork, named, machine.LIGHT_WAIT + second)
    assert (over.step, over.wait_reason, over.wait_until) == ("checks", "person_merge", None)
    assert (over.order, over.fork_wait, over.closed_head, over.since) == (None, True, False, NOW)
    assert State.of(over.json(NOW)) == over
    assert step(fork, over, machine.CHECKS_WAIT * 9) == over  # said once, and never asked of a session
    # without a hub that leads nothing changed
    alone = step(replace(fork, leads=False), named, machine.LIGHT_WAIT + second)
    assert (alone.wait_reason, alone.wait_until, alone.order) == ("fork_head", None, None)


def test_the_end_of_a_fork_s_wait_does_not_move_while_its_facts_are_unread() -> None:
    """The 15 minutes run on over a pass that reads no facts, so the first that reads them again names the person."""
    fork = _on_a_fork(records=True, leads=True)
    named = step(fork, State())
    assert (named.wait_reason, named.wait_until) == ("fork_head", NOW + timedelta(minutes=15))
    unread = step(replace(fork, wait=("read_throttled", None, ())), named, timedelta(minutes=14))
    assert (unread.wait_reason, unread.wait_until, unread.fork_wait) == ("read_throttled", None, True)
    over = step(fork, unread, timedelta(minutes=16))
    assert (over.step, over.wait_reason, over.wait_until) == ("checks", "person_merge", None)  # no new deadline
    assert (over.since, over.fork_wait, over.order) == (NOW, True, None)


def test_the_person_named_for_a_fork_s_head_goes_with_the_first_run_of_its_checks() -> None:
    fork, late = _on_a_fork(records=True, leads=True), machine.LIGHT_WAIT * 2
    over = step(fork, step(fork, State()), late)
    assert over.wait_reason == "person_merge"
    # facts nobody can read name their own reason and prove no run; the time goes on
    unread = step(replace(fork, wait=("read_throttled", None, ())), over, late)
    assert (unread.wait_reason, unread.wait_until, unread.fork_wait) == ("read_throttled", None, True)
    assert step(fork, unread, late).wait_reason == "person_merge"
    # a run: the wait for its result starts with it, for as long as at every other head
    running = replace(fork, wait=(machine.CHECKS_PENDING, None, ()))
    began = step(running, over, late)
    assert (began.wait_reason, began.since, began.fork_wait) == ("checks_pending", NOW + late, False)
    assert cast(machine.Order, step(replace(fork, ci="failure"), over, late).order).kind == "fix_checks"
    assert cast(machine.Order, step(replace(fork, ci="success"), over, late).order).kind == "closing"
    moved = step(replace(fork, head="9" * 40, review1=None, review2=None), over, late)
    assert cast(machine.Order, moved.order).kind == "review_1"  # a new head starts over


@pytest.mark.parametrize("reason", ["read_throttled", machine.CHECKS_PENDING])
def test_a_fork_s_wait_stored_before_its_field_is_kept(reason: str) -> None:
    """The first pass after the deployment asks nobody, whether it reads no facts or the first run."""
    late = machine.CHECKS_WAIT * 3
    stored = {key: value for key, value in step(_on_a_fork(), State()).json(NOW).items() if key != "fork_wait"}
    first = step(_on_a_fork(wait=(reason, None, ())), State.of(stored), late)
    assert (first.step, first.wait_reason, first.order) == ("checks", reason, None)
    assert first.fork_wait == (reason == "read_throttled")
    # any other wait of that time keeps its limit
    other = State.of({**stored, "wait_reason": machine.LIGHT_MISSING})
    asked = step(_on_a_fork(wait=("read_throttled", None, ())), other, late).order
    assert asked is not None
    assert (asked.kind, asked.reason) == ("ask", "checks")


def test_red_checks_are_fixed_once_per_head() -> None:
    reviewed = {"review1": clean(1), "review2": clean(2), "ci": "failure"}
    fixing = step(facts(**reviewed), State())
    assert fixing.order is not None
    assert (fixing.step, fixing.order.kind, fixing.rounds) == ("fixing", "fix_checks", 1)
    assert step(facts(**reviewed), delivered(fixing), timedelta(minutes=30)) == delivered(fixing)


def test_agent_checks_use_the_budget_once_even_with_a_retry_candidate() -> None:
    repo = "DfXswiss/AGENT"
    red = facts(repo=repo, ci="failure", rerun=((5, 1),), review1=clean(1), review2=clean(2))
    fix = step(red, State())
    assert fix.order is not None
    assert (fix.order.kind, fix.reran) == ("fix_checks", ())
    prompt = texts.text(fix.order, repo, 7)
    assert "github.get_job_logs" in prompt
    assert "person.request" not in prompt
    assert "github.rerun" not in prompt
    queued = texts.text(_order("rerun", runs=red.rerun), repo, 7)
    assert "Do not re-run this check" in queued
    assert "Name the failed run and its cause in your answer." in queued
    assert "person.request" not in queued
    assert "github.rerun" not in queued
    # Other repositories still use the standard one-retry rule.
    other = step(replace(red, repo="DFXswiss/app"), State())
    assert other.order is not None
    assert other.order.kind == "rerun"


def test_where_the_platform_runs_the_light_checks_no_github_run_is_re_run() -> None:
    """DFXswiss/backend (`light.PLATFORM`): its light checks are the platform's own and no runner takes its GitHub jobs,
    so a red check gives the fix job at once, never the job `rerun`, and neither job tells the session to re-run a
    GitHub run - also a `rerun` job ordered before the hub knew the repository."""
    repo = "DFXswiss/Backend"
    red = facts(repo=repo, ci="failure", rerun=((5, 1),), review1=clean(1), review2=clean(2))
    fix = step(red, State())
    assert fix.order is not None
    assert (fix.order.kind, fix.reran) == ("fix_checks", ())
    prompt = texts.text(fix.order, repo, 7)
    assert "github.get_job_logs" in prompt
    assert texts.PLATFORM_FIX_STEP in prompt
    assert "github.rerun" not in prompt
    queued = texts.text(_order("rerun", runs=red.rerun), repo, 7)
    assert texts.PLATFORM_RERUN_STEP in queued
    assert "github.rerun" not in queued


def test_a_red_run_is_re_run_once_before_the_fix_job() -> None:
    """ADR-1467 section 2: the job `rerun` once per head and without a round; the same attempts still red wait up to
    `RERUN_WAIT` after its delivery, then `fix_checks`; a re-run that failed again (a higher attempt) gives
    `fix_checks` at once; checks pending in between keep the head's re-run."""
    reviewed = {"review1": clean(1), "review2": clean(2), "ci": "failure"}
    rerun = step(facts(**reviewed, rerun=((5, 1),)), State())
    assert rerun.order is not None
    assert (rerun.step, rerun.order.kind, rerun.order.runs, rerun.reran, rerun.rounds) == (
        "rerun",
        "rerun",
        ((5, 1),),
        ((5, 1),),
        0,
    )
    handed = delivered(rerun)
    waiting = step(facts(**reviewed, rerun=((5, 1),)), handed, timedelta(minutes=10))
    assert waiting == replace(handed, wait_reason=machine.RERUN_PENDING)  # the re-run has not shown: named, no job
    late = step(facts(**reviewed, rerun=((5, 1),)), handed, machine.RERUN_WAIT + timedelta(seconds=1))
    assert late.order is not None
    assert (late.step, late.order.kind, late.rounds, late.reran) == ("fixing", "fix_checks", 1, ((5, 1),))
    again = step(facts(**reviewed, rerun=((5, 2),)), handed, timedelta(minutes=1))
    assert again.order is not None
    assert (again.order.kind, again.rounds) == ("fix_checks", 1)
    unread = step(facts(**reviewed), handed, timedelta(minutes=1))  # nothing to re-run any more: the model looks
    assert unread.order is not None
    assert unread.order.kind == "fix_checks"
    pending = step(facts(**{**reviewed, "ci": "pending"}), handed, timedelta(minutes=2))
    assert (pending.step, pending.reran) == ("checks", ((5, 1),))
    within = step(facts(**reviewed, rerun=((5, 1),)), pending, timedelta(minutes=3))
    assert within == replace(pending, wait_reason=machine.RERUN_PENDING)  # within the wait, named
    green = step(facts(**{**reviewed, "ci": "success"}), pending, timedelta(minutes=4))
    assert green.order is not None
    assert green.order.kind == "closing"
    fresh = step(facts(**reviewed, rerun=((5, 1),), head=OTHER), handed)  # a new head gets its own re-run
    assert fresh.order is not None
    assert (fresh.head, fresh.order.kind, fresh.order.head, fresh.reran) == (OTHER, "rerun", OTHER, ((5, 1),))


RED = {"review1": clean(1), "review2": clean(2), "ci": "failure", "rerun": ((5, 1),)}
"""A red head after both reviews with one red run at its first attempt."""


def test_the_hub_s_own_re_run_takes_the_place_of_the_job_and_the_fix_follows() -> None:
    """While the hub's writer re-runs red checks itself (ADR-1661 step 5) no session gets the job `rerun`: the machine
    waits as long as after that job and then orders the fix, so a re-run that never came loses nothing."""
    owned = facts(**RED, hub_reruns=True)
    waiting = step(owned, State())
    assert (waiting.order, waiting.reran, waiting.rerun_since, waiting.wait_reason, waiting.rounds) == (
        None,
        ((5, 1),),
        NOW,
        machine.RERUN_PENDING,
        0,
    )
    assert State.of(waiting.json(NOW)) == waiting
    assert step(owned, waiting, machine.RERUN_WAIT) == waiting
    late = step(owned, waiting, machine.RERUN_WAIT + timedelta(seconds=1))
    assert late.order is not None
    assert (late.order.kind, late.rounds) == ("fix_checks", 1)
    # the wait counts from the hub's claim when that came later
    claimed = replace(owned, hub_reran=NOW + timedelta(minutes=10))
    assert step(claimed, waiting, machine.RERUN_WAIT + timedelta(minutes=10)).order is None
    after = step(claimed, waiting, machine.RERUN_WAIT + timedelta(minutes=10, seconds=1))
    assert after.order is not None
    assert after.order.kind == "fix_checks"
    again = step(replace(claimed, rerun=((5, 2),)), waiting, timedelta(minutes=1))  # the re-run failed as well
    assert again.order is not None
    assert again.order.kind == "fix_checks"
    first = step(replace(owned, rerun=((5, 2),)), State())  # a second attempt at first sight: the hub re-runs none
    assert first.order is not None
    assert first.order.kind == "fix_checks"


def test_a_head_the_hub_re_ran_gets_no_job_once_its_writer_is_off() -> None:
    """The kept claim counts, whatever the switches say now: the head is never re-run twice."""
    reran = facts(**{**RED, "rerun": ((5, 2),)}, hub_reran=NOW)
    fixing = step(reran, State())
    assert fixing.order is not None
    assert fixing.order.kind == "fix_checks"
    waiting = step(replace(reran, rerun=((5, 1),)), State())  # its result has not shown yet
    assert (waiting.order, waiting.wait_reason) == (None, machine.RERUN_PENDING)


def test_the_job_comes_back_when_the_hub_stops_before_it_re_ran_the_head() -> None:
    """The switch went off, or the writer is gone, before the hub claimed the re-run: the session gets the job."""
    waiting = step(facts(**RED, hub_reruns=True), State())
    ordered = step(facts(**RED), waiting, timedelta(minutes=1))
    assert ordered.order is not None
    assert (ordered.order.kind, ordered.order.runs, ordered.reran, ordered.rerun_since) == (
        "rerun",
        ((5, 1),),
        ((5, 1),),
        None,
    )


def test_a_job_ordered_before_the_hub_re_runs_itself_stays_the_head_s_one_re_run() -> None:
    handed = delivered(step(facts(**RED), State()))
    owned = facts(**RED, hub_reruns=True)
    waiting = step(owned, handed, timedelta(minutes=1))
    assert waiting == replace(handed, wait_reason=machine.RERUN_PENDING)
    assert machine.ordered_rerun(waiting.json(NOW), HEAD)  # so the hub leaves it alone (`prflow.live`)
    fixing = step(replace(owned, rerun=((5, 2),)), waiting, timedelta(minutes=2))
    assert fixing.order is not None
    assert fixing.order.kind == "fix_checks"


@pytest.mark.parametrize("review", [None, Review(machine.DEFECTS, 101, NOW)])
def test_without_a_clean_review_1_the_hub_re_runs_nothing_and_the_machine_decides_as_before(
    review: Review | None,
) -> None:
    red = {**RED, "review1": review, "review2": None}
    before, owned = (step(facts(**red, hub_reruns=on), State()) for on in (False, True))
    kinds = [None if found.order is None else found.order.kind for found in (before, owned)]
    assert kinds[0] == kinds[1]
    assert (before.reran, before.rerun_since) == (owned.reran, owned.rerun_since)


@pytest.mark.parametrize("repo", ["DFXswiss/agent", "DFXswiss/backend"])
def test_a_repository_whose_runs_nobody_re_runs_gets_the_fix_at_once_with_the_hub_s_writer_too(repo: str) -> None:
    fixing = step(facts(**RED, repo=repo, hub_reruns=True), State())
    assert fixing.order is not None
    assert (fixing.order.kind, fixing.reran, fixing.rerun_since) == ("fix_checks", (), None)


def test_a_new_head_starts_its_own_re_run_of_the_hub() -> None:
    waiting = step(facts(**RED, hub_reruns=True), State())
    moved = step(facts(**RED, hub_reruns=True, head=OTHER), waiting, timedelta(minutes=5))
    assert (moved.head, moved.order, moved.rerun_since) == (OTHER, None, NOW + timedelta(minutes=5))


def test_which_kept_state_says_that_a_session_re_runs_the_head() -> None:
    ordered = step(facts(**RED), State()).json(NOW)
    left = step(facts(**RED, hub_reruns=True), State()).json(NOW)
    assert machine.ordered_rerun(ordered, HEAD)
    assert not machine.ordered_rerun(ordered, OTHER)
    assert not machine.ordered_rerun(left, HEAD)
    assert machine.ordered_rerun({**left, store.OTHERS: {f"{REPO}#6": ordered}}, HEAD)
    assert not machine.ordered_rerun(None, HEAD)


def test_the_hub_sets_the_label_ci_itself_while_it_writes_for_the_organization() -> None:
    """The owner's decision of 2026-12-21 (ADR-1417 section 6): with the hub's writer the label `ci` of a draft before
    Review 2 is the hub's own write of the head, recorded once, and the job names no label step for the session."""
    found = facts(review1=clean(1), hub_writes=True)
    ordered = step(found, State())
    assert ordered.order is not None
    assert (ordered.order.kind, ordered.order.labels, ordered.order.hub) == ("review_2", None, True)
    [write] = ordered.writes
    assert (write.kind, write.head, write.open, write.run) == (machine.LABEL_CI, HEAD, True, None)
    prompt = texts.text(ordered.order, REPO, 7)
    assert texts.HUB_LABEL in prompt
    assert "github.update_pull_request" not in prompt
    again = step(found, delivered(ordered), machine.REVIEW_WAIT + timedelta(seconds=1))  # the second try of the run
    assert again.order is not None
    assert (again.tries, again.order.hub, again.writes) == (2, True, (write,))  # recorded once per head
    assert State.of(again.json(NOW)) == again
    # a draft that carries the label, a pull request that is ready, or no writer: no write, the job as before
    assert step(facts(review1=clean(1), hub_writes=True, labels=("ci",)), State()).writes == ()
    assert step(facts(review1=clean(1), hub_writes=True, draft=False), State()).writes == ()
    before = step(facts(review1=clean(1)), State())
    assert before.order is not None
    assert (before.order.labels, before.order.hub, before.writes) == (("platform", "ci"), False, ())
    # a new head drops the write of the old one
    moved = step(replace(found, head=OTHER, turn_ended=False), again)
    assert (moved.head, moved.writes) == (OTHER, ())


def test_while_the_record_decides_the_review_jobs_ask_for_the_record() -> None:
    """The switch `records_decide` (`Facts.records`, docs/platform/pull-request-records.md, "When the comments end"):
    every review job asks for the record of `review.verdict` and for no review comment, and the job keeps it in its
    JSON; off, the job and its stored form are as before."""
    first = step(facts(records=True), State())
    assert first.order is not None
    assert (first.order.kind, first.order.records) == ("review_1", True)
    prompt = texts.text(first.order, REPO, 7)
    assert texts.RECORD_PART.format(run=1) in prompt
    assert texts.RECORD_LOOP[-1] in prompt
    assert "a38_review" not in prompt
    assert "github.comment" not in prompt
    assert Order.of(first.order.json()) == first.order
    off = step(facts(), State())
    assert off.order is not None
    assert off.order.records is False
    assert "records" not in off.order.json()  # off: the stored form as before
    assert texts.RECORD_PART.format(run=1) not in texts.text(off.order, REPO, 7)
    assert '"a38_review": true' in texts.text(off.order, REPO, 7)
    retried = step(facts(records=True), delivered(first), machine.REVIEW_WAIT + timedelta(seconds=1))
    assert retried.order is not None
    assert (retried.tries, retried.order.records) == (2, True)
    # with the finding classes (ADR-2294) the paragraph names the record, no comment and no machine block of one
    both = texts.run_prompt(1, REPO, 7, HEAD, "develop", classes=True, records=True)
    assert both.endswith(texts.CLASSES_RECORD)
    assert "comment" not in texts.CLASSES_RECORD
    assert "machine block" not in texts.CLASSES_RECORD
    assert texts.CLASSES_RECORD in texts.CLASSES_PROMPT.replace("never hold the comment", "never hold the review")
    # a review with only a to-do or a hint passes and keeps them in its record: only a merge blocker holds it
    assert "to-dos and hints never hold the review" in both
    assert "names no merge blocker; its to-dos and hints stay in it." in both
    assert "and no finding" not in both
    assert texts.run_prompt(1, REPO, 7, HEAD, "develop", classes=True).endswith(texts.CLASSES_PROMPT)  # off: as before


def test_while_the_record_decides_review_2_names_no_label_and_the_hub_writes_none() -> None:
    """With `records_decide` the label `ci` starts nothing (the light checks start on the Review 1 record): Review 2
    names no label, the hub records no label write even while it writes for the organization, and the job names
    Review 1 by its record."""
    for hub_writes in (False, True):
        second = step(facts(review1=clean(1), records=True, hub_writes=hub_writes), State())
        assert second.order is not None
        order = second.order
        found = (order.kind, order.labels, order.hub, order.records, second.writes)
        assert found == ("review_2", None, False, True, ())
        text = texts.text(order, REPO, 7)
        assert texts.HUB_LABEL not in text
        assert "github.update_pull_request" not in text
        assert texts.RECORD_PART.format(run=2) in text
        assert "reports no defect (its review record)" in text
        assert "github.comment" not in text
    before = step(facts(review1=clean(1)), State())
    assert before.order is not None
    assert (before.order.labels, before.order.records) == (("platform", "ci"), False)
    assert "reports no defect (comment 101)" in texts.text(before.order, REPO, 7)


def test_while_the_record_decides_a_label_the_hub_could_not_set_goes_back_to_no_one() -> None:
    """A label write recorded before the switch that ended without being written is no job once the record decides:
    the label starts nothing; off, it goes back to the session as before."""
    found = facts(review1=clean(1), hub_writes=True)
    labelled = delivered(step(found, State()))
    [label] = labelled.writes
    refused = replace(labelled, writes=(replace(label, claimed_at=NOW, outcome="refused:http_404"),))
    kept = step(replace(found, records=True), refused)
    assert kept.order == refused.order
    assert kept.writes[0].back is False
    given = step(found, refused)
    assert given.order is not None
    assert given.order.kind == machine.WRITE_BACK


def test_while_the_record_decides_the_fix_jobs_name_the_record_s_findings() -> None:
    """With `records_decide` a fix job of review findings, a fix job of a red check with Review 1's findings and a
    `rerun` that leaves a review running name the review record and post no comment; off, they name the comment."""
    found = facts(review1=clean(1), review2=Review(machine.DEFECTS, 52, NOW))
    fixing = step(replace(found, records=True), State())
    assert fixing.order is not None
    assert (fixing.order.kind, fixing.order.records) == ("fix_review", True)
    fix = texts.text(fixing.order, REPO, 7)
    assert "its review record and your review subagent's answer list them." in fix
    assert "review comment 52" not in fix
    plain = step(found, State())
    assert plain.order is not None
    assert "its review comment 52 lists them" in texts.text(plain.order, REPO, 7)
    red = facts(review1=clean(1), review2=clean(2), ci="failure", rerun=((5, 1),), records=True)
    rerun = step(red, State())
    assert rerun.order is not None
    assert (rerun.order.kind, rerun.order.records) == ("rerun", True)
    running = Order(id=make_id(), kind=machine.RERUN, head=HEAD, at=NOW, runs=((5, 1),), run=1, records=True)
    assert texts.RECORD_REVIEWING_STEP.format(title="Review 1") in texts.text(running, REPO, 7)
    assert "github.comment" not in texts.text(running, REPO, 7)
    assert texts.REVIEWING_STEP.format(title="Review 1") in texts.text(replace(running, records=False), REPO, 7)
    checks = Order(id=make_id(), kind=machine.FIX_CHECKS, head=HEAD, at=NOW, run=1, comment_id=9, records=True)
    assert texts.RECORD_FINDINGS_STEP in texts.text(checks, REPO, 7)
    assert texts.FINDINGS_STEP.format(comment=9) in texts.text(replace(checks, records=False), REPO, 7)


def test_while_the_record_decides_a_red_light_check_names_the_findings_of_the_review_1_record() -> None:
    """ADR-1478 with `records_decide`: the review row of a Review 1 record names no comment
    (`hub.core_review.comment_id` null), so the fix job of a red light check names the record's findings by
    `Order.findings`, once per head, and a fix job given before those findings arrived is replaced by one that names
    them; off, nothing of this applies."""
    record = Review(machine.DEFECTS, None, NOW)  # the row of a record: no comment ID
    plain = facts(light=LIGHT, branch="feature", ci="failure", records=True)
    red = replace(plain, review1=record)
    fixing = step(red, State())
    assert fixing.order is not None
    assert (fixing.order.kind, fixing.order.comment_id, fixing.order.findings) == ("fix_checks", None, True)
    assert texts.RECORD_FINDINGS_STEP in texts.text(fixing.order, REPO, 7)
    assert step(red, delivered(fixing), timedelta(minutes=5)) == delivered(fixing)  # the same job is not given twice
    assert Order.of(fixing.order.json()) == fixing.order
    reviewing = delivered(step(facts(light=LIGHT, branch="feature", records=True), State()))
    first = step(plain, reviewing, timedelta(minutes=5))
    assert first.order is not None
    assert (first.order.kind, first.order.findings) == ("fix_checks", False)
    assert texts.RECORD_FINDINGS_STEP not in texts.text(first.order, REPO, 7)
    both = step(red, delivered(first), timedelta(minutes=5))
    assert both.order is not None
    assert (both.order.kind, both.order.findings) == ("fix_checks", True)
    off = step(replace(red, records=False, review1=Review(machine.DEFECTS, 9, NOW)), State())
    assert off.order is not None
    assert (off.order.comment_id, off.order.findings) == (9, False)
    assert "findings" not in off.order.json()


def test_the_hub_posts_the_closing_comment_itself_while_it_writes_for_the_organization() -> None:
    reviewed = {"review1": clean(1), "review2": clean(2), "ci": "success", "hub_writes": True}
    closing = step(facts(**reviewed), State())
    assert closing.order is not None
    assert (closing.step, closing.order.kind, closing.order.hub, closing.closed_head) == (
        "closing",
        "closing",
        True,
        True,
    )
    [write] = closing.writes
    assert (write.kind, write.comments, write.carried) == (machine.CLOSING_COMMENT, (101, 102), (None, None))
    prompt = texts.text(closing.order, REPO, 7)
    assert texts.HUB_CLOSING in prompt
    assert texts.READY in prompt
    assert "Finished at head" not in prompt  # the session posts no closing comment
    assert texts.hub_closing_comment(write, REPO, 7) == texts.closing_comment(closing.order, REPO, 7)
    done = step(facts(**reviewed), delivered(closing))
    assert (done.step, done.writes) == ("done", (write,))
    assert State.of(done.json(NOW)) == done


@pytest.mark.parametrize("hub_writes", [False, True])
def test_with_records_deciding_nobody_posts_the_closing_comment(hub_writes: bool) -> None:
    """The owner's decision of 2026-12-23 (docs/platform/pull-request-records.md, "Closing and notice records"): with
    `pull_records` and `records_decide` on the hub's `closing` record alone counts - the closing job names no comment
    for the session and the hub records no closing comment of its own, with or without its writer; Ready stays."""
    reviewed = {"review1": clean(1), "review2": clean(2), "ci": "success", "hub_writes": hub_writes}
    closing = step(facts(**reviewed, records_decide=True), State())
    assert closing.order is not None
    assert (closing.step, closing.order.kind, closing.order.recorded, closing.order.hub, closing.closed_head) == (
        "closing",
        "closing",
        True,
        False,
        True,
    )
    assert (closing.order.comments, closing.order.carried, closing.writes) == ((101, 102), (None, None), ())
    prompt = texts.text(closing.order, REPO, 7)
    assert texts.RECORDED_CLOSING in prompt
    assert texts.READY in prompt
    assert texts.HUB_CLOSING not in prompt
    assert "Finished at head" not in prompt
    assert texts.CLOSING_STEPS[0] not in prompt
    assert State.of(closing.json(NOW)) == closing
    done = step(facts(**reviewed, records_decide=True), delivered(closing))
    assert (done.step, done.writes) == ("done", ())
    # without the switches the job is as before
    before = step(facts(**reviewed), State())
    assert before.order is not None
    assert before.order.recorded is False
    assert "recorded" not in before.order.json()


def test_review_rows_of_records_close_without_a_comment_and_name_no_comment() -> None:
    """Review rows of review records name no comment (`comment_id` None, switch `records_decide`). With
    `records_decide` and `pull_records_closing` on (`Facts.records_decide`) the closing job names no closing comment and
    the hub records none; with the kind's switch off the closing comment names the hub's review records, never a
    comment `None`, and restates no review result."""
    record: int | None = None  # the review row of a record: no comment (`Review.comment_id`)
    reviewed = {"review1": Review(machine.NO_DEFECT, record, NOW), "review2": Review(machine.NO_DEFECT, record, NOW)}
    deciding = step(facts(**reviewed, ci="success", records=True, records_decide=True, hub_writes=True), State())
    order = cast(Order, deciding.order)
    assert (order.kind, order.recorded, order.hub, order.comments, deciding.writes) == (
        "closing",
        True,
        False,
        (None, None),
        (),
    )
    prompt = texts.text(order, REPO, 7)
    assert texts.RECORDED_CLOSING in prompt
    assert "Finished at head" not in prompt
    assert "None" not in prompt
    stored = step(facts(**reviewed, ci="success", records=True, hub_writes=True), State())
    [write] = stored.writes
    comment = texts.hub_closing_comment(write, REPO, 7)
    assert comment.splitlines()[0] == (
        f"Finished at head {HEAD[:12]}: both A38 records of this head are kept by the hub and every check of the head"
        " passed."
    )
    assert texts.RECORDS_LINE.format(first="the hub's review record", second="the hub's review record") in comment
    assert "None" not in comment
    assert "Review 1" not in comment
    assert "Review 2" not in comment
    carried = texts.closing_comment(_order("closing", comments=(None, None), carried=(OTHER, None)), REPO, 7)
    assert texts.CARRIED_RECORD_LINE.format(head=OTHER) in carried
    assert "None" not in carried


def test_review_rows_of_comments_keep_today_s_closing_comment() -> None:
    """With the switches off the review rows name their comments and the closing comment is today's text."""
    closing = step(facts(review1=clean(1), review2=clean(2), ci="success", hub_writes=True), State())
    order = cast(Order, closing.order)
    assert (order.kind, order.recorded, order.hub, order.comments) == ("closing", False, True, (101, 102))
    [write] = closing.writes
    comment = texts.hub_closing_comment(write, REPO, 7)
    assert comment.splitlines()[0] == (
        f"Finished at head {HEAD[:12]}: both A38 records of this head are posted above and every check of the head"
        " passed."
    )
    assert "- A38 records: comments 101 and 102" in comment
    assert "the hub's review record" not in comment


def test_a_write_the_hub_could_not_make_goes_back_to_the_session_once() -> None:
    """Review 1 of #1950: a label or closing comment that ended without being written is given back to the session
    once as the job `write_back`, in the same step; a stale one and a review comment are not; a later `review_2` job
    of the head names the label again for the session."""
    reviewed = {"review1": clean(1), "review2": clean(2), "ci": "success", "hub_writes": True}
    closing = delivered(step(facts(**reviewed), State()))
    [write] = closing.writes
    failed = replace(closing, writes=(replace(write, claimed_at=NOW, outcome="refused:http_404"),))
    back = step(facts(**reviewed), failed)
    assert back.order is not None
    assert (back.step, back.order.kind, back.order.reason, back.order.outcome) == (
        "closing",
        machine.WRITE_BACK,
        machine.CLOSING_COMMENT,
        "refused:http_404",
    )
    prompt = texts.text(back.order, REPO, 7)
    assert texts.WRITE_BACK_CLOSING.split("(", 1)[0] in prompt
    assert "Finished at head" in prompt
    assert back.writes[0].back is True
    assert State.of(back.json(NOW)) == back
    assert step(facts(**reviewed), delivered(back)).order == delivered(back).order  # once
    stale = replace(closing, writes=(replace(write, claimed_at=NOW, outcome="stale"),))
    assert step(facts(**reviewed), stale).order == closing.order
    # a closing comment that may have reached GitHub is never posted a second time
    unclear = replace(closing, writes=(replace(write, claimed_at=NOW, outcome="unclear:http_502"),))
    assert step(facts(**reviewed), unclear).order == closing.order
    # the label: given back, and a second Review 2 job of the head names it for the session
    found = facts(review1=clean(1), hub_writes=True)
    labelled = delivered(step(found, State()))
    [label] = labelled.writes
    refused = replace(labelled, writes=(replace(label, claimed_at=NOW, outcome="unclear:http_502"),))  # idempotent
    given = delivered(step(found, refused))
    assert given.order is not None
    assert (given.step, given.order.kind, given.order.labels) == ("review_2", machine.WRITE_BACK, ("platform", "ci"))
    assert '["platform", "ci"]' in texts.text(given.order, REPO, 7)
    again = step(found, given, machine.REVIEW_WAIT + timedelta(seconds=1))
    assert again.order is not None
    assert (again.order.kind, again.order.labels, again.order.hub) == ("review_2", ("platform", "ci"), False)


def test_every_job_kind_is_one_the_audit_takes() -> None:
    """Review 1 of #1950: the hub audits every new job as `task.mode_driver {job}`, so the audit's enum of `job` - in
    the hub's detail schema and in the contract - names exactly the machine's job kinds, `write_back` included."""
    [schema] = DETAIL_SCHEMAS["task.mode_driver"]["properties"]["job"]
    contract = json.loads((ROOT / "contracts/audit/task.mode_driver.json").read_text(encoding="utf-8"))
    assert set(schema["enum"]) == set(machine.KINDS) == set(contract["properties"]["job"]["enum"])


def test_a_review_comment_the_hub_could_not_post_goes_back_with_its_record() -> None:
    """Review 2 of #1950: a recorded review comment that ended refused goes back to the session once as `write_back`,
    carrying its write, so the job text rebuilds the record and the run never waits `REVIEW_WAIT` for it; an `unclear`
    one is never given back."""
    found = facts(base="develop")
    review = delivered(step(found, State()))
    assert review.order is not None
    write = machine.Write(id=make_id(), kind=machine.REVIEW_COMMENT, head=HEAD, at=NOW, run=1, passes=1, model=_MODEL)
    refused = replace(review, writes=(replace(write, claimed_at=NOW, outcome="refused:http_403"),))
    back = step(found, refused, timedelta(minutes=1))
    assert back.order is not None
    assert (back.step, back.order.kind, back.order.reason, back.order.run, back.order.base) == (
        "review_1",
        machine.WRITE_BACK,
        machine.REVIEW_COMMENT,
        1,
        "develop",
    )
    assert back.order.write is not None
    assert State.of(back.json(NOW)) == back
    prompt = texts.text(back.order, REPO, 7)
    assert texts.WRITE_BACK_REVIEW.format(run=1, outcome="refused:http_403") in prompt
    record = texts.review_record(back.order.write, REPO, 7, "develop")
    assert record in prompt
    assert a38_reviews.read_comment(record) == a38_reviews.Review(1, HEAD, "no_defect", 0)
    unclear = replace(review, writes=(replace(write, claimed_at=NOW, outcome="unclear:http_502"),))
    assert step(found, unclear, timedelta(minutes=1)).order == review.order


def test_a_write_given_back_never_replaces_a_fix_job() -> None:
    """Review 2 of #1950: the label claimed without an outcome, Review 2 with defects gives `fix_review`; after
    `CLAIM_WAIT` the label ends `unclear:no_outcome`, but the fix job stays - no second `fix_review`, no second round -,
    and the wait for the push goes on to `no_push`."""
    found = facts(review1=clean(1), hub_writes=True)
    labelled = delivered(step(found, State()))
    [label] = labelled.writes
    claimed = replace(labelled, writes=(replace(label, claimed_at=NOW),))
    defects = replace(found, review2=Review(machine.DEFECTS, 52, NOW))
    fixing = delivered(step(defects, claimed, timedelta(minutes=1)))
    assert fixing.order is not None
    assert (fixing.step, fixing.order.kind, fixing.rounds) == ("fixing", "fix_review", 1)
    later = step(defects, fixing, machine.CLAIM_WAIT + timedelta(minutes=2))
    assert later.order == fixing.order  # no write_back, no second fix job
    assert (later.rounds, later.writes[0].outcome, later.writes[0].back) == (1, machine.NO_OUTCOME, False)
    asked = step(defects, later, machine.FIX_WAIT + timedelta(minutes=2))
    assert asked.order is not None
    assert (asked.order.kind, asked.order.reason) == ("ask", "no_push")


def test_a_given_back_write_keeps_the_wait_of_the_running_review() -> None:
    """Review 1 of #1950: the job `write_back` replaces a delivered `review_2` job, but the review's wait still counts
    from that job's delivery, so no second `review_2` job comes before `REVIEW_WAIT` after it."""
    found = facts(review1=clean(1), hub_writes=True)
    ordered = step(found, State())
    assert ordered.order is not None
    late = NOW + timedelta(hours=3)
    handed = replace(ordered, order=replace(ordered.order, delivered_at=late, session_id=UUID(int=7)))
    [label] = handed.writes
    failed = replace(handed, writes=(replace(label, claimed_at=NOW, outcome="refused:http_403"),))
    back = step(found, failed, timedelta(hours=3, minutes=5))
    assert back.order is not None
    assert (back.order.kind, back.since) == (machine.WRITE_BACK, late)
    given = replace(back, order=replace(back.order, delivered_at=late, session_id=UUID(int=7)))
    assert step(found, given, timedelta(hours=6)) == given  # 3 hours after the review job's delivery: still waiting
    again = step(found, given, timedelta(hours=7, seconds=1))
    assert again.order is not None
    assert (again.order.kind, again.tries) == ("review_2", 2)


def test_review_2_s_record_carries_its_answering_prompt_where_the_policy_names_the_model() -> None:
    """ADR-1882: where the central policy names Review 2's model for the base, the run's prompt that the record names
    carries the answering sentence instead of the posting sentence, and the guard copy still reads it clean."""
    repo = "DFXswiss/agent"
    assert texts.review2_model(repo, "develop") is not None
    prompt = texts.run_prompt(2, repo, 7, HEAD, "develop")
    assert texts.REVIEW2_ANSWER.format(run=2) in prompt
    assert texts.REVIEW2_POSTING.format(run=2) not in prompt
    write = machine.Write(make_id(), machine.REVIEW_COMMENT, HEAD, NOW, run=2, passes=1, model=_MODEL)
    body = texts.review_record(write, repo, 7, "develop")
    assert body.count(texts.REVIEW2_ANSWER.format(run=2).strip()) >= 2  # both lanes' prompts
    assert a38_reviews.read_comment(body) == a38_reviews.Review(2, HEAD, "no_defect", 0, "claude-fable-5-2")


_MODEL = ("Anthropic", "Claude Fable 5.2", "claude-fable-5-2")


def test_a_later_review_2_job_names_the_label_once_the_hub_s_write_ended() -> None:
    """Review 1 of #1950: once the hub's one label write of the head ended - `done` and the label removed since, or
    `stale` - a later `review_2` job of the head names the label for the session instead of telling it to set none."""
    found = facts(review1=clean(1), hub_writes=True)
    labelled = delivered(step(found, State()))
    [label] = labelled.writes
    for outcome in ("done", "stale"):
        ended = replace(labelled, writes=(replace(label, claimed_at=NOW, outcome=outcome),))
        again = step(found, ended, machine.REVIEW_WAIT + timedelta(seconds=1))
        assert again.order is not None
        assert (again.order.kind, again.order.labels, again.order.hub, again.writes) == (
            "review_2",
            ("platform", "ci"),
            False,
            ended.writes,
        )


def test_a_failed_label_needs_no_job_once_the_pull_request_carries_ci_or_is_ready() -> None:
    """Review 1 of #1950: a label the hub could not set is marked given back without a job when the draft carries
    `ci` again or is no draft any more."""
    found = facts(review1=clean(1), hub_writes=True)
    labelled = delivered(step(found, State()))
    [label] = labelled.writes
    failed = replace(labelled, writes=(replace(label, claimed_at=NOW, outcome="refused:http_403"),))
    for now_facts in (replace(found, labels=("ci",)), replace(found, draft=False)):
        quiet = step(now_facts, failed)
        assert quiet.order == failed.order  # no job
        assert quiet.writes[0].back is True


def test_a_claim_without_its_outcome_is_ended_unclear_after_the_wait() -> None:
    """Review 1 of #1950: a write claimed without a recorded outcome is never left open - after `CLAIM_WAIT` the
    machine ends it `unclear:no_outcome`; the label goes back to the session, the closing comment is never posted
    twice."""
    found = facts(review1=clean(1), hub_writes=True)
    labelled = delivered(step(found, State()))
    [label] = labelled.writes
    claimed = replace(labelled, writes=(replace(label, claimed_at=NOW),))
    assert step(found, claimed, timedelta(minutes=5)) == claimed  # within the wait: the outcome may still come
    back = step(found, claimed, machine.CLAIM_WAIT + timedelta(seconds=1))
    assert back.order is not None
    assert (back.order.kind, back.order.outcome, back.writes[0].outcome) == (
        machine.WRITE_BACK,
        machine.NO_OUTCOME,
        machine.NO_OUTCOME,
    )
    reviewed = {"review1": clean(1), "review2": clean(2), "ci": "success", "hub_writes": True}
    closing = delivered(step(facts(**reviewed), State()))
    [comment] = closing.writes
    lost = replace(closing, writes=(replace(comment, claimed_at=NOW),))
    ended = step(facts(**reviewed), lost, machine.CLAIM_WAIT + timedelta(seconds=1))
    assert (ended.step, ended.order, ended.writes[0].outcome) == ("done", closing.order, machine.NO_OUTCOME)


def test_a_state_without_writes_keeps_its_stored_form() -> None:
    """A state and a job of a task without the hub's writes are stored as before (no `writes`, no `hub` key)."""
    state = delivered(step(facts(), State()))
    stored = state.json(NOW)
    assert "writes" not in stored
    assert "hub" not in stored["order"]
    assert State.of(stored) == state


def test_the_hub_s_review_record_is_a_clean_record_of_its_run_and_head() -> None:
    """The record the hub posts for a review run without any defect (`texts.review_record`): the hub's copy of the A38
    guard's parser reads it as a clean review of exactly that run and head, with the model of the reviewer's session
    in the title and on both lanes, and the confirmed auto-merge class outside the machine block."""
    model = ("Anthropic", "Claude Opus 5.5", "claude-opus-5-5")
    for run, confirmed in ((1, None), (2, "bugfix")):
        write = machine.Write(
            id=make_id(),
            kind=machine.REVIEW_COMMENT,
            head=HEAD,
            at=NOW,
            run=run,
            passes=2,
            model=model,
            confirmed=confirmed,
        )
        body = texts.review_record(write, REPO, 7, "develop")
        assert a38_reviews.declaration_reasons(body) == []
        # a Review 2 names its model (the parser's `model`, develop's ADR-1882 read); a Review 1 names none
        named = "claude-opus-5-5" if run == 2 else None
        assert a38_reviews.read_comment(body) == a38_reviews.Review(run, HEAD, "no_defect", 0, named)
        title = ("First" if run == 1 else "Second") + " review with Claude Opus 5.5"
        assert body.splitlines()[:2] == ["EN:", title]
        assert body.count("Model number: claude-opus-5-5") == 2
        assert texts.REMINDER in body
        assert (declared.CONFIRMED_LINE.search(body) is not None) == (confirmed is not None)
        assert State.of(replace(State(), writes=(write,)).json(NOW)).writes == (write,)


def test_the_failures_of_an_older_head_are_counted_whatever_the_step() -> None:
    """ADR-1467 section 5: the most left-out failures of the head stay in the state, also while the turn runs."""
    counted = step(facts(turn_ended=False, stale=2), State())
    assert (counted.step, counted.stale) == ("observe", 2)
    assert step(facts(turn_ended=False, stale=1), counted).stale == 2
    assert step(facts(turn_ended=False, stale=0, head=OTHER), counted).stale == 0


def test_a_state_and_a_job_stored_before_the_triage_still_read() -> None:
    state = delivered(step(facts(), State()))
    stored = state.json(NOW)
    del stored["reran"], stored["stale"]
    assert stored["order"] is not None
    del stored["order"]["runs"]
    assert State.of(stored) == state
    rerun = step(facts(review1=clean(1), review2=clean(2), ci="failure", rerun=((5, 1), (6, 2)), stale=3), State())
    assert State.of(rerun.json(NOW)) == rerun
    assert rerun.json(NOW)["reran"] == [[5, 1], [6, 2]]
    assert machine.runs_of(None) == ()


LIGHT = ("platform-pr-check.yml", "platform-static.yml")


EMPTY = facts(unchanged=True, light=LIGHT, branch="feature", base="develop")
"""A head that adds nothing to its base: the signed empty start commit of a new draft (live run of 2026-12-22)."""


@pytest.mark.parametrize(
    ("found", "later", "wanted"),
    [
        # a head without change gets no job, whatever else its facts say
        pytest.param(EMPTY, timedelta(), (machine.OBSERVE, "no_change_yet", None), id="empty"),
        pytest.param(replace(EMPTY, ci="failure"), timedelta(), (machine.OBSERVE, "no_change_yet", None), id="red"),
        pytest.param(replace(EMPTY, ci="pending"), timedelta(), (machine.OBSERVE, "no_change_yet", None), id="pending"),
        pytest.param(
            replace(EMPTY, review1=clean(1), review2=clean(2), ci="success"),
            timedelta(),
            (machine.OBSERVE, "no_change_yet", None),
            id="reviewed-and-green",
        ),
        pytest.param(
            replace(EMPTY, review1=Review(machine.DEFECTS, 41, NOW)),
            timedelta(),
            (machine.OBSERVE, "no_change_yet", None),
            id="findings",
        ),
        pytest.param(
            replace(EMPTY, mergeable="conflict"), timedelta(), (machine.OBSERVE, "no_change_yet", None), id="conflict"
        ),
        pytest.param(EMPTY, timedelta(days=3), (machine.OBSERVE, "no_change_yet", None), id="days-later"),
        # the reader has not counted the head's changed files yet: a while without a job and without a reason
        pytest.param(
            replace(EMPTY, unchanged=False, change_read=False),
            machine.CARRY_WAIT,
            (machine.OBSERVE, None, None),
            id="unread",
        ),
        pytest.param(
            replace(EMPTY, unchanged=False, change_read=False),
            machine.CARRY_WAIT + timedelta(seconds=1),
            (machine.REVIEW_1, None, "review_1"),
            id="unread-too-long",
        ),
        # a head with a change: the normal flow
        pytest.param(replace(EMPTY, unchanged=False), timedelta(), (machine.REVIEW_1, None, "review_1"), id="changed"),
        pytest.param(
            replace(EMPTY, unchanged=False, review1=clean(1)),
            timedelta(),
            (machine.REVIEW_2, None, "review_2"),
            id="changed-reviewed-1",
        ),
        pytest.param(
            replace(EMPTY, unchanged=False, mergeable="conflict"),
            timedelta(),
            (machine.CONFLICT, None, "conflict"),
            id="changed-conflict",
        ),
    ],
)
def test_a_head_without_change_gets_no_job_and_a_head_with_one_does(
    found: Facts, later: timedelta, wanted: tuple[str, str | None, str | None]
) -> None:
    """ADR-1417 addendum of 2026-12-22 (task #2407: `review_1` of the signed empty start commit of DFXswiss/agent#2041
    at `09f9515` and #2144 at `0367779`): a head whose diff against its merge base is empty gets neither a review job
    nor a check job; `observe` names `no_change_yet`. The head is observed at `NOW` and decided `later`."""
    observed = step(replace(found, turn_ended=False), State())
    assert (observed.step, observed.order) == (machine.OBSERVE, None)
    decided = step(found, observed, later)
    assert (decided.step, decided.wait_reason, None if decided.order is None else decided.order.kind) == wanted


def test_the_first_change_after_an_empty_head_starts_the_normal_flow() -> None:
    """The draft's empty start head waits in `observe`; the session's turn opening and ending keeps it there with its
    reason; its first pushed change is a new head whose first `review_1` job names the light checks (ADR-1478)."""
    empty = step(EMPTY, State())
    assert (empty.step, empty.wait_reason, empty.order, empty.lit) == (machine.OBSERVE, "no_change_yet", None, False)
    assert step(EMPTY, empty, timedelta(minutes=5)) == empty  # the same reason: nothing new to audit
    assert State.of(empty.json(NOW)) == empty
    busy = step(replace(EMPTY, turn_ended=False), empty, timedelta(minutes=6))
    assert (busy.step, busy.wait_reason) == (machine.OBSERVE, "turn_open")
    again = step(EMPTY, busy, timedelta(minutes=7))
    assert (again.step, again.wait_reason, again.order) == (machine.OBSERVE, "no_change_yet", None)
    pushed = step(replace(EMPTY, head=OTHER, unchanged=False), again, timedelta(minutes=8))
    assert pushed.order is not None
    assert (pushed.step, pushed.head, pushed.wait_reason, pushed.order.kind, pushed.order.head, pushed.order.light) == (
        machine.REVIEW_1,
        OTHER,
        None,
        "review_1",
        OTHER,
        LIGHT,
    )
    # a count that names a change after all for the same head clears the reason and gives the head's job
    counted = step(replace(EMPTY, unchanged=False), empty, timedelta(minutes=9))
    assert counted.order is not None
    assert (counted.step, counted.wait_reason, counted.order.kind) == (machine.REVIEW_1, None, "review_1")
    # a head that got its job keeps it when a count of no change comes late
    assert step(EMPTY, delivered(counted), timedelta(minutes=10)) == delivered(counted)


def test_every_wait_reason_is_one_the_audit_takes() -> None:
    """The hub audits each new wait reason as `task.mode_driver {reason}`: every reason of `machine.WAITS`,
    `no_change_yet` included, is in the audit's enum of the hub's detail schema and of the contract."""
    [schema] = DETAIL_SCHEMAS["task.mode_driver"]["properties"]["reason"]
    contract = json.loads((ROOT / "contracts/audit/task.mode_driver.json").read_text(encoding="utf-8"))
    assert set(machine.WAITS) <= set(schema["enum"])
    assert set(machine.WAITS) <= set(contract["properties"]["reason"]["enum"])


def test_the_first_review_1_job_of_a_head_starts_its_light_checks() -> None:
    """ADR-1478: with light checks the first `review_1` job of a head names them and the branch; a repeated job and a
    head without light checks name none."""
    first = step(facts(light=LIGHT, branch="feature", base="develop"), State())
    assert first.order is not None
    assert (first.order.kind, first.order.light, first.order.branch, first.order.base) == (
        "review_1",
        LIGHT,
        "feature",
        "develop",
    )
    again = step(facts(light=LIGHT, branch="feature"), delivered(first), machine.REVIEW_WAIT + timedelta(seconds=1))
    assert again.order is not None
    assert (again.order.kind, again.order.light, again.order.branch) == ("review_1", (), None)
    plain = step(facts(), State())
    assert plain.order is not None
    assert (plain.order.light, plain.order.branch) == ((), None)
    review2 = step(facts(light=LIGHT, branch="feature", review1=clean(1)), State())
    assert review2.order is not None
    assert (review2.order.kind, review2.order.light) == ("review_2", ())


def test_a_light_check_that_goes_red_ends_the_wait_for_the_reviews() -> None:
    """ADR-1478: a red check of a head with light checks before Review 2 gives the fix job at once - with run 1 while
    Review 1 has no record (the session ends its review subagent), without once Review 1 passed; the re-run of
    ADR-1467 comes first where it applies. Without light checks the reviews come first, as before."""
    reviewing = delivered(step(facts(light=LIGHT, branch="feature"), State()))
    red = facts(light=LIGHT, branch="feature", ci="failure")
    fixing = step(red, reviewing, timedelta(minutes=5))
    assert fixing.order is not None
    assert (fixing.step, fixing.order.kind, fixing.order.run, fixing.rounds) == ("fixing", "fix_checks", 1, 1)
    passed = step(replace(red, review1=clean(1)), State())
    assert passed.order is not None
    assert (passed.order.kind, passed.order.run) == ("fix_checks", None)
    rerun = step(replace(red, rerun=((5, 1),)), reviewing, timedelta(minutes=5))
    assert rerun.order is not None
    assert rerun.order.kind == "rerun"
    unlit = step(replace(red, light=()), reviewing, timedelta(minutes=5))
    assert unlit == reviewing  # without light checks a red check waits for the reviews (ADR-902)
    finished = step(replace(red, review1=clean(1), review2=clean(2)), State())
    assert finished.order is not None
    assert (finished.order.kind, finished.order.run) == ("fix_checks", None)


def test_a_red_light_check_and_the_findings_of_review_1_go_into_one_fix_job() -> None:
    """ADR-1478: Review 1 found defects and a light check of the same head is red - one fix job names both (the review
    comment in `fix_checks`), once per head and comment; its text names the comment next to the failed check."""
    red = facts(light=LIGHT, branch="feature", ci="failure", review1=Review(machine.DEFECTS, 9, NOW))
    fixing = step(red, State())
    assert fixing.order is not None
    assert (fixing.step, fixing.order.kind, fixing.order.run, fixing.order.comment_id) == (
        "fixing",
        "fix_checks",
        None,
        9,
    )
    assert step(red, delivered(fixing), timedelta(minutes=5)) == delivered(fixing)  # the same job is not given twice
    assert State.of(fixing.json(NOW)) == fixing
    prompt = texts.text(fixing.order, "DFXswiss/agent", 7)
    assert "review comment 9 lists them" in prompt
    assert "subagent.stop" not in prompt  # Review 1 has ended: nothing to stop
    # after a fix job for the findings alone, a light check that goes red gives the job with both
    findings = step(replace(red, ci="pending"), State())
    assert findings.order is not None
    assert (findings.order.kind, findings.order.comment_id) == ("fix_review", 9)
    both = step(red, delivered(findings), timedelta(minutes=5))
    assert both.order is not None
    assert (both.order.kind, both.order.comment_id, both.rounds) == ("fix_checks", 9, 2)


def test_a_review_a_red_light_check_left_running_is_waited_for_not_ordered_again() -> None:
    """ADR-1478: the job `rerun` of a red light check leaves Review 1 running and names it, so the session acts on its
    result - once the re-run shows, the machine waits for that review again with its tries and from the start of its
    wait (no second `review_1` job, no second dispatch of the light checks; an invalid record posted meanwhile starts
    the run again at once); a `fix_checks` job without run 1 leaves Review 2 running the same way; after the fix job
    with run 1, which ended Review 1, the next `review_1` job names no light checks, since they ran on the head."""
    reviewing = delivered(step(facts(light=LIGHT, branch="feature"), State()))
    assert (reviewing.lit, reviewing.running) == (True, None)
    red = facts(light=LIGHT, branch="feature", ci="failure", rerun=((5, 1),))
    rerun = delivered(step(red, reviewing, timedelta(minutes=5)))
    assert rerun.order is not None
    assert (rerun.step, rerun.order.kind, rerun.order.run, rerun.tries) == ("rerun", "rerun", 1, 1)
    assert (rerun.running, rerun.running_since) == (1, NOW)  # Review 1's job was delivered at NOW
    assert State.of(rerun.json(NOW)) == rerun
    prompt = texts.text(rerun.order, REPO, 7)
    assert texts.REVIEWING_STEP.format(title="Review 1") in prompt
    assert texts.RERUN_STEPS[0] not in prompt  # the findings of the running review may be pushed
    later = timedelta(minutes=8)
    waiting = step(replace(red, ci="pending"), rerun, later)
    assert (waiting.step, waiting.order, waiting.tries, waiting.since) == ("review_1", rerun.order, 1, NOW)
    assert (waiting.running, waiting.running_since) == (None, None)
    assert step(replace(red, ci="pending"), waiting, machine.REVIEW_WAIT) == waiting  # within the review's own wait
    retried = step(replace(red, ci="pending"), waiting, machine.REVIEW_WAIT + timedelta(seconds=1))
    assert retried.order is not None
    assert (retried.order.kind, retried.order.light, retried.tries) == ("review_1", (), 2)
    invalid = replace(red, ci="pending", review1=Review(machine.INVALID, 8, NOW + timedelta(minutes=6)))
    restarted = step(invalid, rerun, later)  # posted while the re-run ran: a result of the review's wait
    assert restarted.order is not None
    assert (restarted.order.kind, restarted.tries) == ("review_1", 2)
    # the same attempts red again: the re-run's wait counts from the delivery of the job `rerun`, also after the
    # machine went back to the wait for Review 1, whose step began earlier
    late = replace(rerun, order=replace(rerun.order, delivered_at=NOW + timedelta(minutes=10)))
    waited = step(red, late, timedelta(minutes=11))
    assert (waited.step, waited.wait_reason) == ("rerun", machine.RERUN_PENDING)
    back_to_review = step(replace(red, ci="pending"), waited, timedelta(minutes=12))
    # back to the review left running: a new step, so the reason of the re-run's wait is gone (Review 1 of #1944)
    assert (back_to_review.step, back_to_review.since, back_to_review.wait_reason) == ("review_1", NOW, None)
    # 10 minutes after the re-run's delivery: still waiting for it, named
    named = step(red, back_to_review, timedelta(minutes=20))
    assert named == replace(back_to_review, wait_reason=machine.RERUN_PENDING)
    # the re-run has shown (pending, nothing to re-run): the machine waits for the review, no reason (Review 1 of #1944)
    shown = step(replace(red, ci="pending", rerun=()), named, timedelta(minutes=21))
    assert (shown.step, shown.wait_reason) == ("review_1", None)
    given_up = step(red, back_to_review, timedelta(minutes=10) + machine.RERUN_WAIT + timedelta(seconds=1))
    assert given_up.order is not None
    assert (given_up.order.kind, given_up.order.run, given_up.running) == ("fix_checks", 1, None)
    # a second red check after the re-run gives the fix job, which ends Review 1
    again_red = step(replace(red, rerun=((5, 2),)), rerun, later)
    assert again_red.order is not None
    assert (again_red.order.kind, again_red.order.run, again_red.running) == ("fix_checks", 1, None)
    # the fix job with run 1 ended Review 1: a new job without a second dispatch of the light checks
    stopped = delivered(step(replace(red, rerun=()), reviewing, timedelta(minutes=5)))
    assert stopped.order is not None
    assert (stopped.order.kind, stopped.order.run, stopped.running, stopped.lit) == ("fix_checks", 1, None, True)
    anew = step(replace(red, rerun=(), ci="success"), stopped, later)
    assert anew.order is not None
    assert (anew.order.kind, anew.order.light, anew.order.branch) == ("review_1", (), None)


def test_the_re_run_s_wait_counts_from_a_new_job_of_the_review_left_running() -> None:
    """ADR-1478: an invalid record of the review the job `rerun` left running gives that review's next job, which
    replaces the job `rerun`: the re-run's wait then counts from that job's delivery, and the fix job after it ends the
    review (run 1), since an invalid record counts as none."""
    red = facts(light=LIGHT, branch="feature", ci="failure", rerun=((5, 1),))
    reviewing = delivered(step(replace(red, ci="pending", rerun=()), State()))
    rerun = delivered(step(red, reviewing, timedelta(minutes=5)))
    invalid = Review(machine.INVALID, 8, NOW + timedelta(minutes=6))
    retried = step(replace(red, ci="pending", review1=invalid), rerun, timedelta(minutes=8))
    assert retried.order is not None
    assert (retried.order.kind, retried.tries) == ("review_1", 2)
    handed = replace(retried, order=replace(retried.order, delivered_at=NOW + timedelta(minutes=9)))
    red_again = replace(red, review1=invalid)
    # 11 minutes after the delivery of the new job: the re-run is still waited for, named
    named = step(red_again, handed, timedelta(minutes=20))
    assert named == replace(handed, wait_reason=machine.RERUN_PENDING)
    shown = step(replace(red_again, ci="pending", rerun=()), named, timedelta(minutes=21))  # the re-run has shown
    assert (shown.step, shown.wait_reason) == ("review_1", None)
    fixing = step(red_again, handed, timedelta(minutes=9) + machine.RERUN_WAIT + timedelta(seconds=1))
    assert fixing.order is not None
    assert (fixing.order.kind, fixing.order.run, fixing.running) == ("fix_checks", 1, None)


def test_a_review_2_a_red_light_check_left_running_is_waited_for_again() -> None:
    """ADR-1478: Review 2 runs and a light check goes red - the fix job without run 1 leaves it running, and the machine
    waits for it again from the start of its wait; an invalid Review 2 record is no result either."""
    later = timedelta(minutes=8)
    reviewed = facts(light=LIGHT, branch="feature", review1=clean(1))
    second = delivered(step(reviewed, State()))
    assert (second.lit, second.running) == (False, None)
    fixing = delivered(step(replace(reviewed, ci="failure"), second, later))
    assert fixing.order is not None
    assert (fixing.order.kind, fixing.order.run, fixing.tries, fixing.running) == ("fix_checks", None, 1, 2)
    back = step(replace(reviewed, ci="success"), fixing, later)
    assert (back.step, back.order, back.since) == ("review_2", fixing.order, NOW)
    invalid = replace(reviewed, review2=Review(machine.INVALID, 9, NOW), ci="failure")
    fixed = step(invalid, second, later)
    assert fixed.order is not None
    assert (fixed.order.kind, fixed.order.run, fixed.running) == ("fix_checks", None, 2)


def test_a_job_with_light_checks_survives_its_json() -> None:
    first = step(facts(light=LIGHT, branch="feature"), State())
    assert State.of(first.json(NOW)) == first
    assert first.json(NOW)["order"]["light"] == list(LIGHT)


def test_a_conflict_is_resolved_by_the_session_or_left_to_auto_fix() -> None:
    conflict = step(facts(mergeable="conflict"), State())
    assert conflict.order is not None
    assert (conflict.step, conflict.order.kind, conflict.rounds) == ("conflict", "conflict", 1)
    assert step(facts(mergeable="conflict"), delivered(conflict), timedelta(minutes=10)) == delivered(conflict)
    left = step(facts(mergeable="conflict", fixer=True), State())
    assert (left.step, left.order, left.rounds) == ("conflict", None, 0)
    assert step(facts(mergeable="conflict", fixer=True), left) == left
    # Review 1 of #1944: the conflict job is out and auto-fix goes on, then off again: the job is the reason, no other
    handed = delivered(conflict)
    fixer = step(facts(mergeable="conflict", fixer=True), handed, timedelta(minutes=1))
    assert fixer.wait_reason == "auto_fix"
    off = step(facts(mergeable="conflict"), fixer, timedelta(minutes=2))
    assert (off.step, off.order, off.wait_reason) == ("conflict", handed.order, None)
    busy = step(facts(mergeable="conflict", turn_ended=False), fixer, timedelta(minutes=3))
    assert busy.wait_reason == "turn_open"
    ended = step(facts(mergeable="conflict"), busy, timedelta(minutes=4))  # the turn ended, auto-fix off
    assert (ended.step, ended.order, ended.wait_reason) == ("conflict", handed.order, None)


def test_a_conflict_job_names_the_files_of_both_sides_and_waits_for_them_a_while() -> None:
    """ADR-1469: with the switch on the job waits in `conflict` for the build that lists the files both sides changed,
    at most `PREPARE_WAIT`; the list (or none) goes into the job, and a job already given is not given again."""
    pending = facts(mergeable="conflict", overlap_pending=True)
    waiting = step(pending, State())
    assert (waiting.step, waiting.order, waiting.rounds, waiting.since) == ("conflict", None, 0, NOW)
    assert step(pending, waiting, machine.PREPARE_WAIT) == waiting
    late = step(pending, waiting, machine.PREPARE_WAIT + timedelta(seconds=1))
    assert late.order is not None
    assert (late.step, late.order.kind, late.order.paths, late.order.overlap, late.rounds) == (
        "conflict",
        "conflict",
        None,
        None,
        1,
    )
    listed = step(facts(mergeable="conflict", overlap=(("a.py", "b.md"), 2)), waiting, timedelta(minutes=1))
    assert listed.order is not None
    assert (listed.order.paths, listed.order.overlap, listed.rounds) == (("a.py", "b.md"), 2, 1)
    assert step(facts(mergeable="conflict", overlap_pending=True), delivered(listed)) == delivered(listed)
    clean_merge = step(facts(mergeable="conflict", overlap=((), 0)), State())
    assert clean_merge.order is not None
    assert (clean_merge.order.paths, clean_merge.order.overlap) == ((), 0)
    # after a review job of the head the wait starts with the step, not with that job
    reviewing = delivered(step(facts(), State()))
    moved = step(pending, reviewing, timedelta(minutes=1))
    assert (moved.step, moved.since, moved.order) == ("conflict", NOW + timedelta(minutes=1), reviewing.order)
    assert step(pending, moved, timedelta(minutes=11)) == moved


def test_a_conflict_job_s_list_survives_its_json_and_an_older_state_reads_without_one() -> None:
    listed = delivered(step(facts(mergeable="conflict", overlap=(("a.py",), 140)), State()))
    stored = listed.json(NOW)
    assert stored["order"]["paths"] == ["a.py"]
    assert stored["order"]["overlap"] == 140
    assert State.of(stored) == listed
    plain = step(facts(mergeable="conflict"), State())
    assert "paths" not in plain.json(NOW)["order"]
    assert "overlap" not in plain.json(NOW)["order"]
    assert State.of(plain.json(NOW)) == plain


def test_the_conflict_job_with_the_hub_s_list() -> None:
    """ADR-1469: the job names the files of both sides (at most `PATHS_SHOWN`, the count of all) and the steps that
    avoid the refusals measured in 30 days; without a list the job is that of ADR-1417."""
    call = f'{{"repo": "{REPO}", "number": 7}}'
    listed = texts.text(_order("conflict", paths=("src/a.py", "docs/b\nc.md"), overlap=2), REPO, 7)
    assert "Both sides changed 2 file(s) since the merge base (the hub's read): src/a.py, docs/b?c.md." in listed
    assert f"2. Call github.merge_base with {call}." in listed
    assert texts.PREPARED_CALL.format(call=call) in listed
    # ADR-084 as amended by #3282: a session saves everything before it drops the directory, and asks nobody for it
    assert "discard: true replaces the whole directory for good, also changes the refusal does not name" in listed
    assert "person" not in texts.PREPARED_CALL
    assert texts.PREPARED_RESOLVE in listed
    assert texts.PREPARED_COMMIT in listed
    for refusal in ("workspace_dirty", "merge_unsupported", "conflicts_unresolved", "merge_pending", "merge_outdated"):
        assert refusal in listed, refusal
    many = tuple(f"f{index}.py" for index in range(100))
    cut = texts.text(_order("conflict", paths=many, overlap=140), REPO, 7)
    assert "f29.py and 110 more. The conflicts are among them" in cut
    assert "f30.py" not in cut
    exact = texts.text(_order("conflict", paths=many[:30], overlap=30), REPO, 7)
    assert "f29.py. The conflicts" in exact
    clean_merge = texts.text(_order("conflict", paths=(), overlap=0), REPO, 7)
    assert "no file was changed on both sides since the merge base" in clean_merge
    assert texts.CLEAN in clean_merge
    assert texts.CLEAN_COMMIT in clean_merge
    plain = texts.text(_order("conflict"), REPO, 7)
    assert all(line in plain for line in texts.CONFLICT_STEPS)
    assert "the hub's read" not in plain
    assert "merge_unsupported (a fork head)" in texts.CONFLICT_STEPS[0]  # the refusal of the call, before the push


@pytest.mark.parametrize(
    "values",
    [
        {},
        {"paths": ("src/a.py",), "overlap": 1},
        {"paths": (), "overlap": 0},
        {"reason": machine.MERGE_UNKNOWN},
    ],
    ids=["plain", "listed", "clean", "unknown"],
)
def test_every_conflict_job_merges_at_once_and_tests_after_the_push(values: dict[str, object]) -> None:
    """ADR-1088, amendment of 2026-12-27: the session merges itself, a workspace with other work goes to a new subagent,
    and the merge is pushed before any test."""
    job = texts.text(_order("conflict", **values), REPO, 7)
    assert job.count(texts.MERGE_SELF) == 1
    assert "never leave the merge to a subagent whose turn still runs" in job
    assert job.count(texts.DIRTY) == 1
    assert "neither wait nor discard anything" in job
    assert "start a new subagent (subagent.request) at once, whose empty workspace" in job
    assert "which never merges, closes or force-pushes the pull request" in job
    assert "A subagent started for this merge ends its turn here with the pushed SHA as its answer" in job
    scope = "you resolved" if values else "the merge changed"  # the plain job names no files
    assert f"Run the targeted tests of the files {scope} and repair" in job
    assert job.count("the targeted tests") == job.count(texts.PUSH_FIRST) == 1
    assert "before any test: the base moves while a test run waits" in job
    assert job.index("push to the same branch") < job.index("Run the targeted tests")


def test_the_round_after_the_limit_asks_the_person() -> None:
    state = replace(step(facts(turn_ended=False), State()), rounds=machine.ROUNDS)
    asked = step(facts(review1=Review(machine.DEFECTS, 9, NOW)), state)
    assert asked.order is not None
    assert (asked.step, asked.order.reason, asked.rounds) == ("asked", "rounds", machine.ROUNDS)


def test_a_closed_pull_request_ends_and_a_reopened_one_starts_over() -> None:
    started = delivered(step(facts(), State()))
    closed = step(facts(open=False), started)
    assert (closed.step, closed.order) == ("closed", None)
    assert step(facts(open=False), closed) == closed
    reopened = step(facts(turn_ended=False), replace(closed, rounds=4))
    assert (reopened.step, reopened.rounds) == ("observe", 0)


def test_the_state_survives_its_json() -> None:
    assert State.of(None) == State() == State.of({})
    state = delivered(step(facts(review1=clean(1), private=True), State()))
    assert State.of(state.json(NOW)) == state
    assert state.json(NOW)["at"] == "2026-12-16T12:00:00.000Z"
    bare = step(facts(), State())
    assert State.of(bare.json(NOW)) == bare
    assert State.of(step(facts(turn_ended=False), State()).json(NOW)).order is None


def judged(run: int, outcome: str = machine.CARRIED, at: datetime = NOW, **values: object) -> machine.Carry:
    """The hub's judgement of `run` for the head: the comment 200 + run of the older head `OTHER`."""
    return machine.Carry(run, outcome, OTHER, 200 + run, at, **values)  # type: ignore[arg-type]


def observed(*carry: machine.Carry) -> State:
    """A newly observed head with the hub's judgements."""
    return replace(step(facts(turn_ended=False), State()), carry=carry)


def test_a_carried_review_counts_as_the_head_s_and_its_jobs_name_it() -> None:
    """ADR-1468: a run without a comment of the head counts the hub's judgement `carried`; Review 2's job and the
    closing job name the older head; a comment of the head wins over a carried one."""
    both = observed(judged(1, evidence=machine.TREE, value="t" * 40), judged(2, evidence=machine.PATCH_ID))
    found = facts(carriable=frozenset({1, 2}), light_ran=True)
    waiting = step(replace(found, ci="pending"), both)
    assert (waiting.step, waiting.order) == ("checks", None)  # no review job: both reviews carried
    closing = step(replace(found, ci="success"), waiting)
    assert closing.order is not None
    assert (closing.order.kind, closing.order.comments, closing.order.carried) == (
        "closing",
        (201, 202),
        (OTHER, OTHER),
    )
    one = step(facts(light_ran=True), observed(judged(1)))
    assert one.order is not None
    assert (one.order.kind, one.order.comments, one.order.carried) == ("review_2", (201,), (OTHER, None))
    assert one.order.labels is None  # a draft without `ci`: only a person adds it before a Review 1 comment (ADR-983)
    own = step(facts(review1=clean(1), light_ran=True), observed(judged(1)))
    assert own.order is not None
    assert (own.order.comments, own.order.carried) == ((101,), (None, None))  # the head's own comment wins
    private = step(facts(private=True, light_ran=True), observed(judged(1), judged(2)))
    assert private.order is not None
    assert private.order.kind == "review_1"  # a private repository's suite needs a Review 1 comment of the head
    off = step(facts(carry_on=False, light_ran=True), observed(judged(1), judged(2)))
    assert off.order is not None
    assert off.order.kind == "review_1"  # the switch off: no judgement counts, also one recorded while it was on
    for outcome in (machine.CHANGED, machine.UNPROVEN):
        given = step(facts(carriable=frozenset({1})), observed(judged(1, outcome)))
        assert given.order is not None
        assert given.order.kind == "review_1"  # only `carried` counts


def held(state: State) -> State:
    """A newly observed head that waits for what the hub is to know: nothing changes but the named end of the wait."""
    return replace(state, wait_until=NOW + machine.CARRY_WAIT)


def test_a_new_head_waits_for_the_judgement_a_while() -> None:
    """While an older clean review could carry over and the hub has not judged the run, a newly observed head waits at
    most `CARRY_WAIT`; a run nothing could carry, or a later step, does not wait."""
    found = facts(carriable=frozenset({1, 2}))
    start = observed()
    assert step(found, start, machine.CARRY_WAIT) == held(start)
    late = step(found, start, machine.CARRY_WAIT + timedelta(seconds=1))
    assert late.order is not None
    assert late.order.kind == "review_1"
    nothing = step(facts(carriable=frozenset({2})), start)
    assert nothing.order is not None
    assert nothing.order.kind == "review_1"  # run 1 has nothing to carry
    half = observed(judged(1))
    assert step(replace(found, light_ran=True), half) == held(half)  # run 2 is still judged
    moved = step(replace(found, light_ran=True), replace(half, step=machine.CHECKS))
    assert moved.order is not None
    assert moved.order.kind == "review_2"  # no longer in `observe`: no wait


def test_a_new_head_waits_for_the_hub_s_comparison_a_while() -> None:
    """ADR-2930: while the hub compares a newly observed head with the head a clean review record names, no review of
    that run is ordered, at most `CARRY_WAIT`; a carried record is the head's review, a lapsed one gets its job."""
    found = facts(records=True, carry_on=False, comparing=frozenset({1, 2}))
    start = observed()
    assert step(found, start) == step(found, start, machine.CARRY_WAIT) == held(start)
    late = step(found, start, machine.CARRY_WAIT + timedelta(seconds=1))
    assert late.order is not None
    assert late.order.kind == "review_1"
    lapsed = step(replace(found, comparing=frozenset()), start)
    assert lapsed.order is not None
    assert lapsed.order.kind == "review_1"
    both = step(replace(found, comparing=frozenset(), review1=clean(1), review2=clean(2), ci="pending"), start)
    assert both.order is None or not both.order.kind.startswith("review_")


def test_a_carried_review_1_without_light_checks_gets_the_head_its_own() -> None:
    """ADR-902 starts the light checks on a Review 1 comment of the head: when they have no run `LIGHT_WAIT` after the
    judgement, the head gets its own Review 1, and the carried one no longer counts for it."""
    both = observed(judged(1), judged(2))
    found = facts(carriable=frozenset({1, 2}), ci="pending")
    within = step(found, both, machine.LIGHT_WAIT)
    assert (within.step, within.own_review1) == ("checks", False)
    own = step(found, within, machine.LIGHT_WAIT + timedelta(seconds=1))
    assert own.order is not None
    assert (own.step, own.own_review1, own.order.kind) == ("review_1", True, "review_1")
    delivered_own = delivered(own)
    assert step(found, delivered_own, machine.LIGHT_WAIT * 2) == delivered_own  # waits for its own Review 1
    reviewed = step(replace(found, review1=clean(1), ci="success"), delivered_own, machine.LIGHT_WAIT * 2)
    assert reviewed.order is not None
    assert (reviewed.order.kind, reviewed.order.carried) == ("closing", (None, OTHER))
    ran = step(replace(found, light_ran=True), both, machine.LIGHT_WAIT * 4)
    assert (ran.step, ran.own_review1) == ("checks", False)  # the light checks ran: the carry stands


def test_the_judgements_survive_the_json_and_an_older_state_reads() -> None:
    carry = (judged(1, evidence=machine.TREE, value="t" * 40), judged(2, machine.CHANGED))
    state = replace(observed(*carry), own_review1=True)
    assert State.of(state.json(NOW)) == state
    older = state.json(NOW)
    del older["carry"], older["own_review1"]
    assert State.of(older) == replace(state, carry=(), own_review1=False)
    ordered = step(facts(light_ran=True), observed(judged(1)))
    assert ordered.order is not None
    stored = ordered.json(NOW)
    assert State.of(stored) == ordered
    del stored["order"]["carried"]
    assert State.of(stored).order.carried == (None, None)  # type: ignore[union-attr]
    assert machine.OUTCOMES == ("carried", "changed", "unproven")
    assert machine.EVIDENCE == ("tree", "patch_id")


def scoped(**values: object) -> machine.Scope:
    """The hub's scope of Review 1 of the head: the interdiff since `OTHER`, whose Review 1 is comment 401."""
    found = {"files": ("src/a.py", "src/b.py"), "interdiff_lines": 12, "own_lines": 300, **values}
    return machine.Scope(machine.SCOPED, OTHER, 401, NOW, **found)  # type: ignore[arg-type]


def test_a_later_review_1_waits_for_its_scope_and_names_it() -> None:
    """ADR-1476: a later head waits for the hub's scope as for a carry-over judgement; the job `review_1` carries a
    `scoped` scope while the switch is on, none for a `full` scope or with the switch off; Review 2's job never."""
    found = facts(scopable=True, scope_on=True)
    start = observed()
    assert step(found, start, machine.CARRY_WAIT) == held(start)
    late = step(found, start, machine.CARRY_WAIT + timedelta(seconds=1))
    assert late.order is not None
    assert (late.order.kind, late.order.scope) == ("review_1", None)  # the scope did not come: the whole diff
    ordered = step(found, replace(start, scope=scoped()))
    assert ordered.order is not None
    assert (ordered.order.kind, ordered.order.scope) == ("review_1", scoped())
    full = machine.Scope(machine.FULL, OTHER, 401, NOW, reason="wide")
    unscoped = step(found, replace(start, scope=full))
    assert unscoped.order is not None
    assert unscoped.order.scope is None
    off = step(facts(scopable=False, scope_on=False), replace(start, scope=scoped()))
    assert off.order is not None
    assert off.order.scope is None  # the switch off: no scope goes into the job
    second = step(replace(found, review1=clean(1)), replace(start, scope=scoped()))
    assert second.order is not None
    assert (second.order.kind, second.order.scope) == ("review_2", None)  # Review 2 stays a full review


def test_a_scoped_review_1_job_starts_the_light_checks_and_a_carried_review_1_counts() -> None:
    """ADR-1476 with ADR-1478: the first `review_1` job of a later head carries both the hub's scope and the head's
    light checks; a red light check after a carried clean Review 1 gives the fix job without run 1, since the carried
    review counts as the head's Review 1 (ADR-1468)."""
    found = facts(scopable=True, scope_on=True, light=LIGHT, branch="feature")
    first = step(found, replace(observed(), scope=scoped()))
    assert first.order is not None
    assert (first.order.kind, first.order.scope, first.order.light, first.lit) == ("review_1", scoped(), LIGHT, True)
    carried = facts(carriable=frozenset({1}), light=LIGHT, branch="feature", light_ran=True, ci="failure")
    fixing = step(carried, observed(judged(1)))
    assert fixing.order is not None
    assert (fixing.order.kind, fixing.order.run, fixing.running) == ("fix_checks", None, None)


def test_a_carried_head_that_needs_its_own_review_1_gets_the_scope() -> None:
    """A carried Review 1 whose light checks did not start falls back to the head's own Review 1 (ADR-1468): that job
    names the hub's scope (ADR-1476); while the carried Review 1 counts, the scope is not used."""
    both = replace(observed(judged(1), judged(2)), scope=scoped())
    found = facts(carriable=frozenset({1, 2}), scopable=True, scope_on=True, ci="pending")
    waiting = step(found, both)
    assert (waiting.step, waiting.order) == ("checks", None)  # the carried reviews count: no review job
    own = step(found, waiting, machine.LIGHT_WAIT + timedelta(seconds=1))
    assert own.order is not None
    assert (own.own_review1, own.order.kind, own.order.scope) == (True, "review_1", scoped())


def test_a_scope_survives_the_json_and_an_older_state_reads() -> None:
    state = replace(observed(), scope=scoped(base_from="1" * 40, base_to="2" * 40, findings=(52, 41)))
    assert State.of(state.json(NOW)) == state
    older = state.json(NOW)
    del older["scope"]
    assert State.of(older).scope is None
    ordered = step(facts(scopable=True, scope_on=True), state)
    stored = ordered.json(NOW)
    assert State.of(stored) == ordered
    del stored["order"]["scope"]
    assert State.of(stored).order.scope is None  # type: ignore[union-attr]
    assert machine.SCOPES == ("scoped", "full")


def test_the_job_of_a_scoped_review_1_names_its_scope() -> None:
    """The fixed prompt keeps every sentence of a pass lane's prompt and adds the scope: the interdiff range, the
    touched files, a moved merge base, the earlier findings and the record line of the A38 comment."""
    scope = scoped(base_from="1" * 40, base_to="2" * 40, findings=(52, 41))
    order = _order("review_1", run=1, scope=scope)
    text = texts.text(order, REPO, 7)
    prompt = texts.review_prompt(order, REPO, 7)
    assert prompt in text
    assert texts.REMINDER in prompt
    assert texts.QUALITY in prompt
    assert f"Review the interdiff {OTHER}...{HEAD} in the touched files" in prompt
    assert f"The merge base moved from {'1' * 40} to {'2' * 40}" in prompt
    assert "Check that the findings of the earlier review comments 52, 41 are fixed." in prompt
    line = texts.SCOPE_LINE.format(reviewed=OTHER[:12], head=HEAD[:12], files=2)
    assert f"its record carries the line `{line}` right after the `Runs` line" in prompt
    assert prompt.endswith("Touched files:\n- src/a.py\n- src/b.py")
    assert "first run agent a38 review-scope" not in text  # the hub's scope replaces the reduced review's start text
    assert f"0. A later round: the hub scoped this Review 1 to the interdiff since head {OTHER[:12]}" in text
    same_base = scoped(files=(), base_from="1" * 40, base_to="1" * 40)
    plain = texts.review_prompt(_order("review_1", run=1, scope=same_base), REPO, 7)
    assert "merge base moved" not in plain
    assert "earlier review comments" not in plain
    assert plain.endswith("- (none: no file of the pull request changed since then)")
    unscoped = texts.review_prompt(_order("review_1", run=1), REPO, 7)
    fixed = texts.REVIEW_PROMPT.format(title="Review 1", run=1, repo=REPO, number=7, head=HEAD)
    # Review 1's subagent of the profile `review` answers with its comment (amendment of 2026-12-23)
    assert unscoped == fixed.replace(texts.REVIEW2_POSTING.format(run=1), texts.REVIEW2_ANSWER.format(run=1))


@pytest.mark.parametrize("records", [False, True], ids=["comments", "records"])
def test_while_the_record_decides_review_1_offers_no_reduced_review(records: bool) -> None:
    """With `records_decide` step 0 of an unscoped Review 1 without an earlier clean record offers no reduced review by
    agent a38 review-scope; off, the job reads as before. The text of a scope of review comments
    (`scope._FINDINGS`, `carry` candidates) names their IDs (Review 1 of #2364, F1); with `records_decide` a scope in a
    kept job counts nothing (ADR-3099). The machine names a scope only in a job of its own source
    (`test_a_scope_counts_only_from_the_source_the_switch_names`)."""
    scope = scoped(findings=(52, 41))
    prompt = texts.review_prompt(_order("review_1", run=1, scope=scope, records=records), REPO, 7)
    assert (f"the last reviewed head is {OTHER} (its Review 1 comment 401)." in prompt) is not records
    assert ("Check that the findings of the earlier review comments 52, 41 are fixed." in prompt) is not records
    unscoped = texts.text(_order("review_1", run=1, records=records), REPO, 7)
    assert (texts.RECORD_FIRST_STEP in unscoped) is records
    assert ("first run agent a38 review-scope" in unscoped) is not records
    classes = texts.text(_order("review_1", run=1, records=records), REPO, 7, classes=True)
    assert ("review-scope with --classes" in classes) is not records


BASE_SHA = "5" * 40
"""The tip of the base the hub's comparison kept (`machine.Reviewed`)."""
TIP = "7" * 40
"""The proved tip of the base (`machine.Reviewed`)."""


@pytest.mark.parametrize("classes", [False, True])
@pytest.mark.parametrize("run", [1, 2])
def test_a_review_job_of_either_run_names_the_last_clean_record_of_its_run(run: int, classes: bool) -> None:
    """ADR-3099: with an earlier clean record of the run the job tells the session to class the head with the one
    classifier and to give the reduced review of a conflict resolution only for the class `merge`; every other class,
    and a command that fails, gets the job's own prompt, which stays in the job unchanged."""
    named = {1: (OTHER, "record-1", BASE_SHA, TIP), 2: ("d" * 40, "record-2", "6" * 40, "8" * 40)}
    review1 = clean(1) if run == 2 else None
    found = facts(records=True, base="develop", reviewed=(named[1], named[2]), review1=review1)
    job = step(found, observed()).order
    assert job is not None
    assert (job.kind, job.run, job.reviewed) == (f"review_{run}", run, named[run])
    assert Order.of(job.json()) == job
    text = texts.text(job, REPO, 7, classes=classes)
    head, record, started, tip = named[run]
    assert f"The last head with a clean Review {run} record is {head} (record {record})." in text
    assert f"--reviewed {head} --reviewed-base {started} --base-tip {tip} --head {HEAD}" in text
    assert "its base branch is still develop;" in text
    assert "the branch develop as base" in text
    assert f"{started} is the tip of the base the hub read before GitHub's history" in text
    assert f"{tip} the newest commit of the base the hub has proved" in text
    assert "git merge-base" not in text  # the evidence is of that time, never computed from the present base
    assert f"--pr 7 --records --run {run}{' --classes' if classes else ''} --prompt <file>" in text
    fallback = "for every other class, or when the command fails, the prompt below, which is the full review"
    assert fallback in text
    assert texts.review_prompt(job, REPO, 7, classes=classes) in text
    assert texts.RECORD_FIRST_STEP not in text


@pytest.mark.parametrize("run", [1, 2])
def test_without_an_earlier_clean_record_of_the_run_the_job_offers_no_reduced_review(run: int) -> None:
    """No clean record of the run, or comments that decide: the job names no earlier head, and its stored form is that
    of a job written before ADR-3099."""
    other = ((OTHER, "record", BASE_SHA, TIP), None) if run == 2 else (None, (OTHER, "record", BASE_SHA, TIP))
    review1 = clean(1) if run == 2 else None
    job = step(facts(records=True, reviewed=other, review1=review1), observed()).order
    assert job is not None
    assert (job.run, job.reviewed) == (run, None)
    assert "reviewed" not in job.json()
    assert "--records --run" not in texts.text(job, REPO, 7)
    both = ((OTHER, "record", BASE_SHA, TIP), (OTHER, "record", BASE_SHA, TIP))
    comments = step(facts(records=False, reviewed=both, review1=review1), observed()).order
    assert comments is not None
    assert comments.reviewed is None


def test_while_the_records_decide_review_1_never_falls_back_to_the_interdiff() -> None:
    """ADR-3099 point 5: whatever is no mere merge of the base, or cannot be classed, gets the full review, and so does
    a head for which the hub names no earlier one because a condition is not proved, or not in time: a scope of
    ADR-1476 kept before goes into neither job, only into that of a review comment."""
    of_records = replace(scoped(), comment_id=None, record_id=RECORD)
    start = replace(observed(), scope=of_records)
    named = facts(records=True, scope_on=True, scopable=True, reviewed=((OTHER, "record", BASE_SHA, TIP), None))
    job = step(named, start).order
    assert job is not None
    assert (job.kind, job.scope, job.reviewed) == ("review_1", None, (OTHER, "record", BASE_SHA, TIP))
    late = machine.CARRY_WAIT + timedelta(seconds=1)
    for unproved, waited in (({}, timedelta(0)), ({"reviewed_unread": True}, late)):
        full = step(replace(named, reviewed=(None, None), **unproved), start, waited).order  # type: ignore[arg-type]
        assert full is not None
        assert (full.kind, full.scope, full.reviewed) == ("review_1", None, None)
        assert "Review the interdiff" not in texts.text(full, REPO, 7)
        assert texts.run_prompt(1, REPO, 7, HEAD, full.base, records=True) in texts.text(full, REPO, 7)
    comments = step(replace(named, records=False), replace(start, scope=scoped())).order
    assert comments is not None
    assert comments.scope == scoped()
    # a job ordered before keeps its stored scope: its text is the full review all the same
    for order in (
        job,
        _order("review_1", run=1, records=True, scope=scoped(), reviewed=(OTHER, "record", BASE_SHA, TIP)),
    ):
        text = texts.text(order, REPO, 7)
        assert "--records --run 1" in text
        assert "Review the interdiff" not in text
        assert "Touched files:" not in text
        assert texts.run_prompt(1, REPO, 7, HEAD, order.base, records=True) in text
        assert "run no agent a38 review-scope" not in text


def test_a_job_stored_without_the_base_commit_or_the_tip_offers_no_reduced_review() -> None:
    """A job of an earlier form of ADR-3099 names no base commit or no proved tip: read again, it is the full review."""
    job = _order("review_1", run=1, records=True, reviewed=(OTHER, "record", BASE_SHA, TIP))
    assert Order.of(job.json()) == job
    for earlier in ([OTHER, "record"], [OTHER, "record", BASE_SHA]):
        assert Order.of({**job.json(), "reviewed": earlier}).reviewed is None


@pytest.mark.parametrize("kept_records", [False, True], ids=["ordered for a comment", "ordered for a record"])
@pytest.mark.parametrize("given", [False, True], ids=["not delivered", "offered again"])
def test_a_job_kept_from_before_carries_no_scope_while_the_records_decide(given: bool, kept_records: bool) -> None:
    """Review 2 of #3099: a job written before the deployment or before the records decided is read from the stored
    state with its interdiff scope, which no proof of the base stands behind. It is dropped, handed or not, and the
    head gets the full review as a new job that asks for the record."""
    scope = replace(scoped(), comment_id=None, record_id=RECORD) if kept_records else scoped()
    order = _order("review_1", run=1, scope=scope, records=kept_records, labels=None if kept_records else ("ci",))
    before = replace(observed(), step=machine.REVIEW_1, order=order, tries=1)
    stored = State.of((delivered(before) if given else before).json(NOW))
    assert stored.order is not None
    assert stored.order.scope == scope
    assert machine.outdated(stored.order)  # so no session gets it before the next pass (`notices.coordinator`)
    job = step(facts(records=True, scope_on=True, scopable=True, gone=given), stored, timedelta(minutes=2)).order
    assert job is not None
    assert job.id != order.id
    assert (job.kind, job.records, job.scope, job.labels, job.reoffered) == ("review_1", True, None, None, 0)
    text = texts.text(job, REPO, 7)
    assert "Review the interdiff" not in text
    assert "the hub scoped this Review 1" not in text
    assert texts.RECORD_FIRST_STEP in text
    assert texts.run_prompt(1, REPO, 7, HEAD, None, records=True) in text


@pytest.mark.parametrize("given", [False, True], ids=["not delivered", "offered again"])
def test_a_review_2_job_of_a_comment_gives_way_to_what_the_records_ask_for(given: bool) -> None:
    """Review 2 of #3194: a Review 2 job a review comment allowed proves no Review 1 record of the head. It is dropped,
    and the head gets Review 1, or Review 2 only with its clean Review 1 record; while the turn runs it gets nothing."""
    order = _order("review_2", run=2, comments=(101,), labels=("ci",))
    before = replace(observed(), step=machine.REVIEW_2, order=order, tries=1)
    stored = State.of((delivered(before) if given else before).json(NOW))
    late = timedelta(minutes=2)
    found = facts(records=True, gone=given)
    for review1, kind in ((None, "review_1"), (clean(1), "review_2")):
        job = step(replace(found, review1=review1), stored, late).order
        assert job is not None
        assert job.id != order.id
        assert (job.kind, job.records, job.labels, job.reoffered) == (kind, True, None, 0)
    running = step(replace(found, turn_ended=False), stored, late)
    assert (running.step, running.order) == (machine.OBSERVE, None)
    # while the comments decide, the same job stays, or comes again
    kept = step(replace(found, records=False, review1=clean(1)), stored, late).order
    assert kept is not None
    assert (kept.kind, kept.records, kept.comments, kept.reoffered) == ("review_2", False, (101,), int(given))


def test_only_a_review_job_of_a_comment_or_with_a_scope_is_outdated() -> None:
    assert not machine.outdated(_order("closing"))
    assert not machine.outdated(_order("review_2", run=2, records=True))
    assert machine.outdated(_order("review_2", run=2))


@pytest.mark.parametrize("given", [False, True], ids=["not delivered", "offered again"])
def test_a_kept_job_names_the_earlier_head_the_facts_prove_now(given: bool) -> None:
    """ADR-3099 point 5: between the order and its delivery, or before it is offered again, the base may have changed or
    a person may have requested changes: the job then names what the facts prove in that pass, or no head."""
    named = (OTHER, "record", BASE_SHA, TIP)
    found = facts(records=True, base="develop", reviewed=(named, None))
    first = step(found, observed())
    state = delivered(first) if given else first
    late = timedelta(minutes=2)
    for present in (
        named,
        (*named[:3], "8" * 40),
        None,
        (OTHER, "record", "8" * 40, TIP),
        ("d" * 40, "another record", BASE_SHA, TIP),
    ):
        job = step(replace(found, gone=given, reviewed=(present, None)), state, late).order
        assert job is not None
        assert (job.run, job.reviewed) == (1, present)
        assert ("--base-tip" in texts.text(job, REPO, 7)) is (present is not None)


@pytest.mark.parametrize("run", [1, 2])
def test_an_undelivered_job_names_the_earlier_head_again_once_it_is_proved_again(run: int) -> None:
    """Review 1 of #3194: named, unread for a pass, named again. The same job is the full review only while the head is
    not proved, also when it was ordered without one; once a session has it, nothing changes it any more."""
    named = (OTHER, "record", BASE_SHA, TIP)
    proved = facts(records=True, base="develop", reviewed=(named, named), review1=clean(1) if run == 2 else None)
    unread = replace(proved, reviewed=(None, None), reviewed_unread=True)
    unproved = replace(unread, reviewed_unread=False)
    passes = ((unread, None), (proved, named), (unproved, None), (proved, named))
    for first in (proved, unproved):
        state = step(first, observed())
        order = state.order
        assert order is not None
        assert (order.run, order.reviewed) == (run, first.reviewed[run - 1])
        for minute, (found, expected) in enumerate(passes, 1):
            state = step(found, state, timedelta(minutes=minute))
            job = state.order
            assert job is not None
            assert (job.id, job.reviewed) == (order.id, expected)
            assert ("its base branch is still develop;" in texts.text(job, REPO, 7)) is (expected is not None)
        given = delivered(state)
        for found in (unread, unproved):
            assert step(found, given, timedelta(minutes=6)).order == given.order
        full = delivered(step(unread, state, timedelta(minutes=6)))
        assert step(proved, full, timedelta(minutes=7)).order == full.order


def test_while_the_records_decide_a_review_1_waits_for_no_scope() -> None:
    """The scope would go into no job (ADR-3099): the wait of ADR-1476 holds only while the comments decide."""
    found = facts(records=True, scope_on=True, scopable=True, reviewed=((OTHER, "record", BASE_SHA, TIP), None))
    state = replace(observed(), step=machine.OBSERVE)
    assert not machine._awaits_carry(found, state, 1, NOW)
    assert not machine._awaits_carry(replace(found, reviewed=(None, None)), state, 1, NOW)
    assert machine._awaits_carry(replace(found, records=False), state, 1, NOW)


def test_a_job_waits_for_the_facts_that_decide_the_reduced_review_and_no_longer() -> None:
    """ADR-3099 point 5: an earlier clean record is there, but not yet whether a person requests changes. Review 1 waits
    from the observation of the head, Review 2 from its Review 1; after `CARRY_WAIT` the job is the full review."""
    unread = facts(records=True, reviewed_unread=True)
    start = replace(observed(), step=machine.OBSERVE, since=NOW)
    waiting = step(unread, start)
    assert (waiting.step, waiting.order) == (machine.OBSERVE, None)
    assert step(replace(unread, leads=True), start).wait_reason == machine.CARRY_PENDING
    late = machine.CARRY_WAIT + timedelta(seconds=1)
    job = step(unread, start, late).order
    assert job is not None
    assert (job.kind, job.reviewed) == ("review_1", None)
    named = step(replace(unread, reviewed_unread=False, reviewed=((OTHER, "record", BASE_SHA, TIP), None)), start).order
    assert named is not None
    assert named.reviewed == (OTHER, "record", BASE_SHA, TIP)
    second = replace(unread, review1=replace(clean(1), at=NOW))
    given = replace(start, step=machine.REVIEW_1)
    assert step(second, given).order is None
    assert step(replace(second, leads=True), given).wait_reason == machine.CARRY_PENDING
    full = step(second, given, late).order
    assert full is not None
    assert (full.kind, full.reviewed) == ("review_2", None)
    comments = step(replace(unread, records=False), start).order
    assert comments is not None


def test_no_review_waits_for_facts_a_throttled_reader_cannot_bring() -> None:
    """ADR-1417, addendum "A review needs no fresh read": while the reader cannot read, neither run waits for the facts
    that would name an earlier clean head; the job comes at once and is the full review."""
    throttled = facts(records=True, reviewed_unread=True, unreadable=True)
    start = replace(observed(), step=machine.OBSERVE, since=NOW)
    first = step(throttled, start).order
    assert first is not None
    assert (first.kind, first.reviewed) == ("review_1", None)
    reviewed = replace(throttled, review1=replace(clean(1), at=NOW))
    second = step(reviewed, replace(start, step=machine.REVIEW_1)).order
    assert second is not None
    assert (second.kind, second.reviewed) == ("review_2", None)


RECORD = "0193002d-0000-7000-8000-0000000000a1"
"""The clean Review 1 record of `OTHER` a scope of records names."""
BLOCKING = machine.Found("0193002d-0000-7000-8000-0000000000a2", 2, "c" * 40, 2)
"""A Review 2 record with two merge blockers on an earlier head."""


def test_a_scope_of_records_keeps_the_records_in_its_form() -> None:
    """A scope of the records keeps the reviewed head's Review 1 record and the earlier review records with merge
    blockers, Review 2 included, by record with run, head and count, and no comment (ADR-1476 with the records)."""
    found = machine.Scope(machine.SCOPED, OTHER, None, NOW, files=("src/a.py",), record_id=RECORD, records=(BLOCKING,))
    assert machine.Scope.of(found.json()) == found
    plain = scoped()
    assert set(plain.json()) == set(machine.Scope.of(plain.json()).json())
    assert "record_id" not in plain.json()  # a scope of comments keeps its form


def test_a_judgement_of_a_record_keeps_its_record_and_one_of_a_comment_its_form() -> None:
    """`machine.Carry` names the review record it carries while the records decide (`record_id`, no comment); the
    judgement of a comment is kept in its form from before, without the key."""
    record = machine.Carry(1, machine.CARRIED, OTHER, None, NOW, machine.TREE, "e" * 40, record_id=RECORD)
    assert machine.Carry.of(record.json()) == record
    comment = machine.Carry(1, machine.CARRIED, OTHER, 401, NOW, machine.TREE, "e" * 40)
    assert "record_id" not in comment.json()
    assert machine.Carry.of(comment.json()) == comment


def _order(kind: str, **params: object) -> Order:
    return Order(id=UUID(int=1), kind=kind, head=HEAD, at=NOW, **params)  # type: ignore[arg-type]


def test_the_light_checks_a_review_1_job_names_come_after_the_review() -> None:
    """ADR-1478 in the order of ADR-3478: the job names their start last, for a Review 1 without a defect."""
    review1 = texts.text(_order("review_1", run=1), REPO, 7)
    lit = texts.text(_order("review_1", run=1, light=("platform-pr-check.yml",), branch="feature"), REPO, 7)
    call = (
        f'{{"repo": "{REPO}", "workflow": "platform-pr-check.yml", "ref": "feature", "inputs": {{"pr": "7", "head":'
        f' "{HEAD}"}}}}'
    )
    first = "5. Only once Review 1 of this head reported no defect (ADR-3478), start its light checks: request"
    assert lit.index(texts.REVIEW_LOOP[0]) < lit.index(first) < lit.index(call)  # never beside the review
    assert "in parallel" not in lit
    assert call in lit
    assert '"base"' not in lit  # DFXswiss/agent's light workflows take no base
    app = texts.text(_order("review_1", run=1, light=("pr.yml",), branch="feature", base="develop"), "DFXswiss/app", 7)
    assert (
        f'{{"repo": "DFXswiss/app", "workflow": "pr.yml", "ref": "feature", "inputs": {{"pr": "7", "head": "{HEAD}",'
        ' "base": "develop"}}'
    ) in app
    assert "0a." not in review1
    assert first not in review1
    # a scoped Review 1 job (ADR-1476) names the light checks as well: it is the head's only job that names them
    scoped_lit = texts.text(_order("review_1", run=1, scope=scoped(), light=LIGHT, branch="feature"), REPO, 7)
    assert "0. A later round: the hub scoped this Review 1" in scoped_lit
    assert first in scoped_lit


def test_every_job_has_the_hub_s_text() -> None:
    head = f"Platform job review_1 of the working mode coordinator for pull request {REPO}#7 at head {HEAD[:12]}"
    review1 = texts.text(_order("review_1", run=1), REPO, 7)
    assert review1.startswith(head)
    assert "agent a38 review-scope" in review1
    assert f"Review 1 (A38 review run 1) of pull request {REPO}#7 at head {HEAD} (a clone" in review1
    assert review1.endswith(texts.END)
    # REVIEW.md "What the review reports": both sentences verbatim in every pass lane's prompt
    reminder = (
        "Read CONTRIBUTING.md and REVIEW.md at the base revision. Review this pull request against those files and"
        " against the linked issue. Do not change any files."
    )
    quality = "Check this pull request against the pull request quality rules of A38 (docs/a38.md in DFXswiss/agent)."
    assert reminder in review1
    assert quality in review1
    # today's loop: findings go to the session, the comment only without a defect
    assert "If you find any defect, post nothing on GitHub" in review1
    assert all(line in review1 for line in texts.REVIEW_LOOP[:-1])
    review2 = texts.text(_order("review_2", run=2, comments=(101,), labels=("x", "ci"), report=True), REPO, 7)
    assert "(comment 101)" in review2
    assert '["x", "ci"]' in review2
    assert f"0b. {texts.NO_SUITE}" in review2
    plain = texts.text(_order("review_2", run=2, comments=(101,)), REPO, 7)
    assert "0a." not in plain
    assert "0b." not in plain
    fix = texts.text(_order("fix_review", run=2, comment_id=52), REPO, 7)
    assert "Review 2 of this head found defects: its review comment 52 lists them" in fix
    assert "github.get_job_logs" in texts.text(_order("fix_checks"), REPO, 7)
    rerun = texts.text(_order("rerun", runs=((5, 1), (6, 2))), REPO, 7)
    assert (
        f're-run its run once with github.rerun, each of: {{"repo": "{REPO}", "run_id": 5}} (attempt 1),'
        f' {{"repo": "{REPO}", "run_id": 6}} (attempt 2).'
    ) in rerun
    assert all(line in rerun for line in texts.RERUN_STEPS)
    assert "github.get_job_logs" not in rerun
    # ADR-1478: the end of a Review 1 that may still run
    stop = texts.text(_order("fix_checks", run=1), REPO, 7)
    assert texts.STOP_REVIEW in stop
    assert texts.STOP_REVIEW not in texts.text(_order("fix_checks"), REPO, 7)
    assert f'github.merge_base with {{"repo": "{REPO}", "number": 7}}' in texts.text(_order("conflict"), REPO, 7)
    closing = texts.text(_order("closing", comments=(101, 102)), REPO, 7)
    comment = texts.closing_comment(_order("closing", comments=(101, 102)), REPO, 7)
    assert comment in closing
    assert comment.splitlines()[0] == (
        f"Finished at head {HEAD[:12]}: both A38 records of this head are posted above and every check of the head"
        " passed."
    )
    assert "- A38 records: comments 101 and 102" in comment
    # the platform refuses a comment that restates review results outside a marked A38 record (review_unmarked)
    assert "Review 1" not in comment
    assert "Review 2" not in comment
    # ADR-1905: the session takes the draft out of draft itself, also where lifecycle.auto_ready is set
    assert texts.READY in closing
    assert "request github.update_pull_request with draft false" in closing


def test_the_texts_name_a_carried_review() -> None:
    """ADR-1468: Review 2's job names the carried Review 1 with its older head; the closing comment names each carried
    A38 record with its head and still restates no review result (`review_unmarked`)."""
    review2 = texts.text(_order("review_2", run=2, comments=(201,), carried=(OTHER, None)), REPO, 7)
    assert f"0. Review 1 of head {OTHER[:12]} (comment 201) carries over to this head" in review2
    assert "0a." not in review2
    reported = texts.text(_order("review_2", run=2, comments=(201,), carried=(OTHER, None), report=True), REPO, 7)
    assert f"0b. {texts.NO_SUITE}" in reported  # the report step stays with a carried Review 1
    assert "0a." not in reported
    order = _order("closing", comments=(201, 102), carried=(OTHER, None))
    comment = texts.closing_comment(order, REPO, 7)
    assert comment.splitlines()[0] == (
        f"Finished at head {HEAD[:12]}: both A38 records that count for this head are posted above and every check of"
        " the head passed."
    )
    assert texts.CARRIED_LINE.format(comment=201, head=OTHER) in comment
    assert "102 of head" not in comment
    assert "Review 1" not in comment
    assert "Review 2" not in comment
    assert texts.MERGED_BY_PERSON not in comment  # a carried comment (the switch off) keeps its text of before
    plain = texts.closing_comment(_order("closing", comments=(101, 102)), REPO, 7)
    assert texts.MERGED_BY_PERSON not in plain  # a head reviewed itself names no such wait


CARRIED_RECORD = "0193002d-0000-7000-8000-0000000000a3"
"""The clean review record of `OTHER` a carried review names while `records_decide` is on."""


def _judged(run: int, *, record: str | None) -> machine.Carry:
    """The hub's judgement `carried` of run `run` from `OTHER`: of a comment, or of the review record `record`."""
    return machine.Carry(run, machine.CARRIED, OTHER, None if record else 300 + run, NOW, "tree", "e" * 40, record)


@pytest.mark.parametrize("records", [False, True], ids=["records-off", "records-on"])
def test_a_judgement_counts_only_from_the_source_the_switch_names(records: bool) -> None:
    """docs/platform/pull-request-records.md, "With the record deciding" (ADR-1468 with the records): while
    `records_decide` is on a judgement kept in the driver state that names a comment from before the activation does
    not count - the head waits for its judgement from the records and then gets its own review - and one naming a
    record counts as a carried review does today; after the way back (switch off) a judgement naming a record does not
    count and one naming a comment counts as before."""
    stale = _judged(1, record=None if records else CARRIED_RECORD)
    fresh = _judged(1, record=CARRIED_RECORD if records else None)
    found = facts(records=records, carriable=frozenset({1}), light_ran=True)
    start = observed(stale)
    assert machine._carried(found, start, 1) is None
    assert step(found, start) == held(start)  # it waits for a judgement of its source
    reviewed = step(found, start, machine.CARRY_WAIT + timedelta(seconds=1))
    assert (cast(Order, reviewed.order).kind, cast(Order, reviewed.order).run) == ("review_1", 1)
    counted = cast(Review, machine._carried(found, observed(stale, fresh), 1))
    assert (counted.carried_from, counted.record_id, counted.comment_id) == (
        OTHER,
        fresh.record_id,
        fresh.comment_id,
    )


@pytest.mark.parametrize("records", [False, True], ids=["records-off", "records-on"])
def test_a_scope_counts_only_from_the_source_the_switch_names(records: bool) -> None:
    """ADR-1476 with the records: a scope kept in the driver state from the other source - of comments from before the
    activation while `records_decide` is on, of records after the way back - goes into no job, which reviews the whole
    diff. A scope of comments goes into the job as before; while the records decide none does (ADR-3099)."""
    of_comments = machine.Scope(machine.SCOPED, OTHER, 401, NOW, files=("src/a.py",))
    of_records = machine.Scope(machine.SCOPED, OTHER, None, NOW, files=("src/a.py",), record_id=RECORD)
    own, other = (of_records, of_comments) if records else (of_comments, of_records)
    found = facts(scopable=True, scope_on=True, records=records)
    assert replace(observed(), scope=other).scoped(records) is None
    whole = cast(Order, step(found, replace(observed(), scope=other)).order)
    assert (whole.kind, whole.scope) == ("review_1", None)  # the kept scope of the other source: the whole diff
    named = cast(Order, step(found, replace(observed(), scope=own)).order)
    assert (named.kind, named.scope) == ("review_1", None if records else own)


def test_a_carried_record_is_named_by_record_and_head_and_a_person_merges_it() -> None:
    """While the records decide, the Review 2 job and the closing of a carried head name the review record and its
    head, never a comment ID, and the closing says that a person merges the pull request (ADR-1468 section 6): the
    closing record keeps codes only, so the closing job names it; no comment on GitHub names who merges."""
    found = facts(carriable=frozenset({1, 2}), light_ran=True, records=True)
    both = observed(_judged(1, record=CARRIED_RECORD), _judged(2, record=CARRIED_RECORD))
    carried = step(replace(found, ci="pending"), both)
    assert (carried.step, carried.order) == ("checks", None)  # no review job: both reviews carried from records
    reviewed = {"ci": "success", "records": True, "light_ran": True}
    closing = step(facts(**reviewed, records_decide=True), carried)
    order = cast(Order, closing.order)
    assert (order.kind, order.recorded, order.carried, order.carried_records) == (
        "closing",
        True,
        (OTHER, OTHER),
        (CARRIED_RECORD, CARRIED_RECORD),
    )
    assert Order.of(order.json()) == order
    prompt = texts.text(order, REPO, 7)
    assert f"the review record {CARRIED_RECORD} of head {OTHER}" in prompt
    assert texts.MERGED_BY_PERSON in prompt
    assert "None" not in prompt
    hub = step(facts(**reviewed, hub_writes=True), carried)
    [write] = hub.writes
    assert machine.Write.of(write.json()) == write
    comment = texts.hub_closing_comment(write, REPO, 7)
    assert texts.CARRIED_RECORD_ID_LINE.format(record=CARRIED_RECORD, head=OTHER) in comment
    assert texts.MERGED_BY_PERSON not in comment  # who merges stands on agent.dfx.swiss, not on GitHub
    assert "comment None" not in comment
    # a closing comment the hub could not write goes back to the session still naming the record and the merge
    refused = replace(delivered(hub), writes=(replace(write, claimed_at=NOW, outcome="refused:http_404"),))
    back = cast(Order, step(facts(**reviewed, hub_writes=True), refused).order)
    assert (back.kind, back.carried_records) == (machine.WRITE_BACK, (CARRIED_RECORD, CARRIED_RECORD))
    given = texts.text(back, REPO, 7)
    assert texts.CARRIED_RECORD_ID_LINE.format(record=CARRIED_RECORD, head=OTHER) in given
    assert texts.MERGED_BY_PERSON not in given
    review2 = texts.text(
        _order("review_2", run=2, comments=(None,), carried=(OTHER, None), carried_records=(CARRIED_RECORD, None)),
        REPO,
        7,
    )
    assert f"0. Review 1 of head {OTHER[:12]} (review record {CARRIED_RECORD}) carries over to this head" in review2
    assert "carried_records" not in _order("closing", comments=(101, 102)).json()  # a job of comments keeps its form


def test_a_stuck_coordinator_lets_the_session_repair_the_cause_and_asks_nobody() -> None:
    """ADR-2911: the job `ask` names why the coordinator stopped; the session repairs the cause itself, another way when
    the same cause comes again (ADR-3364), and one it cannot remove is one sentence of its answer and nobody's step."""
    reasons = {
        "rounds": "it took 10 rounds of fixes",
        "no_verdict": "review run 1 gave no valid result for this head after 2 starts",
        "no_push": "no new head came within 2 hours",
        "checks": "did not finish within 6 hours",
    }
    for reason, words in reasons.items():
        text = texts.text(_order("ask", reason=reason, run=1), REPO, 7)
        assert words in text
        assert "Ask nothing and decide yourself how it goes on" in text
        # a base that is already current gives no merge to commit: an empty commit makes the new head
        assert "when it answers up_to_date, commit with allow_empty: true instead and push" in text
        assert "take another way, not the same one again" in text
        assert "Ask nobody and hand nothing over." in text
        assert "person.request" not in text
        assert "human." not in text
    # the job of a finished head names the one step that is left instead (ADR-3371, `test_finish.py`)
    assert set(reasons) == set(machine.REASONS) - set(texts.HOLD_REPAIR)


def test_a_review_needs_no_fresh_read_of_the_merge_state() -> None:
    """DFXswiss/app#2458 at 0cc70315 (2026-12-26): a push to the base left the clean answer of a finished head not
    current, the reader was throttled, and Review 1 waited for its answer. The last answer for the head decides, for
    both runs and for the second start of a run; without any answer the machine waits only while the reader can read,
    at most `MERGE_WAIT`."""
    kept = facts(mergeable="unknown", merge_last="clean")
    throttled = facts(mergeable="unknown", unreadable=True)
    for known in (kept, replace(kept, unreadable=True), throttled):
        first = step(known, State())
        assert first.order is not None
        assert (first.order.kind, first.wait_reason) == ("review_1", None)
        second = step(replace(known, review1=clean(1)), State())
        assert second.order is not None
        assert second.order.kind == "review_2"
        again = step(known, delivered(first), machine.REVIEW_WAIT + timedelta(hours=1))
        assert again.order is not None
        assert (again.order.kind, again.tries) == ("review_1", 2)
        # a conflict the hub learns later takes over
        conflict = step(facts(mergeable="conflict"), delivered(first), timedelta(minutes=1))
        assert conflict.order is not None
        assert conflict.order.kind == "conflict"
    unread = facts(mergeable="unknown")
    waiting = step(unread, State())
    assert (waiting.order, waiting.wait_reason) == (None, machine.MERGE_UNKNOWN)
    assert step(unread, waiting, machine.MERGE_WAIT).order is None
    late = step(unread, waiting, machine.MERGE_WAIT + timedelta(seconds=1))
    assert late.order is not None
    assert late.order.kind == "review_1"  # no answer at all is no conflict: the review, not a merge of the base
    # the head waited for that answer once: Review 2 does not wait for it again
    then = step(replace(unread, review1=clean(1)), delivered(late), timedelta(minutes=20))
    assert then.order is not None
    assert then.order.kind == "review_2"
    # a known conflict is never reviewed because the reader is throttled
    assert step(replace(throttled, merge_last="conflict"), State()).wait_reason == machine.MERGE_UNKNOWN


def test_no_review_is_ordered_while_the_last_known_merge_state_is_a_conflict() -> None:
    """Evidence run of #2149 (2026-12-22, head bc96745): the hub ordered Review 1 on a head that conflicted with the
    moved base, because an `unknown` merge state (no answer yet after the push, or one for an older head or base tip)
    counted as clean. While it is unknown and the last answer for the head was a conflict there is no review job: the
    machine waits with `merge_unknown`, a conflict once
    known is the job `conflict` (ADR-1469), and a clean one orders the review."""
    unknown = facts(mergeable="unknown", merge_last="conflict")
    waiting = step(unknown, State())
    assert (waiting.step, waiting.order, waiting.wait_reason) == (machine.OBSERVE, None, machine.MERGE_UNKNOWN)
    assert step(unknown, waiting, timedelta(minutes=5)) == waiting  # the same reason: nothing new to audit
    conflict = step(facts(mergeable="conflict"), waiting, timedelta(minutes=6))
    assert conflict.order is not None
    assert (conflict.step, conflict.order.kind, conflict.wait_reason) == (machine.CONFLICT, "conflict", None)
    reviewed = step(facts(), waiting, timedelta(minutes=6))
    assert reviewed.order is not None
    assert (reviewed.step, reviewed.order.kind, reviewed.wait_reason) == ("review_1", "review_1", None)
    # Review 2 after a clean Review 1 waits too, and so does the second start of a review
    second = step(facts(mergeable="unknown", merge_last="conflict", review1=clean(1)), State())
    assert (second.order, second.wait_reason) == (None, machine.MERGE_UNKNOWN)
    again = step(unknown, delivered(reviewed), machine.REVIEW_WAIT + timedelta(hours=1))
    assert again.order == delivered(reviewed).order  # no second start of Review 1 on an unknown merge state
    assert (again.step, again.tries, again.wait_reason) == ("review_1", 1, machine.MERGE_UNKNOWN)
    assert machine.MERGE_UNKNOWN in machine.WAITS
    # the wait is bounded (Round 1 of #2159): after `MERGE_WAIT` from its start the session merges the base
    assert waiting.merge_since == NOW
    assert State.of(waiting.json(NOW)) == waiting
    held = step(unknown, waiting, machine.MERGE_WAIT)
    assert (held.order, held.wait_reason, held.merge_since) == (None, machine.MERGE_UNKNOWN, NOW)
    merging = step(unknown, waiting, machine.MERGE_WAIT + timedelta(seconds=1))
    assert merging.order is not None
    assert (merging.step, merging.order.kind, merging.order.reason, merging.rounds, merging.merge_since) == (
        machine.CONFLICT,
        "conflict",
        machine.MERGE_UNKNOWN,
        1,
        None,
    )
    text = texts.text(merging.order, REPO, 7)
    minutes = int(machine.MERGE_WAIT.total_seconds() // 60)
    assert f"for {minutes} minutes whether the head merges into its base now" in text
    assert "2. When github.merge_base lists no conflict" in text
    assert "3. Commit with merge: true" in text
    # the base merge is given once: the machine waits for its push, then asks the person (`no_push`)
    merged = delivered(merging)
    assert step(unknown, merged, machine.FIX_WAIT) == replace(merged, wait_reason=None)
    asked = step(unknown, merged, machine.FIX_WAIT + timedelta(seconds=1))
    assert asked.order is not None
    assert (asked.order.kind, asked.order.reason) == ("ask", "no_push")
    # a state known meanwhile orders the review, the wait's start cleared with it
    known = step(facts(), merged, timedelta(minutes=1))
    assert known.order is not None
    assert (known.order.kind, known.merge_since) == ("review_1", None)
    # the turn that runs meanwhile keeps the wait's start
    busy = step(facts(mergeable="unknown", merge_last="conflict", turn_ended=False), waiting, timedelta(minutes=1))
    assert (busy.wait_reason, busy.merge_since) == (machine.TURN_OPEN, NOW)
    # the audit takes the reason, in the hub's detail schema and in the contract
    [schema] = DETAIL_SCHEMAS["task.mode_driver"]["properties"]["reason"]
    contract = json.loads((ROOT / "contracts/audit/task.mode_driver.json").read_text(encoding="utf-8"))
    assert set(machine.WAITS) <= set(schema["enum"]) == set(contract["properties"]["reason"]["enum"])


def _unknown_again(waiting: State, known: Facts, unknown: Facts) -> None:
    """The wait `merge_unknown` began at `NOW`; the state is known at +5 minutes (`known`, a pass that orders no
    review), unknown again at +21 minutes (`unknown`): the known state ended the first wait, so the second one starts
    at +21 and gives no base merge before its own `MERGE_WAIT` (Review 2 of #2159)."""
    assert (waiting.wait_reason, waiting.merge_since) == (machine.MERGE_UNKNOWN, NOW)
    seen = step(known, waiting, timedelta(minutes=5))
    assert seen.merge_since is None
    assert seen.wait_reason != machine.MERGE_UNKNOWN
    again = step(unknown, seen, timedelta(minutes=21))
    assert again.order == seen.order  # no base merge with a false "15 minutes"
    assert (again.wait_reason, again.merge_since) == (machine.MERGE_UNKNOWN, NOW + timedelta(minutes=21))
    later = step(unknown, again, timedelta(minutes=21) + machine.MERGE_WAIT + timedelta(seconds=1))
    assert later.order is not None
    assert (later.order.kind, later.order.reason) == ("conflict", machine.MERGE_UNKNOWN)


def test_a_merge_state_known_while_the_turn_runs_ends_the_wait() -> None:
    """Review 2 of #2159: the start and the reason of the wait `merge_unknown` are cleared as soon as the merge state is
    known, not only by a new job - here while the session's turn runs, which decides nothing else (`_merge_known`)."""
    unknown = facts(mergeable="unknown", merge_last="conflict")
    _unknown_again(step(unknown, State()), facts(turn_ended=False), unknown)


def test_a_merge_state_known_while_the_head_awaits_its_scope_ends_the_wait() -> None:
    """Review 2 of #2159: a known merge state while the newly observed head awaits the hub's scope of Review 1
    (`_awaits_carry`, within `CARRY_WAIT`) gives no review job, and ends the wait all the same."""
    unknown = facts(mergeable="unknown", merge_last="conflict")
    _unknown_again(step(unknown, State()), facts(scopable=True, scope_on=True), unknown)


def test_a_merge_state_known_while_review_2_is_unread_ends_the_wait() -> None:
    """Review 2 of #2159: a known merge state while the head's Review 2 waits for its model to be read
    (`Facts.review2_unread`) gives no review job, and ends the wait all the same."""
    review2 = facts(mergeable="unknown", merge_last="conflict", review1=clean(1))
    _unknown_again(step(review2, State()), facts(review1=clean(1), review2_unread=True), review2)


def test_a_merge_state_known_under_the_reason_turn_open_ends_the_wait() -> None:
    """Review 2 of #2159 at 02e81c6: the wait `merge_unknown` whose reason the open turn replaced (`turn_open`) keeps
    its start; a known state seen while the turn still runs clears that start and leaves the reason `turn_open`
    (`_merge_known`, the arm without the reason `merge_unknown`), so a later `unknown` waits anew."""
    unknown = facts(mergeable="unknown", merge_last="conflict")
    waiting = step(unknown, State())
    assert (waiting.wait_reason, waiting.merge_since) == (machine.MERGE_UNKNOWN, NOW)
    busy = step(facts(mergeable="unknown", merge_last="conflict", turn_ended=False), waiting, timedelta(minutes=1))
    assert (busy.wait_reason, busy.merge_since) == (machine.TURN_OPEN, NOW)
    known = step(facts(turn_ended=False), busy, timedelta(minutes=5))
    assert (known.wait_reason, known.merge_since, known.order) == (machine.TURN_OPEN, None, None)
    later = NOW + machine.MERGE_WAIT + timedelta(minutes=6)  # past the first wait's bound
    again = step(unknown, known, later - NOW)
    assert (again.order, again.wait_reason, again.merge_since) == (None, machine.MERGE_UNKNOWN, later)


def test_the_first_review_1_job_of_a_new_head_names_the_light_checks() -> None:
    """ADR-1478 as amended on 2026-12-23 (evidence run of #2149, head 123f23a): the head's first `review_1` job is its
    only one that names the light checks, so it must name them whenever the facts name them."""
    lit = facts(light=("platform-pr-check.yml", "platform-static.yml"), branch="feature", base="develop")
    first = step(lit, State())
    assert first.order is not None
    assert (first.order.kind, first.order.light, first.order.branch, first.lit) == (
        "review_1",
        ("platform-pr-check.yml", "platform-static.yml"),
        "feature",
        True,
    )
    again = step(lit, delivered(first), machine.REVIEW_WAIT + timedelta(seconds=1))
    assert again.order is not None
    assert (again.order.kind, again.order.light) == ("review_1", ())  # the head's later jobs name none
    text = texts.text(first.order, "DFXswiss/agent", 7)
    for workflow in first.order.light:
        call = (
            f'{{"repo": "DFXswiss/agent", "workflow": "{workflow}", "ref": "feature", "inputs": {{"pr": "7", "head":'
            f' "{HEAD}"}}}}'
        )
        assert call in text  # every dispatch names `pr` and `head`; the light workflows require `head`


def test_the_review_1_subagent_answers_and_the_session_posts_its_comment() -> None:
    """Evidence run of #2149: the `review_1` job told its subagent to post the A38 comment, which the profile `review`
    refuses (`github.comment`), so the session posted it unasked. The job now says what the job `review_2` says: the
    subagent of the profile `review` answers with the comment, and the session posts it unchanged with
    `"a38_review": true` (ADR-1417 section 6, amendment of 2026-12-23)."""
    for order in (_order("review_1", run=1), _order("review_1", run=1, scope=scoped())):
        text = texts.text(order, REPO, 7)
        # KONZEPT E-104: the job names no model, so the hub starts Review 1 on the implementer's agent program
        assert (
            "Request subagent.request with no model_id (Review 1 runs on the implementer's agent program), the profile"
            ' "review", the pull_request' in text
        )
        assert f'the pull_request {{"repo": "{REPO}", "number": 7}}' in text
        assert "an explicit model_id" not in text
        assert texts.REVIEW2_ANSWER.format(run=1) in text
        assert texts.REVIEW2_POSTING.format(run=1) not in text
        assert texts.REVIEW2_LOOP[-1] in text
        assert texts.REVIEW_LOOP[-1] not in text
    assert texts.REVIEW2_ANSWER.format(run=1) in texts.run_prompt(1, REPO, 7, HEAD, None)
    assert texts.answers(1, REPO, None)
    assert not texts.answers(2, REPO, None)  # a Review 2 outside the policy keeps the job before it


@pytest.mark.parametrize("run", [1, 2])
def test_the_review_prompts_name_the_classes_of_finding_only_with_the_switch(run: int) -> None:
    """Switch `finding_classes` (ADR-2294): off, every review prompt is exactly as before; on, the fixed prompt of each
    run ends with `CLASSES_PROMPT` - the to-do list first, the to-dos claimed done, the three classes, the closed list
    of harms, the doubt rule, defects from before as tasks of their own and the review record - in the job, its scoped
    Review 1, and the record the hub posts, which the guard copy still reads clean."""
    order = _order("review_1", run=1) if run == 1 else _order("review_2", run=2, comments=(101,))
    off, on = texts.text(order, REPO, 7), texts.text(order, REPO, 7, classes=True)
    assert texts.CLASSES_PROMPT not in off
    assert off == texts.text(order, REPO, 7, classes=False)
    assert texts.run_prompt(run, REPO, 7, order.head, order.base) in off
    assert texts.run_prompt(run, REPO, 7, order.head, order.base, classes=True) in on
    assert on.count(texts.CLASSES_PROMPT) == 1
    for word in ("task.todo_list", "merge_blocker", "task_todo", "hint", "false_rule", "security, data and money"):
        assert word in texts.CLASSES_PROMPT
    if run == 1:
        scoped_on = texts.text(_order("review_1", run=1, scope=scoped()), REPO, 7, classes=True)
        assert scoped_on.count(texts.CLASSES_PROMPT) == 1
    write = machine.Write(make_id(), machine.REVIEW_COMMENT, HEAD, NOW, run=run, passes=1, model=_MODEL)
    record_off = texts.review_record(write, REPO, 7, "develop")
    record_on = texts.review_record(write, REPO, 7, "develop", classes=True)
    assert texts.CLASSES_PROMPT.strip() not in record_off
    assert record_on.count(texts.CLASSES_PROMPT.strip()) >= 2  # both lanes' prompts
    for body, classes in ((record_off, False), (record_on, True)):
        found = a38_reviews.read_comment(body, classes=classes)
        assert found is not None
        assert (found.run, found.head, found.result, found.defects) == (run, HEAD, "no_defect", 0)
    block_off, block_on = (
        json.loads(body.split("```json\n")[-1].split("\n```")[0]) for body in (record_off, record_on)
    )
    if run == 2:  # the count of merge blockers takes the place of `blocks_merge` with the switch on
        assert (block_off.get("blocks_merge"), "merge_blockers" in block_off) == (False, False)
        assert (block_on.get("merge_blockers"), "blocks_merge" in block_on) == (0, False)
        # off, the guard copy refuses the unknown key; on, it refuses `blocks_merge`: an invalid review, never none
        for body, classes in ((record_on, False), (record_off, True)):
            refused = a38_reviews.read_comment(body, classes=classes)
            assert refused is not None
            assert (refused.run, refused.head, refused.result, refused.defects) == (run, HEAD, "invalid", None)
    else:  # Review 1 names neither
        assert not {"blocks_merge", "merge_blockers"} & (set(block_off) | set(block_on))


@pytest.mark.parametrize("classes", [False, True])
def test_a_later_review_1_s_reduced_prompt_carries_the_classes_only_with_the_switch(classes: bool) -> None:
    """Review 2 of #2294 (D2): a later Review 1 whose head is of the class merge or markdown gives the subagent the
    reduced prompt `agent a38 review-scope` writes instead of the job's prompt; with the switch on, the job asks for it
    with `--classes`, so the reduced prompt ends with the finding classes (`a38_head_class.CLASSES_REDUCED`); off, the
    step is exactly as before."""
    order = _order("review_1", run=1)
    text = texts.text(order, REPO, 7, classes=classes)
    assert ("review-scope with --classes" in text) is classes
    assert ("which ends with the finding classes" in text) is classes
    assert "for the class merge or markdown give the subagent the" in text


def test_a_review_run_that_ended_without_a_result_is_started_again() -> None:
    """Test (a) of 2026-12-23, gaps 3 and 9 (task #2633 on DFXswiss/agent#2204): a Review 1 subagent whose turn the
    GitHub quota ended without an answer, and a Review 2 whose start failed, waited the whole `REVIEW_WAIT` (4 hours).
    Now a delivered review job whose run has no result is started once more when no subagent of the task runs and
    `REVIEW_IDLE` passed since the delivery and since the newest change of a subagent; then the person is asked."""
    quiet = facts(review1=clean(1), helpers_read=True)
    ordered = delivered(step(quiet, State()))
    assert ordered.order is not None
    assert (ordered.order.kind, ordered.tries) == ("review_2", 1)
    # the hub did not read the subagents: the wait is as before
    assert step(facts(review1=clean(1)), ordered, machine.REVIEW_IDLE * 3) == ordered
    # a subagent of the task runs (the review): the machine waits for it
    running = replace(quiet, helper_busy_since=NOW, helper_quiet_since=NOW + timedelta(minutes=1))
    assert step(running, ordered, machine.REVIEW_IDLE * 3) == ordered
    # Review 2 of #2414: an operation of the task has not ended (a `test.run` of the review): the run is not ended
    operating = replace(quiet, operating=True)
    assert step(operating, ordered, machine.REVIEW_IDLE * 3) == ordered
    # its turn ended without an answer at +20 minutes: started again `REVIEW_IDLE` after that
    ended = replace(quiet, helper_quiet_since=NOW + timedelta(minutes=20))
    assert step(ended, ordered, timedelta(minutes=20) + machine.REVIEW_IDLE) == ordered
    again = step(ended, ordered, timedelta(minutes=21) + machine.REVIEW_IDLE)
    assert again.order is not None
    assert (again.step, again.order.kind, again.order.run, again.tries) == ("review_2", "review_2", 2, 2)
    assert again.order.id != ordered.order.id
    # no subagent was started at all (a failed start): started again `REVIEW_IDLE` after the delivery
    assert step(quiet, ordered, machine.REVIEW_IDLE) == ordered
    failed = step(quiet, ordered, machine.REVIEW_IDLE + timedelta(seconds=1))
    assert failed.order is not None
    assert (failed.order.kind, failed.tries) == ("review_2", 2)
    # the second run ends without a result too: the person is asked, as after `REVIEW_WAIT`
    asked = step(quiet, delivered(failed), machine.REVIEW_IDLE * 2 + timedelta(seconds=2))
    assert asked.order is not None
    assert (asked.step, asked.order.kind, asked.order.reason) == ("asked", "ask", "no_verdict")
    # a result of the run decides as always
    posted = step(replace(quiet, review2=clean(2, NOW + timedelta(minutes=5))), ordered, machine.REVIEW_IDLE * 2)
    assert posted.step == "checks"


def test_a_defect_fixed_without_a_new_head_is_reviewed_again() -> None:
    """Test (a) of 2026-12-23, gap 5: a defect fixed only in the pull request's text leaves the head unchanged, so no
    new head started the review again. The review jobs tell the session to give the run to its subagent once more, the
    fix job to run the review of the same head again, and a run that ends without a result is started again by the
    hub (`test_a_review_run_that_ended_without_a_result_is_started_again`)."""
    for order in (_order("review_1", run=1), _order("review_2", run=2, comments=(101,))):
        assert texts.SAME_HEAD in texts.text(order, REPO, 7)
    fix = texts.text(_order("fix_review", run=2, comment_id=9), REPO, 7)
    assert "brings no new head: run the review of this head once more" in fix
    # the run's new clean result moves the machine on from the fix job, on the same head
    review2 = Review(machine.DEFECTS, 9, NOW)
    fixing = delivered(step(facts(review1=clean(1), review2=review2), State()))
    assert fixing.order is not None
    assert fixing.order.kind == "fix_review"
    cleaned = step(facts(review1=clean(1), review2=clean(2, NOW + timedelta(minutes=9))), fixing, timedelta(minutes=10))
    assert cleaned.step == "checks"


def test_the_first_review_job_waits_for_a_review_that_runs_already() -> None:
    """Test (a) of 2026-12-23, gap 11: the hub's `review_2` job came while the review it orders already ran on another
    order. The first job of a review run waits with `review_running` while a subagent of the task created since the
    step began still runs, at most `REVIEW_WAIT`; its result ends the wait."""
    observed = step(facts(review1=clean(1), turn_ended=False), State())
    assert (observed.step, observed.since) == ("observe", NOW)
    running = facts(review1=clean(1), helpers_read=True, helper_busy_since=NOW + timedelta(minutes=1))
    waiting = step(running, observed, timedelta(minutes=2))
    assert (waiting.step, waiting.order, waiting.wait_reason) == ("observe", None, "review_running")
    assert State.of(waiting.json(NOW)) == waiting
    older = replace(running, helper_busy_since=NOW - timedelta(minutes=1))  # a subagent from before the step
    first = step(older, observed, timedelta(minutes=2))
    assert first.order is not None
    assert first.order.kind == "review_2"
    late = step(running, waiting, machine.REVIEW_WAIT + timedelta(seconds=1))
    assert late.order is not None
    assert (late.order.kind, late.wait_reason) == ("review_2", None)
    done = step(replace(running, review2=clean(2), helper_busy_since=None), waiting, timedelta(minutes=30))
    assert done.step == "checks"


def test_auto_fix_has_a_bounded_time_then_the_session_gets_the_conflict() -> None:
    """Test (a) of 2026-12-23, gap 6: the driver logged `conflict` with `auto_fix`, then `merge_unknown`, and no
    conflict job reached the session. Auto-fix now has `AUTO_FIX_WAIT`; then the conflict job comes, once. A merge
    state that turns unknown meanwhile gives the base merge after `MERGE_WAIT`."""
    fixing = facts(mergeable="conflict", fixer=True)
    left = step(fixing, State())
    assert (left.step, left.order, left.wait_reason) == ("conflict", None, "auto_fix")
    assert step(fixing, left, machine.AUTO_FIX_WAIT) == left
    late = step(fixing, left, machine.AUTO_FIX_WAIT + timedelta(seconds=1))
    assert late.order is not None
    assert (late.step, late.order.kind, late.rounds, late.wait_reason) == ("conflict", "conflict", 1, None)
    kept = step(fixing, delivered(late), machine.AUTO_FIX_WAIT * 2)
    assert (kept.order, kept.wait_reason) == (delivered(late).order, "auto_fix")  # given once
    asked = step(fixing, delivered(late), machine.FIX_WAIT + timedelta(seconds=1))
    assert asked.order is not None
    assert (asked.order.kind, asked.order.reason) == ("ask", "no_push")  # no new head: the person, as without auto-fix
    gone = facts(mergeable="unknown", merge_last="conflict")
    unknown = step(gone, left, timedelta(minutes=1))
    assert (unknown.step, unknown.order, unknown.wait_reason) == ("conflict", None, "merge_unknown")
    merged = step(gone, unknown, timedelta(minutes=1) + machine.MERGE_WAIT + timedelta(seconds=1))
    assert merged.order is not None
    assert (merged.order.kind, merged.order.reason) == ("conflict", "merge_unknown")


def test_an_interrupted_job_is_offered_again_to_the_next_session() -> None:
    """Test (c) of 2026-12-23: after the session ended, the recovery took 41 minutes and the job changed from the
    interrupted step to `fix_checks`. A step's own delivered job whose session is gone and whose result the head does
    not carry is offered again as the same, undelivered job - `store.wake` starts a session for it - at most
    `REOFFERS` times; a result, another step's job or a closing job is not offered again."""
    ordered = delivered(step(facts(light=("platform-static.yml",)), State()))
    assert ordered.order is not None
    assert (ordered.order.kind, ordered.order.light) == ("review_1", ("platform-static.yml",))
    red = facts(gone=True, ci="failure", light=("platform-static.yml",))  # a red light check would give `fix_checks`
    again = step(red, ordered, timedelta(minutes=12))
    assert again.order is not None
    # ADR-1478: the light checks were dispatched on this head with the first job; the job offered again names none
    assert (again.order.light, again.lit) == ((), True)
    assert (again.order.branch, again.order.base) == (ordered.order.branch, ordered.order.base)
    assert (again.step, again.order.kind, again.order.run, again.tries, again.rounds) == (
        ordered.step,
        "review_1",
        1,
        ordered.tries,
        ordered.rounds,
    )
    assert (again.order.delivered_at, again.order.reoffered, again.since) == (None, 1, NOW + timedelta(minutes=12))
    assert again.order.id != ordered.order.id
    assert State.of(again.json(NOW)) == again
    assert step(red, again, timedelta(minutes=13)) == again  # undelivered: it stays the job
    second = step(red, delivered(again), timedelta(minutes=14))
    assert second.order is not None
    assert second.order.reoffered == 2
    waits = facts(gone=True)
    assert step(waits, delivered(second), timedelta(minutes=15)) == delivered(second)  # offered often enough
    answered = facts(gone=True, review1=clean(1, NOW + timedelta(minutes=5)))
    moved = step(answered, ordered, timedelta(minutes=12))
    assert moved.order is not None
    assert moved.order.kind == "review_2"  # the head carries the result: the next job
    closing = replace(ordered, step=machine.CLOSING, order=replace(ordered.order, kind=machine.CLOSING))
    assert machine._interrupted(waits, closing, NOW, make_id) == closing
    # Review 2 of #2414: a `review_2` job offered again keeps its base, so it names the same model and prompt
    second_run = delivered(step(facts(review1=clean(1), base="develop"), State()))
    assert second_run.order is not None
    assert (second_run.order.kind, second_run.order.base) == ("review_2", "develop")
    offered = step(facts(gone=True, review1=clean(1), base="develop"), second_run, timedelta(minutes=12))
    assert offered.order is not None
    assert (offered.order.kind, offered.order.base, offered.order.reoffered) == ("review_2", "develop", 1)
    first_text = texts.text(second_run.order, "DFXswiss/agent", 7)
    assert texts.text(offered.order, "DFXswiss/agent", 7) == first_text.replace(
        str(second_run.order.id), str(offered.order.id)
    )


def test_a_fix_checks_job_compares_with_the_base_first() -> None:
    """Test (a) of 2026-12-23, gap 7: the hub ordered `fix_checks` for a failure a red develop caused, and a green
    develop was not brought into a pull request whose checks were red from the old base. The job reads the base's checks
    first: red there too - nothing is fixed in the change; green now - the session merges the base."""
    text = texts.text(_order("fix_checks"), REPO, 7)
    assert texts.BASE_STEP in text
    assert text.index("1. A check of this head failed") < text.index("1b.") < text.index("2. Fix the cause")
    found = texts.text(_order("fix_checks", comment_id=9), REPO, 7)
    assert found.index("1a. Review 1 of this head found defects") < found.index("1b.")


def test_missing_rows_of_the_heavy_runs_come_after_a_clean_review_1() -> None:
    """ADR-3478: green light checks with open rows order Review 1 or the fix of its findings first, then the runs, and
    no Review 2 of that head - also without the hub leading and without the light checks on push."""
    for more in ({}, {"leads": True, "light": ("platform-pr-check.yml",)}, {"records": True}):
        rows = facts(ci=machine.ROWS_OPEN, rows_open=True, **more)
        first = step(rows, State(step="observe", repo=REPO, number=7, head=HEAD, since=NOW))
        assert first.order is not None
        assert first.order.kind == "review_1", more
        found = replace(rows, review1=Review(machine.DEFECTS, 101, NOW))
        assert cast(machine.Order, step(found, State()).order).kind == "fix_review", more
        reviewed = replace(rows, review1=clean(1))
        for review2 in (None, Review(machine.INVALID, 102, NOW)):
            runs = step(replace(reviewed, review2=review2), State())
            order = cast(machine.Order, runs.order)
            assert (runs.step, order.kind, order.run) == ("fixing", "fix_checks", None), more
            text = texts.text(order, REPO, 7)
            assert texts.ROWS_STEP in text
            # the hub's own verdict is the reason of the job, whatever GitHub shows; a red light check names none
            assert (order.reason, texts.ROWS_READ in text) == (machine.ROWS_OPEN, True), more
            red = step(replace(reviewed, ci="failure", rows_open=False, review2=review2), State())
            other = cast(machine.Order, red.order)
            assert (other.kind, other.reason) == ("fix_checks", None), more
            assert texts.ROWS_READ not in texts.text(other, REPO, 7)
        fixes = replace(reviewed, review2=Review(machine.DEFECTS, 102, NOW))
        assert cast(machine.Order, step(fixes, State()).order).kind == "fix_review", more


def test_the_step_for_missing_rows_reads_the_whole_report_and_separates_runs_from_edits() -> None:
    """The status is cut and `github.get_checks` leaves its text out, so the job names the script whose options exist;
    an ignore that may not stand there is edited, and the rows keep the reviews. The commit status starts nothing and is
    waited for by nobody (Review 2 of #3595), and a verdict that stays uncertain ends with a new run of the workflow."""
    script = (ROOT / "scripts" / "list_checks.py").read_text(encoding="utf-8")
    assert texts.ROWS_REPORT == "python3 -I scripts/list_checks.py --hold own --rows"
    assert all(option in script for option in ('"--hold"', '"--rows"'))
    assert "due.base_of(" in script  # no base is named: a clone of the bundle has `origin/base` alone
    for words in (
        texts.ROWS_REPORT,
        "that status is missing while a run is still open",
        "only the report says what there is to do",
        "once every other check of this head is green",
        "whatever that status says",
        "wait once with github.get_checks and wait_seconds 1800, never for the status",
        "only a new run of the light workflow that judges the rows ends that. You cannot start one at this head",
        "bring it in with github.merge_base, commit with merge: true and push",
        "a person with write access has to start it on GitHub",
        "name the full SHA of this head, which that form requires in the input head",
        "For each run that is still open, start that run once with test.run, unless it already runs",
        "For each run that failed and is not ignored, repair the cause first",
        "start no run: correct the entry",
        "order no Review 1 for it.",
    ):
        assert words in texts.ROWS_STEP
    assert "is the only red check" not in texts.ROWS_STEP
    assert "github.workflow_dispatch" not in texts.ROWS_STEP  # the hub refuses a session's start of a light check


def test_the_line_of_a_led_job_names_the_push_of_the_rows() -> None:
    """Review 2 of #3793: the line forbade every new head but for a merge blocker, a red check or a conflict, and open
    rows are none of these."""
    reviewed = facts(leads=True, records=True, review1=clean(1), ci="success")
    order = cast(machine.Order, step(reviewed, State()).order)
    assert (order.kind, order.leads) == ("review_2", True)
    prompt = texts.text(order, REPO, 7)
    assert "missing rows of the heavy test runs bring a new head" in prompt
    assert "changes nothing but their CSV files and keeps Review 1" in prompt


def test_the_documents_name_the_push_of_the_rows_between_the_light_checks_and_ready() -> None:
    """Review 2 of #3793: both went from green light checks to Ready or Review 2 and named no new head for the rows."""
    platform = ROOT / "docs" / "platform"
    testing = (platform / "spec" / "07-testing.md").read_text(encoding="utf-8")
    assert "(the flow: defect-free Review 1 record, light checks, Ready)" not in testing
    [flow] = [line for line in testing.splitlines() if line.startswith("The flow of a pull request into `develop`")]
    steps = ("Review 1 record", "light checks", "heavy runs", "CSV files", "green `heavy test rows`", "Ready")
    assert [flow.index(step) for step in steps] == sorted(flow.index(step) for step in steps)
    [record] = (platform / "adr").glob("1417-*.md")
    text = record.read_text(encoding="utf-8")
    assert "a merge blocker, a red check, a conflict, and the missing rows of the heavy runs" in text
    assert "once its light checks and its verdict `heavy test rows` are green" in text


@pytest.mark.parametrize("leads", [False, True])
def test_the_rows_get_their_job_once_after_one_for_a_failed_light_check(leads: bool) -> None:
    """Review 2 of #3793: the light check of the head passed after a re-run, so no new head came, and the job for it
    swallowed the one for the rows."""
    minute = timedelta(minutes=1)
    red = facts(ci="failure", review1=clean(1), records=True, leads=leads)
    light = delivered(step(red, State()))
    order = cast(machine.Order, light.order)
    assert (order.kind, order.reason) == ("fix_checks", None)
    open_ = replace(red, ci=machine.ROWS_OPEN, rows_open=True)
    going: tuple[dict[str, Any], ...] = ({"operating": True}, {"helping": True})
    for busy in going:  # the light fix goes on: its job stays
        assert step(replace(open_, **busy), light, minute).order == order
        late = step(replace(open_, **busy), light, machine.CHECKS_WAIT + minute)
        assert cast(machine.Order, late.order).reason == machine.ROWS_OPEN
    waits = step(replace(red, ci="pending", wait=(machine.CHECKS_PENDING, None, ())), light, minute)
    assert waits.order == order
    for before in (light, waits):
        given = delivered(step(open_, before, 2 * minute))
        rows = cast(machine.Order, given.order)
        assert (rows.id != order.id, rows.kind, rows.reason, given.rounds) == (True, "fix_checks", machine.ROWS_OPEN, 2)
        assert texts.ROWS_READ in texts.text(rows, REPO, 7)
        assert step(open_, given, 3 * minute).order == rows  # once: the same verdict gives no other one


@pytest.mark.parametrize("leads", [False, True])
@pytest.mark.parametrize("ci", ["pending", "failure", "success"])
def test_a_job_for_the_rows_no_session_got_ends_with_the_green_light_checks(ci: str, leads: bool) -> None:
    """Review 2 of #4351: the job stayed queued while a light check ran again or went red, and told a session to start
    the heavy runs. It is withdrawn without a round, and comes again once the light checks are green."""
    open_ = facts(ci=machine.ROWS_OPEN, rows_open=True, review1=clean(1), records=True, leads=leads)
    queued = step(open_, State())
    assert (cast(machine.Order, queued.order).reason, queued.rounds) == (machine.ROWS_OPEN, 1)
    minute = timedelta(minutes=1)
    moved = replace(open_, ci=ci, wait=(machine.CHECKS_PENDING, None, ()) if ci == "pending" else machine.NO_WHY)
    after = step(moved, queued, minute)
    if ci == "pending":
        assert (after.step, after.order, after.wait_reason, after.rounds) == ("checks", None, machine.CHECKS_PENDING, 0)
    else:
        order = cast(machine.Order, after.order)
        assert (order.kind, order.reason, after.rounds) == (
            ("fix_checks", None, 1) if ci == "failure" else ("review_2", None, 0)
        )
    running = step(replace(moved, turn_ended=False), queued, minute)  # also while the session's turn goes on
    assert running.order is None or running.order.reason is None
    if ci == "pending":
        again = step(open_, after, 2 * minute)
        assert (cast(machine.Order, again.order).reason, again.rounds) == (machine.ROWS_OPEN, 1)


@pytest.mark.parametrize("ci", ["pending", "failure"])
def test_a_job_for_the_rows_is_not_offered_again_without_green_light_checks(ci: str) -> None:
    """Review 2 of #4351: neither a session that ended nor one that rests brings it back then."""
    open_ = facts(ci=machine.ROWS_OPEN, rows_open=True, review1=clean(1), records=True, leads=True)
    given = delivered(step(open_, State()))
    first = cast(machine.Order, given.order)
    moved = replace(open_, ci=ci, wait=(machine.CHECKS_PENDING, None, ()) if ci == "pending" else machine.NO_WHY)
    late = machine.CHECKS_WAIT + timedelta(minutes=1)
    for now, found in ((timedelta(minutes=1), replace(moved, gone=True)), (late, moved)):
        after = step(found, given, now)
        order = cast(machine.Order, after.order)
        assert order.id == first.id or order.reason is None
        assert order.delivered_at is not None or order.reason is None
    if ci == "pending":
        waits = step(moved, given, late)
        assert (waits.step, waits.wait_reason) == ("checks", machine.CHECKS_PENDING)
        again = step(replace(open_, gone=True), step(replace(moved, gone=True), given, timedelta(minutes=1)), late)
        assert cast(machine.Order, again.order).reason == machine.ROWS_OPEN
    # one offered again before is withdrawn as well, and the job that follows counts no second round
    offered = step(replace(open_, gone=True), given, timedelta(minutes=1))
    assert (cast(machine.Order, offered.order).reoffered, offered.rounds) == (1, 1)
    gone = step(moved, offered, timedelta(minutes=2))
    if ci == "pending":
        assert (gone.order, gone.rounds) == (None, 1)
        assert step(open_, gone, timedelta(minutes=3)).rounds == 1
    else:
        assert (cast(machine.Order, gone.order).reason, gone.rounds) == (None, 2)


@pytest.mark.parametrize("leads", [False, True])
def test_a_light_check_that_fails_after_the_job_for_the_rows_gets_its_own_job(leads: bool) -> None:
    """Review 2 of #4351: the job for the rows swallowed the red light check, so the session went on to the runs."""
    open_ = facts(ci=machine.ROWS_OPEN, rows_open=True, review1=clean(1), records=True, leads=leads)
    given = delivered(step(open_, State()))
    red, minute = replace(open_, ci="failure"), timedelta(minutes=1)
    assert step(replace(red, helping=True), given, minute).order == given.order  # its session still works
    after = delivered(step(red, given, minute))
    order = cast(machine.Order, after.order)
    assert (order.kind, order.reason, after.rounds) == ("fix_checks", None, 2)
    assert texts.ROWS_READ not in texts.text(order, REPO, 7)
    assert step(red, after, 2 * minute).order == order


def test_one_job_for_the_rows_and_its_deliveries_are_told_apart() -> None:
    """Review 2 of #4351: ADR-3478 says once per head, and ADR-3364 offers a job nobody works on again without an end.
    Both hold: every delivery has an ID of its own, and all of them are one job of one round."""
    open_ = facts(ci=machine.ROWS_OPEN, rows_open=True, review1=clean(1), records=True, leads=True)
    given = delivered(step(open_, State()))
    first, seen = cast(machine.Order, given.order), {cast(machine.Order, given.order).id}
    now = timedelta()
    for times in range(1, 5):
        now += machine.CHECKS_WAIT + timedelta(minutes=1)
        given = step(open_, given, now)
        order = cast(machine.Order, given.order)
        assert (order.kind, order.reason, order.head) == (first.kind, first.reason, first.head)
        assert (order.rested, given.rounds) == (times, 1)
        seen.add(order.id)
        given = replace(given, order=replace(order, delivered_at=NOW + now))
    assert len(seen) == 5
    [record] = (ROOT / "docs" / "platform" / "adr").glob("3478-*.md")
    text = record.read_text(encoding="utf-8")
    assert "gives one job `fix_checks` for it per head" in text
    assert "with a new ID and in the same round" in text


def test_the_job_for_the_rows_keeps_its_round_whenever_it_returns() -> None:
    """Review 1 of #4539: checks pending for longer than `CHECKS_WAIT` ended the step of the job, and each return of the
    rows counted a round more, until the person was asked for `rounds`."""
    open_ = facts(ci=machine.ROWS_OPEN, rows_open=True, review1=clean(1), records=True, leads=True)
    pending = replace(open_, ci="pending", wait=(machine.CHECKS_PENDING, None, ()))
    minute, now = timedelta(minutes=1), timedelta()
    given = delivered(step(open_, State()))
    for _ in range(machine.ROUNDS + 1):
        now += machine.CHECKS_WAIT + minute
        waits = step(pending, State.of(json.loads(json.dumps(given.json(NOW)))), now)
        assert waits.step == "checks"
        now += minute
        queued = step(open_, waits, now)
        order = cast(machine.Order, queued.order)
        assert (order.kind, order.reason, order.delivered_at, queued.rounds) == (
            "fix_checks", machine.ROWS_OPEN, None, 1,
        )  # fmt: skip
        withdrawn = step(pending, queued, now)  # before a session got it this time: the round stays counted
        assert (withdrawn.order, withdrawn.rounds) == (None, 1)
        assert step(open_, withdrawn, now).rounds == 1
        given = replace(queued, order=replace(order, delivered_at=NOW + now))
    red = step(replace(open_, ci="failure"), given, now)
    assert (cast(machine.Order, red.order).reason, red.rounds) == (None, 2)  # another cause counts its own
    back = step(open_, replace(red, order=replace(cast(machine.Order, red.order), delivered_at=NOW + now)), now)
    assert (cast(machine.Order, back.order).reason, back.rounds) == (machine.ROWS_OPEN, 2)
    assert not step(replace(open_, head="d" * 40), back, now).rows_got  # a new head starts anew


FAILED_READ: machine.Why = ("read_failed", "http_502", (("read_status", 502),))


@pytest.mark.parametrize("leads", [False, True])
def test_stale_facts_keep_the_waiting_job_for_the_rows_with_its_times(leads: bool) -> None:
    """Review 1 of #4539: each push to the base branch makes the facts stale, and each time the job came back as a new
    one: the hour of ADR-3370 and the growing waits between two starts and two hints began again."""
    open_ = facts(ci=machine.ROWS_OPEN, rows_open=True, review1=clean(1), records=True, leads=leads)
    stale = replace(open_, ci="pending", rows_open=False, checks_stale=True, mergeable="unknown", wait=FAILED_READ)
    first = step(open_, State())
    woken = replace(
        cast(machine.Order, first.order),
        woken=UUID(int=9),
        starts=2,
        able_since=NOW,
        able_seen=NOW + timedelta(hours=1),
    )
    queued = replace(first, order=woken)
    minute = timedelta(minutes=1)
    for later in (minute, 20 * minute, 50 * minute, 110 * minute):
        hidden = step(stale, State.of(json.loads(json.dumps(queued.json(NOW)))), later)
        assert machine.hidden(stale, hidden)
        named = (hidden.wait_reason, hidden.wait_code, hidden.wait_read, hidden.wait_until)
        assert named == (*FAILED_READ, NOW + later + machine.CHECKS_WAIT)
        assert (hidden.step, hidden.rounds) == (first.step, 1)
        queued = step(open_, hidden, later + minute)
        order = cast(machine.Order, queued.order)
        assert not machine.hidden(open_, queued)
        assert (queued.hidden_since, queued.wait_reason, queued.wait_until) == (None, None, None)
        assert replace(order, overdue=False, told=0) == woken  # its ID, its time and what `store.wake` keeps on it
        assert order == machine.retold(order, NOW + later + minute)
        assert machine.start_wait(order) == machine.growing(3)
    assert (order.overdue, order.told) == (True, 2)  # the hints went on: after 15, 45 and 105 minutes
    fresh = step(replace(stale, checks_stale=False), queued, 120 * minute)
    assert (fresh.order, fresh.step, fresh.rounds) == (None, "checks", 0)  # a light check that runs again does end it


@pytest.mark.parametrize("leads", [False, True])
def test_a_job_facts_nobody_can_read_hide_ends_as_a_wait_for_the_checks(leads: bool) -> None:
    """Review 1 of #4577: a hidden job had no end and no reason. The head waits as long as in the step `checks`, counted
    from the first pass that saw the job hidden, and then gets the same job `ask`."""
    open_ = facts(ci=machine.ROWS_OPEN, rows_open=True, review1=clean(1), records=True, leads=leads)
    stale = replace(open_, ci="pending", rows_open=False, checks_stale=True, wait=FAILED_READ)
    minute, second = timedelta(minutes=1), timedelta(seconds=1)
    first = step(open_, State())
    queued = step(stale, first, minute)
    end = minute + machine.CHECKS_WAIT
    kept = step(stale, queued, end)
    assert (cast(machine.Order, kept.order).id, kept.hidden_since) == (
        cast(machine.Order, first.order).id,
        NOW + minute,
    )
    assert (kept.wait_reason, kept.wait_until) == ("read_failed", NOW + end)
    busy = step(replace(stale, turn_ended=False), kept, end)
    assert busy.wait_reason == "read_failed"  # an open turn does not take the place of the reason
    late = step(replace(stale, turn_ended=False), kept, end + second)  # after the end it takes the job, not the wait
    assert (late.step, late.order, late.since, late.hidden_since) == ("checks", None, NOW + minute, None)
    assert late.wait_reason == machine.TURN_OPEN
    rests = cast(machine.Order, step(stale, late, end + 2 * second).order)
    assert (rests.kind, rests.reason) == ("ask", machine.CHECKS_REASON)  # with the end of the turn, not 6 hours later
    over = step(stale, kept, end + second)
    asked = cast(machine.Order, over.order)
    assert (over.step, asked.kind, asked.reason) == ("asked", "ask", machine.CHECKS_REASON)
    assert (over.hidden_since, over.wait_reason, over.wait_until, over.rounds) == (None, None, None, 0)
    if leads:  # its cause is over with the first readable facts
        again = step(open_, over, end + minute)
        assert (cast(machine.Order, again.order).reason, again.rounds) == (machine.ROWS_OPEN, 1)
    fresh = step(open_, queued, 5 * minute)  # a fresh pass between two stale ones starts the wait again
    anew = step(stale, fresh, 10 * minute)
    assert anew.hidden_since == NOW + 10 * minute
    # and what ends the job otherwise ends the wait with it
    got = delivered(anew)
    assert step(stale, got, 11 * minute).hidden_since is None
    assert step(replace(stale, open=False), anew, 11 * minute).hidden_since is None
    assert step(replace(stale, head="d" * 40), anew, 11 * minute).hidden_since is None


@pytest.mark.parametrize("leads", [False, True])
def test_the_job_for_the_rows_ends_the_wait_of_a_fork_s_head(leads: bool) -> None:
    """Review 1 of #4577: a pass saw the light checks of a fork's head only once they were green, so the state kept the
    wait without an end, and facts nobody could read after that held the head for good, without the job `ask`."""
    fork = _on_a_fork(records=True, leads=leads)
    named = step(fork, State())
    assert (named.wait_reason, named.fork_wait) == ("fork_head", True)
    minute, second = timedelta(minutes=1), timedelta(seconds=1)
    open_ = replace(fork, ci=machine.ROWS_OPEN, rows_open=True, wait=machine.NO_WHY)
    first = step(open_, named, minute)
    assert (cast(machine.Order, first.order).reason, first.fork_wait) == (machine.ROWS_OPEN, False)
    stale = replace(open_, ci="pending", rows_open=False, checks_stale=True, wait=FAILED_READ)
    queued = step(stale, first, 2 * minute)
    end = 2 * minute + machine.CHECKS_WAIT
    assert queued.wait_until == NOW + end
    assert step(stale, queued, end).waiting
    asked = cast(machine.Order, step(stale, queued, end + second).order)
    assert (asked.kind, asked.reason) == ("ask", machine.CHECKS_REASON)
    # another job proves no run of every light workflow: one of them may still have none
    red = step(replace(fork, ci="failure"), named, minute)
    assert (cast(machine.Order, red.order).kind, red.fork_wait) == ("fix_checks", True)


def test_stale_facts_offer_no_delivered_job_for_the_rows_again() -> None:
    """Only a job no session got yet is kept as it is: one whose session is gone waits for fresh facts (ADR-3478)."""
    open_ = facts(ci=machine.ROWS_OPEN, rows_open=True, review1=clean(1), records=True, leads=True)
    stale = replace(open_, ci="pending", rows_open=False, checks_stale=True, gone=True)
    given = delivered(step(open_, State()))
    assert not machine.hidden(stale, given)
    assert step(stale, given, timedelta(minutes=20)).order == given.order
    again = step(replace(open_, gone=True), given, timedelta(minutes=20))
    assert cast(machine.Order, again.order).id != cast(machine.Order, given.order).id


def test_a_write_given_back_after_the_job_for_the_rows_counts_no_second_round() -> None:
    """Review 1 of #4539: the job `write_back` takes the place of a job for the rows a session got, and the state forgot
    that one, so its return counted a round more."""
    open_ = facts(ci=machine.ROWS_OPEN, rows_open=True, review1=clean(1), hub_writes=True)
    given = delivered(step(open_, State()))
    assert (cast(machine.Order, given.order).reason, given.rounds) == (machine.ROWS_OPEN, 1)
    refused = machine.Write(UUID(int=3), machine.CLOSING_COMMENT, HEAD, NOW, claimed_at=NOW, outcome="refused:http_403")
    waits = replace(given, step="checks", writes=(refused,))
    pending = replace(open_, ci="pending", wait=(machine.CHECKS_PENDING, None, ()))
    minute = timedelta(minutes=1)
    back = step(pending, waits, minute)
    order = cast(machine.Order, back.order)
    assert (order.kind, back.rows_got) == (machine.WRITE_BACK, True)
    handed = replace(back, order=replace(order, delivered_at=NOW + minute, session_id=UUID(int=7)))
    again = step(open_, handed, 2 * minute)
    assert (cast(machine.Order, again.order).reason, again.rounds) == (machine.ROWS_OPEN, 1)


def test_a_job_for_the_rows_after_the_result_of_review_1_ends_no_review() -> None:
    """Review 1 of #4351: the light check failed while Review 1 ran, so its job ended that review. Review 1 got its
    result all the same, and the job for the rows still told the session to end it and that a new one follows."""
    red = facts(ci="failure", records=True, leads=True, light=("platform-pr-check.yml",))
    given = delivered(step(red, State()))
    order = cast(machine.Order, given.order)
    assert (order.kind, order.run) == ("fix_checks", 1)
    minute = timedelta(minutes=1)
    for ci in (machine.ROWS_OPEN, "failure"):
        after = step(replace(red, ci=ci, review1=clean(1), notice=ci == "failure"), given, minute)
        found = cast(machine.Order, after.order)
        assert (found.id != order.id, found.kind, found.run) == (True, "fix_checks", None), ci
        assert texts.STOP_REVIEW not in texts.text(found, REPO, 7)


def test_review_2_waits_for_the_light_checks() -> None:
    """ADR-3478: no Review 2 while the light checks run, have not started or cannot be read; a red one is fixed first
    and a green one brings Review 2; the wait ends with the question after `CHECKS_WAIT`."""
    for more in (
        {"records": True},
        {"light_ran": True},
        {"labels": ("ci",)},
        {"draft": False},
        {"leads": True, "records": True},
    ):
        for reason in (machine.CHECKS_PENDING, machine.LIGHT_MISSING, "read_throttled"):
            running = facts(ci="pending", wait=(reason, None, ()), review1=clean(1), **more)
            waits = step(running, State())
            assert (waits.step, waits.order, waits.wait_reason) == ("checks", None, reason), more
            # an invalid Review 2 of the head is given again only then, too
            again = step(replace(running, review2=Review(machine.INVALID, 102, NOW)), State())
            assert (again.step, again.order) == ("checks", None)
            green = step(replace(running, ci="success", wait=machine.NO_WHY), waits, timedelta(minutes=9))
            assert cast(machine.Order, green.order).kind == "review_2"
            red = step(replace(running, ci="failure", wait=machine.NO_WHY), waits, timedelta(minutes=9))
            assert cast(machine.Order, red.order).kind == "fix_checks"
            late = step(running, waits, machine.CHECKS_WAIT + timedelta(minutes=1))
            assert cast(machine.Order, late.order).reason == machine.CHECKS_REASON


def test_the_question_after_a_late_check_ends_with_open_rows() -> None:
    """The hub asked for checks that did not end in `CHECKS_WAIT`; they end later with only the rows of the heavy runs
    open, so the job for those runs follows instead of the question staying."""
    running = facts(ci="pending", wait=(machine.CHECKS_PENDING, None, ()), review1=clean(1), records=True, leads=True)
    waits = step(running, State())
    asked = delivered(step(running, waits, machine.CHECKS_WAIT + timedelta(minutes=1)))
    assert asked.order is not None
    assert (asked.step, asked.order.reason) == ("asked", machine.CHECKS_REASON)
    late = machine.CHECKS_WAIT + timedelta(minutes=9)
    done = step(replace(running, ci=machine.ROWS_OPEN, rows_open=True, wait=machine.NO_WHY), asked, late)
    assert (done.step, cast(machine.Order, done.order).kind) == ("fixing", "fix_checks")


@pytest.mark.parametrize("leads", [False, True])
@pytest.mark.parametrize("red", [machine.ROWS_OPEN, "failure"])
def test_a_red_check_that_is_pending_for_a_while_gives_no_second_job(red: str, leads: bool) -> None:
    """The session has the job; its heavy runs show at the head, or a read fails, and the same state comes again."""
    found = facts(ci=red, rows_open=red == machine.ROWS_OPEN, review1=clean(1), records=True, leads=leads)
    given = delivered(step(found, State()))
    assert (cast(machine.Order, given.order).kind, given.rounds) == ("fix_checks", 1)
    busy = replace(found, helping=True, operating=True)
    pending = replace(busy, ci="pending", wait=(machine.CHECKS_PENDING, None, ()))
    waits = step(pending, given, timedelta(minutes=5))
    assert (waits.step, waits.order, waits.wait_reason) == ("fixing", given.order, machine.CHECKS_PENDING)
    again = step(busy, waits, timedelta(minutes=9))
    assert (again.step, again.order, again.rounds) == ("fixing", given.order, 1)
    # once every check is green the head goes on, and after the limit the wait for the push goes on as before
    green = step(replace(found, ci="success", rows_open=False), waits, timedelta(minutes=9))
    assert cast(machine.Order, green.order).kind == "review_2"
    ended = step(replace(pending, helping=False, operating=False), waits, machine.CHECKS_WAIT + timedelta(hours=1))
    if leads and red == machine.ROWS_OPEN:  # the job for the rows never comes again without green light checks
        assert (ended.step, ended.wait_reason, ended.rounds) == ("checks", machine.CHECKS_PENDING, 1)
        return
    order = cast(machine.Order, ended.order)
    assert (order.kind, ended.rounds) == ("fix_checks" if leads else "ask", 1)


def test_the_job_names_the_refused_rows_and_a_later_one_gives_a_new_job_at_once() -> None:
    """ADR-3374 point 6 (#3801): no check on GitHub names such a row. Red before: the job named none, and a row refused
    after the job of the head gave no other one."""
    own, late = ("hub/tasks", "ignore_own_task"), ("web", "ignore_task_closed")
    found = facts(ci="failure", review1=clean(1), records=True, leads=True, refused=(own,))
    given = delivered(step(found, State()))
    order = cast(machine.Order, given.order)
    assert (order.kind, order.refused, given.rounds) == ("fix_checks", (own,), 1)
    assert machine.Order.of(json.loads(json.dumps(order.json()))) == order
    assert ignores.told([own]).rstrip() in texts.text(order, "DFXswiss/agent", 7)
    minute = timedelta(minutes=1)
    assert step(found, given, minute).order == order
    assert step(replace(found, refused=()), given, minute).order == order  # repaired: nothing new to do
    again = delivered(step(replace(found, refused=(own, late)), given, minute))
    renewed = cast(machine.Order, again.order)
    assert (renewed.id != order.id, renewed.refused, again.rounds) == (True, (own, late), 2)
    reason = (own[0], "ignore_unnamed")
    third = step(replace(found, refused=(reason, late)), again, 2 * minute)
    assert cast(machine.Order, third.order).refused == (reason, late)
    assert "refused" not in replace(order, refused=()).json()


def test_the_job_names_a_failed_database_change_notice_and_one_failing_later_gives_a_new_job() -> None:
    """ADR-3826, amendment of 2026-12-28: the step that puts the line into the text follows the failed judgement of the
    head (`Facts.notice` from the kept facts), never the name of the repository; a judgement that fails only after the
    job of the head gives a new job at once, one that stays failed gives none."""
    repo = "DFXswiss/Backend"
    red = facts(repo=repo, ci="failure", review1=clean(1), records=True, leads=True)
    plain = delivered(step(red, State()))
    order = cast(machine.Order, plain.order)
    assert (order.kind, order.notice) == ("fix_checks", False)
    assert texts.NOTICE_STEP not in texts.text(order, repo, 7)
    assert "notice" not in order.json()
    minute = timedelta(minutes=1)
    noticed = delivered(step(replace(red, notice=True), plain, minute))
    renewed = cast(machine.Order, noticed.order)
    assert (renewed.id != order.id, renewed.notice, noticed.rounds) == (True, True, 2)
    assert machine.Order.of(json.loads(json.dumps(renewed.json()))) == renewed
    prompt = texts.text(renewed, repo, 7)
    assert prompt.index(texts.ROWS_STEP) < prompt.index(texts.NOTICE_STEP)
    assert step(replace(red, notice=True), noticed, 2 * minute).order == renewed  # still failed: nothing new
    assert texts.NOTICE_STEP in texts.text(renewed, "DFXswiss/app", 7)  # the job, not the repository, names it


def test_a_review_2_that_has_its_job_keeps_it_while_a_light_check_runs_again() -> None:
    green = facts(ci="success", records=True, review1=clean(1))
    given = delivered(step(green, State()))
    assert given.step == "review_2"
    again = step(replace(green, ci="pending", wait=(machine.CHECKS_PENDING, None, ())), given, timedelta(minutes=5))
    assert (again.step, again.order) == ("review_2", given.order)


def test_a_head_whose_light_checks_nothing_would_end_gets_its_review_2() -> None:
    """A fork's head of which at least one required light workflow has no run yet, checks held without a red or running
    one, and, by review comments, the draft that gets its label `ci` with the job `review_2`; held checks with open rows
    wait."""
    pending = facts(ci="pending", review1=clean(1), wait=(machine.LIGHT_MISSING, None, ()))
    fork = replace(pending, records=True, wait=(machine.FORK_HEAD, None, ()))
    held = replace(pending, records=True, wait=(machine.CHECKS_HELD, None, ()))
    for found in (pending, fork, held):
        assert cast(machine.Order, step(found, State()).order).kind == "review_2"
    waits = step(replace(held, rows_open=True), State())
    assert (waits.step, waits.order, waits.wait_reason) == ("checks", None, machine.CHECKS_HELD)


def test_no_review_2_is_ordered_in_a_running_turn_before_green_light_checks() -> None:
    turn = facts(leads=True, records=True, turn_ended=False, review1=clean(1), ci="pending")
    turn = replace(turn, wait=(machine.CHECKS_PENDING, None, ()))
    begun = State(step="review_1", repo=REPO, number=7, head=HEAD, since=NOW)
    waits = step(turn, begun)
    assert (waits.step, waits.order) == ("review_1", None)
    assert cast(machine.Order, step(replace(turn, ci="success"), begun).order).kind == "review_2"
