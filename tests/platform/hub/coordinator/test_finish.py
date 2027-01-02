"""U-HUB-coordinator: what holds a finished pull request (ADR-3371; `agent_hub.coordinator.machine`, "A finished pull
request", `agent_hub.coordinator.finish`, `agent_hub.automerge.conditions.holding`), and the time of its statements
(ADR-1191; marked `timing`)."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, replace
from datetime import timedelta
from typing import Any, cast
from uuid import UUID

import psycopg
import pytest
from psycopg.types.json import Jsonb

from agent_hub.automerge import conditions
from agent_hub.coordinator import finish, machine, texts
from agent_hub.coordinator.machine import Facts, State
from agent_hub.db.pool import transaction
from tests.platform.hub.automerge import test_conditions as held
from tests.platform.hub.conftest import HubDatabase
from tests.platform.hub.coordinator import test_finished as rows
from tests.platform.hub.coordinator.test_coordinator import NUMBER, REPO
from tests.platform.hub.coordinator.test_coordinator_timing import LINKS, _timed
from tests.platform.hub.coordinator.test_leads_machine import led, order_of
from tests.platform.hub.coordinator.test_machine import HEAD, NOW, OTHER, clean, delivered, step
from tests.platform.hub.measured import measured as measured_work
from tests.platform.hub.operations.support import Ops
from tests.platform.hub.quiet import quiet

MINUTE = timedelta(minutes=1)
HOUR = machine.HUB_WAIT
DONE = State(step="done", repo=REPO, number=7, head=HEAD, since=NOW, closed_head=True)


pytestmark = pytest.mark.usefixtures("leads")


hands_over = rows.hands_over


def ended(hold: str | None = None, **changes: object) -> Facts:
    """A finished head the hub leads, held by `hold`."""
    given = {"review1": clean(1), "review2": clean(2), "ci": "success", "helpers_read": True, "hold_read": True}
    stand = (11,) if hold == machine.CHANGES_REQUESTED else ()
    return led(**{**given, "hold": hold, "requests": stand, **changes})


@pytest.mark.parametrize("hold", machine.JOB_HOLDS)
def test_a_hold_a_session_can_remove_is_a_job_at_once(hold: str) -> None:
    asked = step(ended(hold), DONE)
    order = order_of(asked)
    assert (asked.step, order.kind, order.reason, order.leads) == ("asked", "ask", hold, True)
    assert State.of(asked.json(NOW)) == asked
    # it comes again while nobody works on it, and ends as soon as the hold is gone, without a new head
    given = delivered(asked)
    assert order_of(step(ended(hold), given, 16 * MINUTE)).rested == 1
    over = step(ended(), given, MINUTE)
    assert (over.step, over.wait_reason, over.hub_since) == ("done", "ready_pending", NOW + MINUTE)
    # facts the hub does not have name no end, and a red check is the head's next job
    assert step(ended(hold_read=False), given, MINUTE).order == given.order
    for red in ("failure", machine.ROWS_OPEN):
        assert order_of(step(ended(hold, ci=red), given, MINUTE)).kind == "fix_checks"
    assert order_of(step(ended(hold, mergeable="conflict"), given, MINUTE)).kind == "conflict"
    # a review of the same head that finds a defect now is the next job as well
    found = ended(hold, review2=replace(clean(2), result=machine.DEFECTS))
    assert order_of(step(found, given, MINUTE)).kind == "fix_review"


@pytest.mark.parametrize("hold", machine.JOB_HOLDS)
def test_a_job_no_session_got_yet_is_withdrawn_with_its_cause(hold: str) -> None:
    """Review 2 of #3371. Red before: the job was told again and again after the hold was gone."""
    asked = step(ended(hold), DONE)
    assert step(ended(hold), asked, MINUTE).order == asked.order
    assert step(ended(hold_read=False, requests=None), asked, MINUTE).order == asked.order
    over = step(ended(), asked, 20 * MINUTE)
    assert (over.step, over.order, over.wait_reason, over.changes) == ("done", None, "ready_pending", ())
    # while the session's turn runs nothing is decided in its place, and then the head goes on
    turn = step(ended(turn_ended=False), asked, MINUTE)
    assert (turn.order, turn.wait_reason) == (None, "turn_open")
    assert step(ended(), turn, 2 * MINUTE).wait_reason == "ready_pending"
    for red in ("failure", machine.ROWS_OPEN):
        assert order_of(step(ended(hold, ci=red), asked, MINUTE)).kind == "fix_checks"


def test_an_undelivered_job_for_checks_that_ended_is_withdrawn() -> None:
    order = replace(order_of(step(ended("pr_text"), DONE)), reason=machine.CHECKS_REASON)
    waiting = replace(DONE, step="asked", order=order)
    assert step(ended(ci="pending"), waiting, MINUTE).order == order
    assert step(ended(), waiting, MINUTE).order is None


@pytest.mark.parametrize("hold", sorted(machine.PERSON_HOLDS))
def test_a_hold_of_a_person_is_a_wait_of_its_own(hold: str) -> None:
    waiting = step(ended(hold), DONE)
    assert (waiting.step, waiting.order, waiting.wait_reason) == ("done", None, "person_merge")
    assert step(ended(hold), waiting, 10 * HOUR).order is None
    # the person's step is done: the hub's own hour starts then
    freed = step(ended(), waiting, 10 * HOUR)
    assert (freed.wait_reason, freed.hub_since) == ("ready_pending", NOW + 10 * HOUR)


def test_the_hub_has_an_hour_for_its_own_step() -> None:
    waiting = step(ended(draft=False), DONE)
    assert (waiting.wait_reason, waiting.hub_since) == ("merge_pending", NOW)
    assert State.of(waiting.json(NOW)) == waiting
    assert step(ended(), waiting, HOUR).order is None
    late = step(ended(), waiting, HOUR + MINUTE)
    assert (order_of(late).kind, order_of(late).reason, late.hub_since) == ("ask", "not_merged", None)
    # the checks a Ready started count: not while one runs, and from the end of the newest one
    assert step(ended(checking=True), waiting, HOUR + MINUTE).order is None
    checked = ended(checked_at=NOW + 30 * MINUTE)
    assert step(checked, waiting, HOUR + 30 * MINUTE).order is None
    assert order_of(step(checked, waiting, HOUR + 31 * MINUTE)).reason == "not_merged"
    # the job comes again without an end, and is over when something else holds the pull request now
    again = step(ended(), delivered(late), HOUR + 20 * MINUTE)
    assert (order_of(again).reason, order_of(again).rested) == ("not_merged", 1)
    assert step(ended("not_admin"), delivered(late), HOUR + 2 * MINUTE).wait_reason == "person_merge"


def test_an_earlier_pull_request_is_waited_for() -> None:
    waiting = step(ended("earlier_open"), DONE)
    assert (waiting.order, waiting.wait_reason) == (None, "earlier_open")
    assert step(ended(), waiting, HOUR).hub_since == NOW + HOUR


def test_a_finished_head_without_a_change_waits_for_the_change() -> None:
    """Neither Ready nor the merge comes for it, so no job asks why (#4190, #4195)."""
    waiting = step(ended("no_change_yet"), DONE)
    assert (waiting.order, waiting.wait_reason, waiting.hub_since) == (None, "no_change_yet", None)
    assert step(ended("no_change_yet"), waiting, 10 * HOUR).order is None


def test_the_quiet_time_of_a_link_comes_before_the_hubs_hour() -> None:
    """A new head would start the quiet time again, so no job comes for it."""
    waiting = step(ended(machine.QUIET_TIME, draft=False), DONE)
    assert (waiting.order, waiting.wait_reason, waiting.hub_since) == (None, "merge_pending", None)
    assert step(ended(machine.QUIET_TIME, draft=False), waiting, 10 * HOUR).order is None
    over = step(ended(draft=False), waiting, 10 * HOUR)
    assert (over.order, over.hub_since) == (None, NOW + 10 * HOUR)


def test_a_request_for_changes_is_ordered_once() -> None:
    """Only its reviewer takes it back: a new head that makes the changes is still held, and gets no second job."""
    hold = machine.CHANGES_REQUESTED
    asked = step(ended(hold), DONE)
    assert (order_of(asked).reason, order_of(asked).requests) == (hold, (11,))
    new = ended(hold, head=OTHER, review1=None, review2=None, ci="none")
    pushed = step(new, delivered(asked), 10 * MINUTE)
    assert (pushed.head, pushed.changes) == (OTHER, (11,))
    assert step(new, asked, 10 * MINUTE).changes == ()  # no session got it: the new head is asked for it again
    done = replace(DONE, head=OTHER, changes=(11,))
    assert State.of(done.json(NOW)) == done
    waiting = step(ended(hold, head=OTHER), done, HOUR)
    assert (waiting.order, waiting.wait_reason, waiting.changes) == (None, "person_merge", (11,))
    # taken back and requested again: a job of its own; another pull request of the task never asked
    freed = step(ended(head=OTHER), waiting, HOUR)
    assert (freed.wait_reason, freed.changes) == ("ready_pending", ())
    assert order_of(step(ended(hold, head=OTHER), freed, HOUR + MINUTE)).reason == hold
    assert step(ended(hold, number=8, review1=None), done).changes == ()


def test_each_request_for_changes_gets_its_own_job() -> None:
    """Review 2 of #3371. Red before: a second reviewer's request beside the first one was a person's step at once."""
    hold = machine.CHANGES_REQUESTED
    done = replace(DONE, changes=(11,))
    second = step(ended(hold, requests=(11, 12)), done, HOUR)
    assert (order_of(second).reason, order_of(second).requests) == (hold, (12,))
    both = step(ended(hold, requests=(11, 12)), delivered(second), HOUR + MINUTE)
    assert both.changes == (11, 12)
    # one that comes while the job of the first one is still out
    first = delivered(step(ended(hold), DONE))
    beside = step(ended(hold, requests=(11, 12)), first, MINUTE)
    assert (order_of(beside).requests, beside.changes) == ((12,), (11,))
    # the first one taken back leaves the second one handled
    assert step(ended(hold, requests=(12,)), replace(DONE, changes=(11, 12)), HOUR).changes == (12,)


def test_reviews_nobody_could_read_change_no_request() -> None:
    """Review 2 of #3371: a failed read is neither a request nor its end."""
    first = delivered(step(ended(machine.CHANGES_REQUESTED), DONE))
    assert step(ended(requests=None), first, MINUTE).order == first.order
    waiting = step(ended(requests=None), replace(DONE, changes=(11,)))
    assert (waiting.order, waiting.wait_reason, waiting.changes) == (None, "ready_pending", (11,))


def test_a_state_of_before_the_requests_had_their_ids_orders_nothing_twice() -> None:
    stored = State.of({**DONE.json(NOW), "changes_asked": True})
    assert stored.changes == (machine.UNNAMED,)
    unnamed = ended(machine.CHANGES_REQUESTED, requests=(machine.UNNAMED,))
    assert step(unnamed, stored, HOUR).wait_reason == "person_merge"
    # the first facts that name the request name the one a session got, so it gets no second job
    named = step(ended(machine.CHANGES_REQUESTED), stored, HOUR)
    assert (named.order, named.wait_reason, named.changes) == (None, "person_merge", (11,))


def test_a_job_of_before_the_ids_that_no_session_got_is_not_booked() -> None:
    """Review 2 of #3652. Red before: a new head dropped the job and kept its request as one a session had got."""
    asked = step(ended(machine.CHANGES_REQUESTED), DONE)
    old = {**asked.json(NOW), "changes_asked": True}
    old["order"] = {name: value for name, value in old["order"].items() if name != "requests"}
    stored = State.of(old)
    assert (stored.changes, order_of(stored).requests) == ((), (machine.UNNAMED,))
    new = ended(machine.CHANGES_REQUESTED, head=OTHER, review1=None, review2=None, ci="none")
    assert step(new, stored, MINUTE).changes == ()
    # the same job once a session got it, also when it was offered again since
    taken = step(ended(machine.CHANGES_REQUESTED), delivered(stored), MINUTE)
    assert (taken.changes, order_of(taken).requests) == ((11,), (11,))
    for again in ({"rested": 1}, {"reoffered": 1}):
        assert State.of({**old, "order": {**old["order"], **again}}).changes == (machine.UNNAMED,)


def test_a_request_without_an_id_is_ordered_again_once_it_was_gone() -> None:
    """Review 2 of #3652. Red before: the job the finished head still held booked the request again in every pass."""
    unnamed = ended(machine.CHANGES_REQUESTED, requests=(machine.UNNAMED,))
    first = delivered(step(unnamed, DONE))
    freed = step(ended(), first, MINUTE)
    assert (freed.wait_reason, freed.changes) == ("ready_pending", ())
    again = step(unnamed, freed, 2 * MINUTE)
    assert (order_of(again).reason, order_of(again).delivered_at) == (machine.CHANGES_REQUESTED, None)


def test_a_second_request_beside_one_without_an_id_gets_its_own_job() -> None:
    """Review 2 of #3673. Red before: the first facts with IDs took every request that stood for the ordered one."""
    hold = machine.CHANGES_REQUESTED
    two = ended(hold, requests=(11, 12))
    unnamed = step(ended(hold, requests=(machine.UNNAMED,)), DONE)
    for state in (replace(DONE, changes=(machine.UNNAMED,)), delivered(unnamed)):
        second = step(two, state, MINUTE)
        assert (second.changes, order_of(second).requests, order_of(second).delivered_at) == ((11,), (12,), None)
    # a job no session got yet comes for both
    both = step(two, unnamed, MINUTE)
    assert (order_of(both).id, order_of(both).requests, both.changes) == (order_of(unnamed).id, (11, 12), ())
    # and so does one of before the IDs that a session got: the older request is its own
    old = {**delivered(unnamed).json(NOW), "changes_asked": True}
    old["order"] = {name: value for name, value in old["order"].items() if name != "requests"}
    old.pop("changes", None)
    assert order_of(State.of(old)).requests == (machine.UNNAMED,)
    assert order_of(step(two, State.of(old), MINUTE)).requests == (12,)


@pytest.mark.parametrize("changes", [[machine.UNNAMED], [11]])
def test_a_job_of_before_the_ids_stored_again_since_keeps_its_request(changes: list[int]) -> None:
    """Review 1 of #3677: the code of #3652 stored such a state without `changes_asked`, its job still without the
    requests. Red without the repair: the job counted as taken back and the head ended at the person."""
    hold = ended(machine.CHANGES_REQUESTED)
    asked = step(hold, DONE)
    for state, booked in ((asked, ()), (delivered(asked), (11,))):
        old = {**state.json(NOW), "changes": changes}
        old["order"] = {name: value for name, value in old["order"].items() if name != "requests"}
        kept = step(hold, State.of(old), MINUTE)
        assert (kept.step, order_of(kept).id) == ("asked", order_of(asked).id)
        assert (order_of(kept).requests, kept.changes) == ((11,), booked)
        # ordered again since, a session got it before
        again = State.of({**old, "order": {**old["order"], "delivered_at": None, "rested": 1}})
        assert step(hold, again, MINUTE).changes == (11,)


def test_a_request_taken_back_while_the_turn_runs_is_forgotten() -> None:
    """Review 2 of #3673. Red before: nothing is decided while the turn runs, so the marker stayed and the next request
    without an ID was a person's step at once."""
    unnamed = ended(machine.CHANGES_REQUESTED, requests=(machine.UNNAMED,))
    given = delivered(step(unnamed, DONE))
    for state in (replace(DONE, changes=(machine.UNNAMED,)), given):
        unread = step(ended(turn_ended=False, hold_read=False, requests=None), state, MINUTE)
        assert unread.changes == (machine.UNNAMED,)  # reviews nobody could read take nothing back
        gone = State.of(step(ended(turn_ended=False), state, MINUTE).json(NOW))
        assert gone.changes == ()
        again = step(unnamed, gone, 2 * MINUTE)
        assert (order_of(again).reason, order_of(again).delivered_at) == (machine.CHANGES_REQUESTED, None)
        assert order_of(again).id != order_of(given).id


@pytest.mark.parametrize("unread", [{"hold_read": False, "requests": None}, {"requests": None}])
def test_a_job_that_lost_its_request_during_the_turn_ends_without_another_read(unread: dict[str, Any]) -> None:
    """Review 2 of #3677. Red before: the job was empty by then, but it stayed until the reviews could be read again."""
    given = delivered(step(ended(machine.CHANGES_REQUESTED), DONE))
    gone = State.of(step(ended(turn_ended=False), given, MINUTE).json(NOW))
    assert (gone.step, order_of(gone).requests) == ("asked", ())
    over = step(ended(**unread), gone, 2 * MINUTE)
    assert (over.step, over.waiting, over.wait_reason, over.changes) == ("done", False, "ready_pending", ())
    # one whose request nobody took back stays while the reviews cannot be read
    kept = step(ended(**unread), given, 2 * MINUTE)
    assert (kept.step, order_of(kept).id, order_of(kept).requests) == ("asked", order_of(given).id, (11,))


def test_a_job_whose_own_request_was_taken_back_ends_beside_a_handled_one() -> None:
    """Review 2 of #3652. Red before: the handled request still held the merge, so the job for the other one stayed."""
    hold = machine.CHANGES_REQUESTED
    asked = step(ended(hold, requests=(11, 12)), replace(DONE, changes=(11,)), HOUR)
    assert order_of(asked).requests == (12,)
    for state in (asked, delivered(asked)):
        over = step(ended(hold), state, HOUR + MINUTE)
        assert (over.step, over.waiting, over.wait_reason, over.changes) == ("done", False, "person_merge", (11,))
    # of two, the one that still stands keeps the job
    both = step(ended(hold, requests=(12, 13)), DONE)
    left = step(ended(hold, requests=(13,)), both, MINUTE)
    assert (order_of(left).id, order_of(left).requests) == (order_of(both).id, (13,))


@pytest.mark.parametrize(
    ("kept", "requests"),
    [
        ({"changes_requested": False}, ()),
        ({"changes_requested": True}, (machine.UNNAMED,)),
        ({"changes_requested": True, "changes_by": [11, 12]}, (11, 12)),
        ({"changes_requested": True, "changes_unread": True}, None),
    ],
)
def test_the_facts_name_the_requests_that_stand(kept: dict[str, Any], requests: tuple[int, ...] | None) -> None:
    assert finish.requests_of(kept) == requests


def test_an_unanswered_request_for_changes_ends_at_the_person() -> None:
    hold = machine.CHANGES_REQUESTED
    state, at = delivered(step(ended(hold), DONE)), timedelta()
    for number in range(1, machine.REOFFERS + 1):
        at += 3 * HOUR
        state = step(ended(hold), state, at)
        assert order_of(state).rested == number
        state = replace(state, order=replace(order_of(state), delivered_at=NOW + at))
    waiting = step(ended(hold), state, at + 3 * HOUR)
    assert (waiting.step, waiting.waiting, waiting.wait_reason) == ("done", False, "person_merge")


def test_without_the_switch_a_finished_head_waits_as_before() -> None:
    assert step(replace(ended("pr_text"), leads=False), DONE, 10 * HOUR).order is None


def test_a_hold_the_hub_cannot_read_has_the_same_hour() -> None:
    """ADR-3398. Red on the old state: `ready_pending` without an end while the facts lacked a field."""
    waiting = step(ended(hold_read=False), DONE)
    assert (waiting.order, waiting.wait_reason) == (None, "ready_pending")
    assert step(ended(hold_read=False), waiting, HOUR).order is None
    assert order_of(step(ended(hold_read=False), waiting, HOUR + MINUTE)).reason == "not_merged"


def test_a_check_run_that_never_ends_holds_the_hour_no_longer_than_the_checks() -> None:
    """ADR-3398. Red on the old state: a run GitHub never ends held the finished head for ever."""
    running = ended(checking=True)
    waiting = step(running, DONE)
    assert step(running, waiting, machine.CHECKS_WAIT).order is None
    assert order_of(step(running, waiting, machine.CHECKS_WAIT + MINUTE)).reason == "not_merged"


def test_a_merge_request_holds_the_hour_no_longer_than_the_checks() -> None:
    """Red on the old state: the job `not_merged` came after an hour, whatever the merge executor did."""
    running = ended(draft=False, merging=True, merge_code="unclear")
    waiting = step(running, DONE)
    assert (waiting.wait_reason, waiting.wait_until) == ("merge_pending", NOW + machine.CHECKS_WAIT)
    assert State.of(waiting.json(NOW)) == waiting
    assert step(running, waiting, machine.CHECKS_WAIT).order is None
    late = step(running, waiting, machine.CHECKS_WAIT + MINUTE)
    assert (order_of(late).reason, order_of(late).code) == ("not_merged", "unclear")
    assert State.of(late.json(NOW)) == late
    # the job never says that a request which goes on ended, nor the other way round once it did
    said = texts.text(order_of(late), REPO, 7)
    assert "it still waits or runs, with the reason `unclear`." in said
    assert "ended with the reason" not in said
    nameless = step(replace(running, merge_code=None), waiting, machine.CHECKS_WAIT + MINUTE)
    assert "it still waits or runs." in texts.text(order_of(nameless), REPO, 7)
    over = replace(running, merging=False, merge_ended=NOW, merge_code="head_checks")
    for later in (step(over, late, 6 * HOUR + 2 * MINUTE), step(over, delivered(late), 8 * HOUR)):
        assert (order_of(later).code, order_of(later).merging) == ("head_checks", False)
        assert "ended with the reason `head_checks`" in texts.text(order_of(later), REPO, 7)
    # attempts that end again and again move the hour, but not past that bound either
    failed = ended(draft=False, merge_ended=NOW + 5 * HOUR + 30 * MINUTE, merge_code="unclear")
    moved = step(failed, waiting, machine.CHECKS_WAIT)
    assert (moved.order, moved.wait_until) == (None, NOW + machine.CHECKS_WAIT)
    earlier = replace(failed, merge_ended=NOW + 40 * MINUTE)
    assert step(earlier, waiting, HOUR + MINUTE).wait_until == NOW + 100 * MINUTE
    assert order_of(step(failed, waiting, machine.CHECKS_WAIT + MINUTE)).reason == "not_merged"


def test_only_the_time_the_facts_were_fresh_counts_to_the_hubs_hour() -> None:
    """A push to the base makes the facts of every head stale. Red on the old state: the head went to `checks` and
    back, and after an hour of it the first fresh pass ordered `not_merged`."""
    why = ("facts_stale", None, ())
    stale = ended(ci="pending", checks_stale=True, hold=None, hold_read=False, requests=None, wait=why)
    waiting = step(ended(draft=False), DONE)
    held = step(stale, waiting, 30 * MINUTE)
    assert (held.step, held.order, held.wait_reason) == ("done", None, "facts_stale")
    assert (held.stale_since, held.wait_until) == (NOW + 30 * MINUTE, NOW + 30 * MINUTE + machine.CHECKS_WAIT)
    assert State.of(held.json(NOW)) == held
    fresh = step(ended(draft=False), step(stale, held, 100 * MINUTE), 120 * MINUTE)
    assert (fresh.wait_reason, fresh.hub_since, fresh.stale_since) == ("merge_pending", NOW + 90 * MINUTE, None)
    assert step(ended(draft=False), fresh, 150 * MINUTE).order is None
    assert order_of(step(ended(draft=False), fresh, 151 * MINUTE)).reason == "not_merged"
    # facts nobody can read again end in the job of the checks, as in `checks`
    assert step(stale, held, 30 * MINUTE + machine.CHECKS_WAIT).order is None
    lost = step(stale, held, 31 * MINUTE + machine.CHECKS_WAIT)
    assert (order_of(lost).reason, lost.stale_since) == ("checks", None)
    # checks that run again are a wait of their own, after which the hub's hour starts anew
    checks = step(ended(ci="pending"), held, 40 * MINUTE)
    assert (checks.step, checks.hub_since, checks.stale_since) == ("checks", None, None)
    # a hold that began the wait has no hour to move
    person = step(stale, step(ended("not_admin"), DONE), MINUTE)
    assert step(ended("not_admin"), person, 2 * MINUTE).hub_since is None


@pytest.mark.parametrize("end", ["checked_at", "merge_ended"])
def test_the_time_of_stale_facts_moves_every_start_of_the_hour(end: str) -> None:
    """Review 1 of #4711. Red before: only the finish moved, so the first fresh pass ordered `not_merged` although the
    hub had had five minutes since the check run or the merge request ended."""
    stale = ended(ci="pending", checks_stale=True, hold=None, hold_read=False, requests=None, wait=("s", None, ()))

    def after(minutes: int) -> Facts:
        named: dict[str, Any] = {end: NOW + minutes * MINUTE}
        return ended(draft=False, **named)

    first = step(after(120), step(ended(draft=False), DONE), 121 * MINUTE)
    fresh = step(after(120), step(stale, first, 125 * MINUTE), 240 * MINUTE)  # 5 minutes used, 115 stale
    assert (fresh.order, fresh.wait_reason, fresh.wait_until) == (None, "merge_pending", NOW + 295 * MINUTE)
    assert State.of(fresh.json(NOW)) == fresh
    assert step(after(120), fresh, 295 * MINUTE).order is None
    assert order_of(step(after(120), fresh, 296 * MINUTE)).reason == "not_merged"
    # stale again: both times count for an end before them, and only the later one for an end between them
    again = step(after(120), step(stale, fresh, 250 * MINUTE), 300 * MINUTE)
    assert again.wait_until == NOW + 345 * MINUTE
    between = step(after(245), step(stale, fresh, 250 * MINUTE), 300 * MINUTE)
    assert between.wait_until == NOW + 355 * MINUTE
    # an end while the facts were stale starts the hour with the first fresh pass
    during = step(after(200), step(stale, step(ended(draft=False), DONE), MINUTE), 240 * MINUTE)
    assert during.wait_until == NOW + 300 * MINUTE
    # what holds the head then ends that time as well
    assert step(ended("not_admin"), fresh, 250 * MINUTE).stale_spans == ()


@pytest.mark.parametrize("end", ["checked_at", "merge_ended"])
def test_only_the_stale_time_after_an_end_moves_it(end: str) -> None:
    """Review 2 of #4711. Red before: two stale times were one span, so the part of the first one before the end counted
    as well, and the job came at minute 361."""
    stale = ended(ci="pending", checks_stale=True, hold=None, hold_read=False, requests=None, wait=("s", None, ()))
    named: dict[str, Any] = {end: NOW + 200 * MINUTE}
    after = ended(draft=False, **named)
    first = step(after, step(stale, step(ended(draft=False), DONE), MINUTE), 240 * MINUTE)
    again = step(after, step(stale, first, 250 * MINUTE), 300 * MINUTE)
    assert (again.order, again.wait_until) == (None, NOW + 350 * MINUTE)
    assert State.of(again.json(NOW)) == again
    assert step(after, again, 350 * MINUTE).order is None
    assert order_of(step(after, again, 351 * MINUTE)).reason == "not_merged"
    # many more stale times keep the state small, and each of them counts in full for the end before them
    state = again
    for minute in range(302, 322, 2):
        state = step(after, step(stale, state, minute * MINUTE), (minute + 1) * MINUTE)
    assert len(state.stale_spans) <= 4
    assert (state.order, state.wait_until) == (None, NOW + 360 * MINUTE)


def test_a_state_of_before_the_stale_times_were_kept_apart_is_read() -> None:
    waiting = step(ended(draft=False), DONE)
    kept = replace(waiting, stale_spans=((NOW + MINUTE, NOW + 9 * MINUTE),))
    stored = kept.json(NOW)
    [span] = stored.pop("stale_spans")
    assert State.of({**stored, "stale_span": span}) == kept


def test_a_merge_request_that_ended_between_two_passes_takes_back_the_job_as_well() -> None:
    """Review 2 of #4844. Red before: no pass saw the request run, so the job stayed and the hub got no further hour."""
    late = step(ended(draft=False), step(ended(draft=False), DONE), HOUR + MINUTE)
    failed = ended(draft=False, merge_ended=NOW + HOUR + 2 * MINUTE, merge_code="unclear")
    back = step(failed, late, HOUR + 3 * MINUTE)
    assert (back.step, back.order, back.wait_reason) == ("done", None, "merge_pending")
    assert (back.hub_since, back.wait_until) == (NOW, NOW + 2 * HOUR + 2 * MINUTE)
    assert step(failed, back, 2 * HOUR + 2 * MINUTE).order is None
    again = step(failed, back, 2 * HOUR + 3 * MINUTE)
    assert (order_of(again).reason, order_of(again).code, order_of(again).hub_since) == ("not_merged", "unclear", NOW)
    # the end that gave the job takes it back in no later pass, and neither does one whose hour is over
    assert step(failed, again, 2 * HOUR + 4 * MINUTE).order == again.order
    assert order_of(step(failed, late, 2 * HOUR + 3 * MINUTE)).id == order_of(late).id
    # the six hours hold for it too, and a job a session got stays
    last = ended(draft=False, merge_ended=NOW + machine.CHECKS_WAIT - MINUTE)
    assert step(last, late, machine.CHECKS_WAIT).order is None
    assert order_of(step(last, late, machine.CHECKS_WAIT + MINUTE)).id == order_of(late).id
    given = replace(late, order=replace(order_of(delivered(late)), delivered_at=NOW + HOUR + MINUTE))
    assert step(failed, given, HOUR + 3 * MINUTE).order == given.order


@pytest.mark.parametrize("merge", [{"merging": True}, {"merge_ended": NOW + 6 * HOUR}], ids=["runs", "ended"])
def test_a_job_stored_before_it_kept_the_hubs_time_is_taken_back(merge: dict[str, Any]) -> None:
    """Review 2 of #4844. Red before: such a job had no start of the hub's time, so no merge ever took it back."""
    late = step(ended(draft=False), step(ended(draft=False), DONE), HOUR + MINUTE)
    old = late.json(NOW)
    old["order"] = {name: value for name, value in old["order"].items() if name != "hub_since"}
    stored = State.of(old)
    assert order_of(stored).hub_since == NOW + MINUTE  # an hour before the job: its time began no later
    found = ended(draft=False, **merge)
    end = machine.CHECKS_WAIT + MINUTE
    back = step(found, stored, end)
    assert (back.step, back.order, back.hub_since) == ("done", None, NOW + MINUTE)
    assert order_of(step(found, stored, end + MINUTE)).id == order_of(late).id
    # a job for another reason has no such time
    old["order"]["reason"] = "pr_text"
    assert order_of(State.of(old)).hub_since is None


def test_a_merge_request_that_starts_takes_back_the_job_no_session_got() -> None:
    """Review 2 of #4711. Red before: the job stayed, and its session pushed a new head under the running merge."""
    late = step(ended(draft=False), step(ended(draft=False), DONE), HOUR + MINUTE)
    assert (order_of(late).reason, order_of(late).hub_since) == ("not_merged", NOW)
    assert State.of(late.json(NOW)) == late
    running = ended(draft=False, merging=True)
    back = step(running, late, HOUR + 2 * MINUTE)
    assert (back.step, back.order, back.wait_reason) == ("done", None, "merge_pending")
    # the six hours go on from where they began
    assert (back.hub_since, back.wait_until) == (NOW, NOW + machine.CHECKS_WAIT)
    assert State.of(back.json(NOW)) == back
    assert step(running, back, machine.CHECKS_WAIT).order is None
    assert order_of(step(running, back, machine.CHECKS_WAIT + MINUTE)).reason == "not_merged"
    # its end gives the hub its hour again, within the same bound
    over = step(ended(draft=False, merge_ended=NOW + 80 * MINUTE), back, 81 * MINUTE)
    assert (over.order, over.wait_until) == (None, NOW + 140 * MINUTE)
    # also while the session's turn runs
    turn = step(replace(running, turn_ended=False), late, HOUR + 2 * MINUTE)
    assert (turn.step, turn.order, turn.hub_since) == ("done", None, NOW)


def test_a_merge_request_takes_back_no_job_after_the_six_hours_or_one_a_session_got() -> None:
    late = step(ended(draft=False), step(ended(draft=False), DONE), HOUR + MINUTE)
    running = ended(draft=False, merging=True)
    assert step(running, late, machine.CHECKS_WAIT).order is None
    kept = step(running, late, machine.CHECKS_WAIT + MINUTE)
    assert (order_of(kept).id, order_of(kept).merging) == (order_of(late).id, True)
    given = replace(late, order=replace(order_of(delivered(late)), delivered_at=NOW + HOUR + MINUTE))
    assert step(running, given, HOUR + 2 * MINUTE).order == given.order


@pytest.mark.parametrize("got", [False, True], ids=["no session got it", "offered again"])
def test_stale_facts_use_up_no_time_of_the_job_a_merge_request_takes_back(got: bool) -> None:
    """Review of #4844. Red before: `Order.hub_since` stood still while the facts were stale, so the six hours were over
    at minute 401 although only about 71 of these minutes were fresh, and the job stayed beside the running merge."""
    stale = ended(ci="pending", checks_stale=True, hold=None, hold_read=False, requests=None, wait=("s", None, ()))
    running = ended(draft=False, merging=True)
    late = step(ended(draft=False), step(ended(draft=False), DONE), 61 * MINUTE)
    if got:
        late = replace(late, order=replace(order_of(late), delivered_at=NOW + 62 * MINUTE))
    held = step(stale, late, 70 * MINUTE)
    assert (held.step, order_of(held).id, held.stale_since) == ("asked", order_of(late).id, NOW + 70 * MINUTE)
    assert State.of(held.json(NOW)) == held
    fresh = step(ended(draft=False), held, 400 * MINUTE)
    assert (order_of(fresh).hub_since, fresh.stale_since) == (NOW + 330 * MINUTE, None)
    assert (order_of(fresh).delivered_at, order_of(fresh).rested) == (None, int(got))
    back = step(running, fresh, 401 * MINUTE)
    assert (back.step, back.order, back.wait_reason) == ("done", None, "merge_pending")
    assert (back.hub_since, back.wait_until) == (NOW + 330 * MINUTE, NOW + 330 * MINUTE + machine.CHECKS_WAIT)
    # the first fresh pass sees the merge request itself
    if not got:
        assert step(running, held, 401 * MINUTE).hub_since == NOW + 331 * MINUTE
    # six hours of fresh facts are over all the same
    kept = step(running, fresh, 331 * MINUTE + machine.CHECKS_WAIT)
    assert (kept.step, order_of(kept).id) == ("asked", order_of(fresh).id)


@pytest.mark.parametrize(("end", "until"), [(390, 460), (65, 455)], ids=["ended while stale", "ended before"])
def test_the_hour_of_a_merge_request_beside_the_job_loses_no_stale_time(end: int, until: int) -> None:
    """The facts are stale from minute 70 to 400, beside the job no session got. Red before: only `Order.hub_since`
    moved, so a request that ended at minute 390 left the hub until minute 450, and one of minute 65 nothing."""
    stale = ended(ci="pending", checks_stale=True, hold=None, hold_read=False, requests=None, wait=("s", None, ()))
    late = step(ended(draft=False), step(ended(draft=False), DONE), 61 * MINUTE)
    held = step(stale, late, 70 * MINUTE)
    failed = ended(draft=False, merge_ended=NOW + end * MINUTE)
    back = step(failed, held, 400 * MINUTE)
    assert (back.step, back.order, back.wait_reason) == ("done", None, "merge_pending")
    assert (back.hub_since, back.wait_until) == (NOW + 330 * MINUTE, NOW + until * MINUTE)
    assert State.of(back.json(NOW)) == back
    assert step(failed, back, until * MINUTE).order is None
    assert order_of(step(failed, back, (until + 1) * MINUTE)).reason == "not_merged"
    # also where a later pass is the first to see that end, up to the same minute
    fresh = step(ended(draft=False), held, 400 * MINUTE)
    assert State.of(fresh.json(NOW)) == fresh
    assert step(failed, fresh, until * MINUTE).wait_until == NOW + until * MINUTE
    assert order_of(step(failed, fresh, (until + 1) * MINUTE)).id == order_of(fresh).id


def test_an_end_the_job_was_ordered_after_takes_it_back_in_no_pass_after_stale_facts() -> None:
    """The stale time moves the hour of that end and the job alike."""
    stale = ended(ci="pending", checks_stale=True, hold=None, hold_read=False, requests=None, wait=("s", None, ()))
    failed = ended(draft=False, merge_ended=NOW + 30 * MINUTE)
    late = step(failed, step(ended(draft=False), DONE), 91 * MINUTE)
    assert order_of(late).reason == "not_merged"
    fresh = step(failed, step(stale, late, 92 * MINUTE), 200 * MINUTE)
    assert (fresh.step, order_of(fresh).id) == ("asked", order_of(late).id)


def test_a_job_that_ends_while_the_facts_are_stale_leaves_the_head_in_checks() -> None:
    """The stale time beside the job is not the one of a head in `done`, which would stay in its step."""
    stale = ended(ci="pending", checks_stale=True, hold=None, hold_read=False, requests=None, wait=("s", None, ()))
    late = step(ended(draft=False), step(ended(draft=False), DONE), 61 * MINUTE)
    for state in (late, replace(late, order=replace(order_of(late), delivered_at=NOW + 62 * MINUTE))):
        over = step(replace(stale, held=True), step(stale, state, 70 * MINUTE), 72 * MINUTE)
        assert (over.step, over.waiting, over.stale_since) == ("checks", False, None)


@pytest.mark.parametrize("hold", sorted(machine.PERSON_HOLDS))
def test_a_draft_whose_ready_is_left_to_the_session_gets_the_closing_job_once(hold: str) -> None:
    """Review 1 of #4711. Red before: the hub's own Ready never came for such a draft, and nobody asked the session."""
    records: dict[str, Any] = {"records": True, "records_decide": True}
    held = ended(hold, session_ready=True, **records)
    closing = step(held, State())
    order = order_of(closing)
    assert (closing.step, order.kind, order.recorded, closing.closed_head) == ("closing", "closing", True, True)
    assert "request github.update_pull_request with draft false" in texts.text(order, REPO, 7)
    done = step(held, delivered(closing), MINUTE)
    assert (done.step, done.waiting, done.wait_reason) == ("done", False, "person_merge")
    assert not step(held, done, 10 * HOUR).waiting
    # the hold comes later, also after another job of the finished head
    waiting = step(ended(**records), State())
    assert (waiting.order, waiting.ready_open) == (None, True)
    assert State.of(waiting.json(NOW)) == waiting
    assert order_of(step(held, waiting, MINUTE)).kind == "closing"
    text = delivered(step(ended("pr_text", **records), State()))
    assert order_of(step(held, text, MINUTE)).kind == "closing"
    # no job where the session's Ready would be refused, the pull request waits for a person or is ready already
    for other in (replace(held, session_ready=False), replace(held, held=True), replace(held, draft=False)):
        assert step(other, State()).order is None
    # one the hub leads no more is the session's, as before; a head whose job was given before gets no second one
    assert order_of(step(replace(ended(**records), leads=False), waiting, MINUTE)).kind == "closing"
    assert step(held, DONE).order is None


def test_a_draft_whose_requested_changes_were_ordered_gets_the_closing_job() -> None:
    """Review 1 of #4711. Red before: only its reviewer ends that hold, so the hub's own Ready never came and nobody
    asked the session for its own."""
    records: dict[str, Any] = {"records": True, "records_decide": True, "session_ready": True}
    held = ended(machine.CHANGES_REQUESTED, head=OTHER, **records)
    pushed = replace(DONE, step="checks", head=OTHER, closed_head=False)
    closing = step(held, replace(pushed, changes=(11,)))
    order = order_of(closing)
    assert (order.kind, order.recorded, closing.changes, closing.closed_head) == ("closing", True, (11,), True)
    done = step(held, delivered(closing), MINUTE)
    assert (done.step, done.waiting, done.wait_reason) == ("done", False, "person_merge")
    assert not step(held, done, 10 * HOUR).waiting
    # a request no session got the job of comes first, also beside one that was ordered
    for changes, requests in (((), (11,)), ((11,), (11, 12))):
        asked = step(replace(held, requests=requests), replace(pushed, changes=changes))
        assert (order_of(asked).kind, order_of(asked).requests) == ("ask", (requests[-1],))


def test_a_ring_beside_requested_changes_takes_nothing_from_them() -> None:
    """The ring is named first, whatever the request for changes came to; its job waits for the one that is out."""
    ring = ended(machine.MERGE_RING, requests=(11,))
    assert order_of(step(ring, replace(DONE, changes=(11,)))).reason == "merge_order_ring"
    asked = step(ended(machine.CHANGES_REQUESTED), DONE)
    for state in (asked, delivered(asked)):
        assert order_of(step(ring, state, MINUTE)).id == order_of(asked).id


def test_a_closing_the_hub_keeps_as_a_record_is_no_job() -> None:
    """Red on the old state: a turn of the session with no work in it."""
    records = ended(records=True, records_decide=True)
    done = step(records, State())
    assert (done.step, done.order, done.closed_head) == ("done", None, True)
    assert machine.closed_carried(records, done) == (None, None)
    # what a session can remove is its job at once
    assert order_of(step(ended("pr_text", records=True, records_decide=True), State())).reason == "pr_text"
    # with the closing comment, and where the hub does not lead, the job stays
    for other in (ended(), replace(records, leads=False)):
        closing = step(other, State())
        assert (order_of(closing).kind, machine.closed_carried(other, closing)) == ("closing", None)


def test_a_wait_for_a_person_holds_ready_and_the_merge_alone() -> None:
    """ADR-3398: what a session can remove is still ordered; then the wait is the person's until that wait ends."""
    assert order_of(step(ended("pr_text", held=True), DONE)).reason == "pr_text"
    for hold in (None, "earlier_open", "not_admin"):
        waiting = step(ended(hold, held=True), DONE)
        assert (waiting.step, waiting.order, waiting.wait_reason) == ("done", None, "person_wait")
        assert step(ended(hold, held=True), waiting, 10 * HOUR).order is None
    freed = step(ended(), waiting, 10 * HOUR)
    assert (freed.wait_reason, freed.hub_since) == ("ready_pending", NOW + 10 * HOUR)
    late = delivered(step(ended(), freed, 11 * HOUR + MINUTE))
    assert order_of(late).reason == "not_merged"
    over = step(ended(held=True), late, 11 * HOUR + 2 * MINUTE)  # the wait came during that job
    assert (over.step, over.waiting, over.wait_reason) == ("done", False, "person_wait")


@pytest.mark.parametrize(
    ("reason", "words"),
    [
        ("pr_text", "correct them with github.update_pull_request"),
        ("summary_missing", "Add the missing summary"),
        ("migrations", "Bring the base in with github.merge_base"),
        ("changes_requested", "make every change it asks for"),
        ("merge_order_ring", "correct the line of this one"),
        ("merge_stopped", "push a new head, for which the hub starts the merge again"),
        ("not_merged", "it was not marked ready or merged within 60 minutes"),
    ],
)
def test_the_job_of_a_finished_head_names_the_one_step_that_is_left(reason: str, words: str) -> None:
    order = replace(order_of(step(ended("pr_text"), DONE)), reason=reason)
    text = texts.text(order, REPO, 7)
    assert words in text
    assert "one thing keeps it from its merge" in text
    assert "Ask nothing and decide yourself how it goes on" in text
    assert "person.request" not in text
    assert set(texts.HOLD_REPAIR) == {*machine.JOB_HOLDS, machine.NOT_MERGED}


def test_the_machine_knows_every_hold_of_auto_merge() -> None:
    assert conditions.SESSION_ENDS == machine.SESSION_HOLDS
    kept = {finish.SET_OFF, finish.NO_ACCOUNT, finish.FROZEN, finish.UNJUDGED, finish.NO_EXECUTOR}
    named = {conditions.FILES_UNREAD, *(reason for reason, _test in conditions.CHECKS)}
    assert {*machine.PERSON_HOLDS, machine.QUIET_TIME} - kept <= named
    assert not machine.PERSON_HOLDS & set(machine.JOB_HOLDS)


@pytest.mark.parametrize(
    ("changes", "hold"),
    [
        ({}, None),
        ({"draft": True, "checks": "none", "guard": "missing", "mergeable": False}, None),
        ({"draft": True, "summary_both": False}, "summary_missing"),
        ({"summary_both": False}, None),  # Ready alone asks the summary
        ({"from_admin": False}, "not_admin"),
        ({"from_admin": False, "wording": False}, "pr_text"),
        ({"draft": True, "changes_requested": True, "protected": True}, "changes_requested"),
        ({"draft": True, "migrations": "failure", "migration_files": True}, None),  # judged once it is ready
        ({"migrations": "failure", "migration_files": True}, "migrations"),
        ({"earlier_open": True, "protected": True}, "earlier_open"),
        ({"no_change_yet": True, "protected": True}, "no_change_yet"),
        ({"checks": "pending"}, "checks"),
        ({"fork": True}, "fork"),
    ],
)
def test_the_first_hold_a_session_can_remove_is_named_first(changes: dict[str, Any], hold: str | None) -> None:
    assert conditions.holding(held.broken(**changes), held.NONE, held.NOW) == hold


@dataclass(frozen=True)
class Beside:
    """How many rows lie beside the finished pull request (`_read_beside`): checks of its head and older task links of
    its own; task links and as many pull requests, red checks of other heads and merge orders of others."""

    own_checks: int
    own_links: int
    links: int
    checks: int
    orders: int


FEW = Beside(own_checks=20, own_links=finish._LINKS + 1, links=100, checks=100, orders=100)
"""One older link more than is read, for the test of every run."""
MANY = Beside(own_checks=500, own_links=1_000, links=LINKS, checks=20_000, orders=1_000)
"""A volume like production's, for the measurement marked `timing`."""


def _read_beside(ops: Ops, owner: psycopg.Connection[Any], beside: Beside) -> Callable[[], None]:
    """The read of `finish.hold_of` of a finished pull request whose link names a check, which finds no hold: the check
    is green among the other checks of the head and red on other heads (`finish._CHECKS`, read only then), and 20 named
    earlier pull requests are merged, with the rows of `beside`."""
    earlier = list(range(1001, 1021))
    task, session, repo = rows.finished(ops, admin=False, after_pulls=earlier)
    rows.link(ops, task, session, repo)
    rows.ordered(ops, task)
    owner.execute(
        "INSERT INTO hub.pr_link_auto_merge (wg_id, epoch, tag, setting, conditions, set_by, set_at)"
        " VALUES (%s, 1, %s, 'on', %s, %s, now())",
        (ops.desk.wg, rows.TAG, Jsonb({"checks": ["check-7"]}), ops.scene.writer.id),
    )
    check = (
        "INSERT INTO hub.core_check (id, org_id, repo_id, head_sha, kind, workflow, name, status, conclusion,"
        " github_id, read_at) SELECT gen_random_uuid(), %s, %s, {head}, 'check_run', 'CI', {name}, 'completed',"
        " {conclusion}, n, now() FROM generate_series(1, %s) n"
    )
    [(head,)] = ops.desk.rows("SELECT head_sha FROM hub.core_pull WHERE number = %s", NUMBER)
    own = check.format(head=f"'{head}'", name="'check-' || n", conclusion="'success'")
    owner.execute(own, (ops.desk.org, repo, beside.own_checks))
    other = check.format(head="lpad(to_hex(n), 40, '0')", name="'check-7'", conclusion="'failure'")
    owner.execute(other, (ops.desk.org, repo, beside.checks))
    many = (
        "INSERT INTO hub.core_pull_task (id, org_id, repo_id, number, task_id, source, at)"
        " SELECT gen_random_uuid(), %s, %s, {number}, gen_random_uuid(), 'title', now() - interval '1 day'"
        " FROM generate_series(1, %s) n"
    )
    owner.execute(many.format(number="1000 + n"), (ops.desk.org, repo, beside.links))
    owner.execute(many.format(number=NUMBER), (ops.desk.org, repo, beside.own_links))
    owner.execute(
        "INSERT INTO hub.core_pull (id, org_id, repo_id, number, title, author, draft, state, base, head, head_sha,"
        " created_at, updated_at, class, counted, merge_ready, release, read_at, written_by)"
        " SELECT gen_random_uuid(), %s, %s, 1000 + n, 'Invented change', 'dev-one', false, 'merged', 'develop',"
        " 'feature', %s, now(), now(), 'draft', false, false, false, now(), 'reconcile'"
        " FROM generate_series(1, %s) n",
        (ops.desk.org, repo, "e" * 40, beside.links),
    )
    owner.execute(
        "INSERT INTO hub.auto_merge_order (id, org_id, wg_id, person_id, repo, base, set_by, set_at)"
        " SELECT gen_random_uuid(), %s, %s, %s, 'invented-org/invented-' || n, 'develop', %s, now()"
        " FROM generate_series(1, %s) n",
        (ops.desk.org, ops.desk.wg, ops.scene.writer.id, ops.scene.writer.id, beside.orders),
    )
    # the checks of the head are a change after the facts `finished` built (the trigger `core_check_changed`), and
    # `hold_of` uses no facts older than a change: the hub builds them again
    rows.build(ops, repo, draft=False, after_pulls=earlier)
    [(kept,)] = ops.desk.rows("SELECT facts FROM hub.core_pull_facts WHERE number = %s", NUMBER)

    def read() -> None:
        with transaction(ops.hub.pool) as connection:
            held = finish.hold_of(connection, UUID(task), UUID(repo), NUMBER, "develop", kept=kept)
            assert held == finish.Held(read=True)

    return read


def test_a_named_check_that_is_green_holds_nothing_among_many_rows(ops: Ops, owner: psycopg.Connection[Any]) -> None:
    """Only the check of the right head gives the right answer, and only the links that are read count (`FEW`)."""
    _read_beside(ops, owner, FEW)()


@pytest.mark.timing
def test_the_read_of_a_hold_stays_below_the_maximum(
    ops: Ops, owner: psycopg.Connection[Any], migrated_db: HubDatabase
) -> None:
    """`finish.hold_of`, its statements per pass and finished pull request, in every one of `CALLS` calls beside `MANY`
    rows (ADR-1191)."""
    read = _read_beside(ops, owner, MANY)
    tables = ("core_pull_task", "core_repo", "core_pull", "core_pull_facts", "pr_link", "pr_involvement")
    more = ("auto_merge_order", "task", "pr_link_auto_merge", "core_check")
    quiet(migrated_db, *(f"hub.{table}" for table in (*tables, *more)))
    measured: tuple[tuple[str, Callable[[], None], Callable[[], None]], ...] = (("hold_of", read, lambda: None),)
    _timed(measured)


RING = finish.RING_MAX + 10
"""Open pull requests beside the measured one, each naming the 20 before it: more than one page of
`finish._NAMED_BY`."""
REQUESTS = 50_000
"""Merge requests of other pull requests of the repository (`finish._MERGING`)."""


@pytest.mark.timing
def test_the_reads_of_a_ring_and_of_the_merge_requests_stay_below_the_maximum(
    ops: Ops, owner: psycopg.Connection[Any], migrated_db: HubDatabase
) -> None:
    """`finish.in_ring` with `RING` open pull requests in one ring, more than one page, and
    `finish.merging_of` beside `REQUESTS` merge requests and `LINKS` task links of others, each printed with that size
    (ADR-1191)."""
    task, session, repo = rows.finished(ops, after_pulls=list(range(NUMBER + RING - 19, NUMBER + RING + 1)))
    rows.link(ops, task, session, repo)
    owner.execute(
        "INSERT INTO hub.core_pull (id, org_id, repo_id, number, title, author, draft, state, base, head, head_sha,"
        " created_at, updated_at, class, counted, merge_ready, release, read_at, written_by)"
        " SELECT gen_random_uuid(), %s, %s, %s + n, 'Invented change', 'dev-one', false, 'open', 'develop',"
        " 'feature', %s, now(), now(), 'draft', false, false, false, now(), 'reconcile' FROM generate_series(1, %s) n",
        (ops.desk.org, repo, NUMBER, "e" * 40, RING),
    )
    owner.execute(
        "INSERT INTO hub.core_pull_facts (repo_id, number, org_id, head_sha, base_ref, facts, checks_read, built_at,"
        " source_read_at) SELECT %s, %s + n, %s, %s, 'develop', jsonb_build_object('after_pulls', (SELECT"
        " jsonb_agg(greatest(%s + n - b, %s)) FROM generate_series(1, 20) b)), true, now(), now()"
        " FROM generate_series(1, %s) n",
        (repo, NUMBER, ops.desk.org, "e" * 40, NUMBER, NUMBER, RING),
    )
    owner.execute(
        "INSERT INTO hub.core_pull_task (id, org_id, repo_id, number, task_id, source, at)"
        " SELECT gen_random_uuid(), %s, %s, 1000 + n, gen_random_uuid(), 'title', now()"
        " FROM generate_series(1, %s) n",
        (ops.desk.org, repo, LINKS),
    )
    owner.execute(
        "INSERT INTO hub.merge_request (id, org_id, wg_id, repo, number, base, head_sha, actor_kind, origin,"
        " idempotency_key, state, reason, created_at, updated_at, ended_at) SELECT gen_random_uuid(), %s, %s, %s,"
        " 1000 + n %% 500, 'develop', %s, 'hub', 'auto_merge', 'invented-' || n, 'failed', 'unclear', now(), now(),"
        " now() FROM generate_series(1, %s) n",
        (ops.desk.org, ops.desk.wg, REPO.lower(), "e" * 40, REQUESTS),
    )
    tables = ("core_pull_task", "core_repo", "core_pull", "core_pull_facts", "pr_link", "pr_involvement", "task")
    quiet(migrated_db, *(f"hub.{table}" for table in (*tables, "task_mode", "merge_request", "auto_merge_state")))

    def ring() -> None:
        with transaction(ops.hub.pool) as connection:
            assert finish.in_ring(connection, UUID(repo), NUMBER)

    def merging() -> None:
        with transaction(ops.hub.pool) as connection:
            assert finish.merging_of(connection, UUID(repo), NUMBER) == {"merge_ended": None, "merge_code": None}

    volume = f"{REQUESTS:,} merge requests, {LINKS:,} task links"
    asked: tuple[tuple[str, Callable[[], None], Callable[[], None]], ...] = (
        (f"in_ring ({RING} open pull requests in the ring)", ring, lambda: None),
        (f"merging_of, finish._MERGING ({volume})", merging, lambda: None),
    )
    _timed(asked)


FULL_PAGES, READS = 10, 20
"""Full pages of the measured wide ring, and how often it is read."""


@pytest.mark.timing
def test_the_pages_of_a_wide_ring_are_measured_at_volume(
    ops: Ops, owner: psycopg.Connection[Any], migrated_db: HubDatabase
) -> None:
    """Every statement of `finish._named_by` (`finish._NAMED_BY`) for a ring of `FULL_PAGES` full pages, each pull
    request with task links of its own, beside `LINKS` merged pull requests of the repository: the row
    `WORK finish.named_page` takes the slowest one (ADR-1191 section 6, `measured-work.csv`)."""
    size = FULL_PAGES * finish.RING_MAX
    _task, _session, repo = rows.finished(ops, after_pulls=rows.WIDE)
    rows.wide_ring(ops, owner, repo, size)
    owner.execute(
        "INSERT INTO hub.core_pull (id, org_id, repo_id, number, title, author, draft, state, base, head, head_sha,"
        " created_at, updated_at, class, counted, merge_ready, release, read_at, written_by)"
        " SELECT gen_random_uuid(), %s, %s, %s + n, 'Invented change', 'dev-one', false, 'merged', 'develop',"
        " 'feature', %s, now(), now(), 'draft', false, false, false, now(), 'reconcile' FROM generate_series(1, %s) n",
        (ops.desk.org, repo, NUMBER + size, "e" * 40, LINKS),
    )
    owner.execute(
        "INSERT INTO hub.core_pull_task (id, org_id, repo_id, number, task_id, source, at)"
        " SELECT gen_random_uuid(), %s, %s, %s + n %% %s, gen_random_uuid(), 'title', now()"
        " FROM generate_series(1, %s) n",
        (ops.desk.org, repo, NUMBER + 1, size - 1, LINKS),
    )
    tables = ("core_pull_task", "core_repo", "core_pull", "core_pull_facts", "pr_link", "pr_involvement", "task")
    quiet(migrated_db, *(f"hub.{table}" for table in (*tables, "task_mode")))
    took: list[float] = []
    for _ in range(READS):
        with transaction(ops.hub.pool) as connection:
            pages = rows.Pages(connection)
            assert len(finish._named_by(cast(Any, pages), UUID(repo), NUMBER)) == size
        assert len(pages.took) >= FULL_PAGES
        took += pages.took
    volume = f"{size} open and {LINKS} merged pull requests, {LINKS} task links, slowest of {len(took)} statements"
    measured_work("finish.named_page", max(took), volume)
