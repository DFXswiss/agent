"""U-HUB-coordinator: a session goes on beside the hub that leads its pull request (ADR-3486 points 2 and 10): its own
turn holds Review 1 only while it still writes the head, and a review it starts itself is the head's one review
(`agent_hub.coordinator.store`, `agent_hub.coordinator.machine`), against a real PostgreSQL."""

from __future__ import annotations

from dataclasses import replace
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import UUID

import pytest

from agent_hub.coordinator import machine, nextstep, store, texts
from agent_hub.crypto.ids import uuid7
from agent_hub.db.pool import transaction
from agent_hub.supervision.rules import DELIVERY_BOUND
from tests.platform.hub.coordinator import test_machine as cases
from tests.platform.hub.coordinator.test_coordinator import NUMBER, _ended, _helper, _jobs, _now, _post, _review, _sweep
from tests.platform.hub.coordinator.test_leads import _two_pulls, _unchanged, _wrote
from tests.platform.hub.coordinator.test_leads_machine import led, order_of
from tests.platform.hub.coordinator.test_parallel import _kinds, _states
from tests.platform.hub.operations.support import Ops

MINUTE = timedelta(minutes=1)
NEWEST, OLDER = NUMBER + 1, NUMBER

pytestmark = pytest.mark.usefixtures("leads")


def _repo(ops: Ops) -> str:
    [(repo,)] = ops.desk.rows("SELECT DISTINCT repo_id::text FROM hub.core_pull")
    return str(repo)


def _committed(ops: Ops, session: str, at: datetime, kind: str = "github.commit") -> None:
    """An operation `kind` of the session that ended at `at`."""
    ops.desk.execute(
        "INSERT INTO hub.operation (id, org_id, wg_id, task_id, session_id, device_id, actor_id, type, state,"
        " created_at, finished_at) SELECT %s, org_id, wg_id, task_id, id, device_id, owner_id, %s, 'succeeded', %s, %s"
        " FROM hub.session WHERE id = %s",
        *(str(uuid7()), kind, at - timedelta(seconds=5), at, session),
    )


def _own_text(ordered: datetime) -> str:
    """What a review job ordered at `ordered` says of a review the session started itself."""
    since = (ordered - texts.REVIEW_HANGS).astimezone(UTC)
    return texts.OWN_REVIEW.format(since=since.strftime("%Y-%m-%d %H:%M:%S"))


# -- the author's own turn ------------------------------------------------------------------------------------------


def test_the_authors_turn_holds_review_1_ten_minutes_after_its_last_write(ops: Ops) -> None:
    """The session goes on in the turn it pushed the head in, with work the hub does not see. A commit shows that it
    still builds a head; every other operation does not. Red on the old state: Review 1 waited an hour."""
    now = _now(ops)
    task, session = _two_pulls(ops, now)
    _ended(ops, session, "working", now - 11 * MINUTE)
    _sweep(ops, now)
    assert _states(ops, task)[NEWEST]["wait_reason"] == "turn_open"
    _committed(ops, session, now + 4 * MINUTE)
    _committed(ops, session, now + 9 * MINUTE, "github.comment")
    for minutes in (9, 13):
        _sweep(ops, now + minutes * MINUTE)
        assert _kinds(ops, task)[NEWEST] is None
    _sweep(ops, now + 15 * MINUTE)
    assert _kinds(ops, task)[NEWEST] == "review_1"


def test_a_subagent_that_pushed_nothing_yet_keeps_the_hour_of_the_authors_turn(ops: Ops) -> None:
    """The session waits in its turn for the subagent that builds the head: only its push would tell which head it
    builds. The ten minutes count from its end; the turn on the newest pull request never holds the older one."""
    now = _now(ops)
    task, session = _two_pulls(ops, now)
    _ended(ops, session, "working", now - 11 * MINUTE)
    builder = _helper(ops, session, now - 9 * MINUTE, profile="development")
    for minutes in (0, 11, 40):
        _sweep(ops, now + minutes * MINUTE)
        assert _kinds(ops, task) == {NEWEST: None, OLDER: "review_1"}
    assert _states(ops, task)[NEWEST]["wait_reason"] == "turn_open"
    _ended(ops, builder, "stopped", now + 41 * MINUTE)
    _sweep(ops, now + 50 * MINUTE)
    assert _kinds(ops, task)[NEWEST] is None
    _sweep(ops, now + 52 * MINUTE)
    assert _kinds(ops, task)[NEWEST] == "review_1"


def test_a_building_subagent_holds_a_head_no_longer_than_the_hour() -> None:
    turn = led(turn_ended=False, building=True)
    held = cases.step(turn, machine.State())
    assert (held.order, held.wait_until) == (None, cases.NOW + machine.AUTHOR_WAIT)
    assert cases.step(turn, held, machine.AUTHOR_WAIT).order is None
    assert order_of(cases.step(turn, held, machine.AUTHOR_WAIT + MINUTE)).kind == "review_1"


def test_the_authors_turn_never_holds_a_head_longer_than_the_hour() -> None:
    turn = led(turn_ended=False)
    waiting = cases.step(turn, machine.State())
    assert waiting.wait_until == cases.NOW + machine.OWN_TURN_WAIT
    writes = replace(turn, wrote_at=cases.NOW + 58 * MINUTE)
    held = cases.step(writes, waiting, 59 * MINUTE)
    assert (held.order, held.wait_until) == (None, cases.NOW + machine.AUTHOR_WAIT)
    assert order_of(cases.step(writes, held, machine.AUTHOR_WAIT + MINUTE)).kind == "review_1"
    assert machine.OWN_TURN_WAIT < DELIVERY_BOUND < machine.AUTHOR_WAIT


# -- a review the session starts itself -----------------------------------------------------------------------------


def test_a_review_the_session_started_itself_is_the_heads_only_one(ops: Ops) -> None:
    """The hub ordered nothing and the session started Review 1 itself, before the hub saw the head. Until that review
    read a pull request it may be of either head; then the other one gets its job. Its record is the head's Review 1.
    Red on the old state: a second review of the head was ordered at once."""
    now = _now(ops)
    task, session = _two_pulls(ops, now)
    reviewer = _helper(ops, session, now - MINUTE)
    _sweep(ops, now)
    assert _kinds(ops, task) == {NEWEST: None, OLDER: None}
    assert {state["wait_reason"] for state in _states(ops, task).values()} == {"review_running"}
    _wrote(ops, task, reviewer, _repo(ops), number=NEWEST, at=now, role="read")
    _sweep(ops, now + MINUTE)
    assert _kinds(ops, task) == {NEWEST: None, OLDER: "review_1"}
    _sweep(ops, now + 40 * MINUTE)
    assert _kinds(ops, task)[NEWEST] is None
    at = now + 41 * MINUTE
    _review(ops, _repo(ops), 1, "no_defect", comment=None, at=at, head="d" * 40, number=NEWEST, record=(task, reviewer))
    _sweep(ops, at)
    assert _states(ops, task)[NEWEST]["step"] != "review_1"
    assert _kinds(ops, task)[NEWEST] != "review_1"


def test_a_review_that_reads_nothing_holds_the_heads_for_fifteen_minutes_only(ops: Ops) -> None:
    """A review may work from a bundle and never read its pull request on the record. The job that comes then is
    answered by it while it works, at any age below `texts.REVIEW_HANGS`. Red on the old state: the text named the last
    15 minutes, so the session stopped a review that worked and started it again."""
    now = _now(ops)
    task, session = _two_pulls(ops, now)
    _helper(ops, session, now - MINUTE)
    _sweep(ops, now)
    _sweep(ops, now + DELIVERY_BOUND)
    assert _kinds(ops, task) == {NEWEST: "review_1", OLDER: "review_1"}
    ordered = now + DELIVERY_BOUND
    jobs = _jobs(ops)
    assert jobs
    assert all(_own_text(ordered) in job["text"] for job in jobs)
    assert ordered - texts.REVIEW_HANGS < now - MINUTE


def test_a_review_started_while_the_hub_orders_one_takes_the_place_of_the_job(
    ops: Ops, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Hub and session act at the same moment: the review is created after `store.step` read the task's sessions, once
    for all of its pull requests (`store.Once`), and before it wrote their jobs. The next pass withdraws the jobs no
    session got, so no second review starts; the pull request that review is not of gets its job then. Red on the old
    state: both kept their job."""
    now = _now(ops)
    task, session = _two_pulls(ops, now)
    started: list[str] = []
    decide = machine.decide

    def deciding(*args: Any, **kwargs: Any) -> machine.State:
        if not started:
            started.append(_helper(ops, session, now))
        return decide(*args, **kwargs)

    monkeypatch.setattr(machine, "decide", deciding)
    _sweep(ops, now)
    assert _kinds(ops, task) == {NEWEST: "review_1", OLDER: "review_1"}
    _sweep(ops, now + MINUTE)
    assert _kinds(ops, task) == {NEWEST: None, OLDER: None}
    assert _jobs(ops) == []
    _wrote(ops, task, started[0], _repo(ops), number=NEWEST, at=now + MINUTE, role="read")
    _sweep(ops, now + 2 * MINUTE)
    assert _kinds(ops, task) == {NEWEST: None, OLDER: "review_1"}


def test_a_job_the_session_got_at_that_moment_is_answered_by_the_review_that_runs(ops: Ops) -> None:
    """The session has the job already: its text says that the running review is its answer, and the hub orders none
    beside it."""
    now = _now(ops)
    task, session = _two_pulls(ops, now)
    ops.desk.execute("UPDATE hub.core_pull SET changed_files = 0 WHERE number = %s", OLDER)
    _sweep(ops, now)
    [job] = _jobs(ops)
    assert _own_text(now) in job["text"]
    _helper(ops, session, now)
    assert _post(ops, job["id"], session).json() == {"state": "delivered"}
    for minutes in (1, 20, 60):
        _sweep(ops, now + minutes * MINUTE)
        assert _states(ops, task)[NEWEST]["order"]["id"] == job["id"]
    assert _jobs(ops) == []


def test_a_review_that_hangs_ends_with_the_hubs_own_job() -> None:
    """The job after `REVIEW_WAIT` is no moment both acted in: it is not withdrawn for the review that hangs."""
    hangs = led(helpers_read=True, helper_busy_since=cases.NOW, own_review_since=cases.NOW)
    held = cases.step(hangs, machine.State())
    assert (held.order, held.wait_reason) == (None, "review_running")
    ordered = cases.step(hangs, held, machine.REVIEW_WAIT + MINUTE)
    assert order_of(cases.step(hangs, ordered, machine.REVIEW_WAIT + 2 * MINUTE)).id == order_of(ordered).id
    job = order_of(ordered)  # its text ends the review that hangs, which began before the time it names
    assert _own_text(job.at) in texts.text(job, cases.REPO, 7)
    assert "Replace only one that failed, stalled or began earlier: stop that one" in texts.OWN_REVIEW
    assert job.at - texts.REVIEW_HANGS > cases.NOW
    # also a review the session started only after the bound of its own way, or for a job of the hub before
    assert timedelta(0) < DELIVERY_BOUND < machine.REVIEW_WAIT - texts.REVIEW_HANGS
    # only a review job gives way, and only while the hub leads
    conflict = cases.step(led(mergeable="conflict"), machine.State())
    beside = cases.step(replace(hangs, mergeable="conflict"), conflict, MINUTE)
    assert order_of(beside).id == order_of(conflict).id
    before = cases.facts(helpers_read=True, own_review_since=cases.NOW)
    assert order_of(cases.step(before, machine.State())).kind == "review_1"


def test_a_review_older_than_the_result_of_review_1_is_no_review_2() -> None:
    """The subagent of the head's own Review 1 may run on after its result: it neither holds nor withdraws Review 2,
    also when it read its pull request, which fills both times."""
    first = led(review1=cases.clean(1), ci="success", helpers_read=True)
    ordered = cases.step(first, machine.State())
    assert order_of(ordered).kind == "review_2"
    for older in (cases.NOW - MINUTE, cases.NOW):
        still = replace(first, helper_busy_since=older, reviewing_since=older, own_review_since=older)
        assert order_of(cases.step(still, machine.State())).kind == "review_2"
        assert order_of(cases.step(still, ordered, MINUTE)).id == order_of(ordered).id
    newer = cases.NOW + timedelta(seconds=1)
    second = replace(first, helper_busy_since=newer, reviewing_since=newer, own_review_since=newer)
    assert cases.step(second, machine.State(), MINUTE).order is None
    beside = cases.step(second, ordered, MINUTE)
    assert (beside.order, beside.wait_reason, beside.held_run) == (None, "review_running", 2)


def test_a_review_1_that_runs_on_after_its_result_holds_no_review_2() -> None:
    """The result of a Review 1 that read its pull request and the green checks arrive between two passes while its
    subagent still runs. Red on the old state: Review 2 waited until `REVIEW_WAIT` after the step began."""
    began = cases.NOW + MINUTE
    runs = led(helpers_read=True, helper_busy_since=began, reviewing_since=began, own_review_since=began)
    held = cases.step(runs, machine.State(), MINUTE)
    assert (held.order, held.wait_reason, held.held_run) == (None, "review_running", 1)
    done = replace(runs, review1=cases.clean(1, cases.NOW + 9 * MINUTE), ci="success")
    assert order_of(cases.step(done, held, 10 * MINUTE)).kind == "review_2"
    later = cases.NOW + timedelta(minutes=9, seconds=30)
    for running in (replace(done, reviewing_since=later), replace(done, own_review_since=later)):
        second = cases.step(running, held, 10 * MINUTE)
        assert (second.order, second.wait_reason, second.held_run) == (None, "review_running", 2)


def test_a_review_1_that_runs_on_keeps_no_ended_review_2_waiting() -> None:
    """The subagent of a delivered Review 2 ended without a result while that of Review 1 runs on after its verdict. Red
    on the old state: it counted as the Review 2 that runs, so the second start came after four hours."""
    first = led(review1=cases.clean(1), ci="success", helpers_read=True)
    given = cases.delivered(cases.step(first, machine.State()))
    assert (order_of(given).kind, given.tries) == ("review_2", 1)
    ended = cases.NOW + MINUTE
    runs_on = replace(first, helper_busy_since=cases.NOW - MINUTE, helper_quiet_since=ended)
    assert machine._run_until(runs_on, 2, cases.NOW, 0) == ended + machine.REVIEW_IDLE
    again = machine.REVIEW_IDLE + 2 * MINUTE
    assert order_of(cases.step(runs_on, given, again - MINUTE)).id == order_of(given).id
    second = cases.step(runs_on, given, again)
    assert (order_of(second).kind, second.tries) == ("review_2", 2)
    # a review created after the verdict may be that Review 2, and without the lead every running subagent counts
    for waits in (replace(runs_on, helper_busy_since=ended), replace(runs_on, leads=False)):
        assert order_of(cases.step(waits, given, again)).id == order_of(given).id
        assert machine._run_until(waits, 2, cases.NOW, 0) == cases.NOW + machine.REVIEW_WAIT


def _left_over(**changes: object) -> machine.Facts:
    """Review 1 is clean, and a second Review 1 created before that result still waits for a device."""
    before = cases.NOW - MINUTE
    waits: dict[str, object] = {"helper_busy_since": before, "reviewing_since": before, "review_began": before}
    waits["review_created"] = before
    base: dict[str, object] = {"review1": cases.clean(1), "ci": "success", "helpers_read": True, "review_waits": True}
    return led(**{**base, **waits, **changes})


def test_a_left_over_review_1_without_a_device_holds_no_refused_review_2() -> None:
    """Two Review 1 subagents were there, one gave the clean result, and a limit refused the subagent of Review 2. Red
    on the old state: `review_waits_device` without an end, until the left over one got a device or was stopped."""
    given = cases.delivered(cases.step(_left_over(), machine.State()))
    assert (order_of(given).kind, given.tries) == ("review_2", 1)
    refused = _left_over(review_refused=cases.NOW)
    held = cases.step(refused, given, MINUTE)
    assert (held.wait_reason, held.wait_until) == ("review_refused", cases.NOW + machine.REVIEW_IDLE)
    again = cases.step(refused, held, machine.REVIEW_IDLE + MINUTE)
    assert order_of(again).id != order_of(given).id
    assert (order_of(again).kind, order_of(again).rested, again.tries) == ("review_2", 1, 1)
    # a review created after the result may be that Review 2: it holds the second start while it waits
    after = cases.NOW + MINUTE
    newer = replace(refused, helper_busy_since=after, reviewing_since=after, review_began=after, review_refused=None)
    newer = replace(newer, review_created=after)
    kept = cases.step(newer, given, machine.REVIEW_WAIT + 2 * MINUTE)
    assert (order_of(kept).id, kept.wait_reason) == (order_of(given).id, "review_waits_device")


def _second_waits(read: bool, reviewed: datetime | None) -> store.Work:
    """A Review 1 that read the pull request runs on after its result at `reviewed`, and the session started a Review 2
    itself a minute after that time, which waits for a device, so it read nothing unless `read`."""
    now, main, first, second, number = cases.NOW, UUID(int=1), UUID(int=2), UUID(int=3), 7
    subagents = {
        first: store.Subagent(now - 30 * MINUTE, runs=True, reviews=True, worked=now - 29 * MINUTE),
        second: store.Subagent(now + MINUTE, runs=True, reviews=True, waits=True),
    }
    written = [(main, cases.REPO, number, now - 40 * MINUTE)]
    links = [(session, cases.REPO, number, now) for session in ((first, second) if read else (first,))]
    working = store.attributed(subagents, [], written, links, None, now=now + 2 * MINUTE)
    return store.work_on(working, store.key_of(cases.REPO, number), reviewed=reviewed)


@pytest.mark.parametrize("read", [False, True], ids=["untied", "tied"])
def test_a_review_1_that_runs_on_hides_no_review_2_that_waits_for_a_device(read: bool) -> None:
    """Red on the old state where the waiting one is untied: the facts spoke of the Review 1 the hub ties to the pull
    request, so the Review 2 was shown as one that runs."""
    after = cases.NOW + MINUTE
    work = _second_waits(read, cases.NOW)
    assert (work.review_waits, work.review_created, work.own_review_since) == (True, after, after)
    found = led(
        **{"review1": cases.clean(1), "ci": "success", "helpers_read": True, "helper_busy_since": work.busy_since},
        reviewing_since=work.reviewing_since,
        review_waits=work.review_waits,
        review_began=work.review_began,
        review_created=work.review_created,
        own_review_since=work.own_review_since,
    )
    held = cases.step(found, machine.State(), 2 * MINUTE)
    assert (held.order, held.wait_reason, held.held_run) == (None, "review_waits_device", 2)
    # so does the Review 2 the hub ordered itself, whose job the session has
    first = led(review1=cases.clean(1), ci="success", helpers_read=True)
    given = cases.delivered(cases.step(first, machine.State()))
    waits = cases.step(replace(found, own_review_since=None), given, machine.REVIEW_WAIT + 2 * MINUTE)
    assert (order_of(waits).id, waits.wait_reason) == (order_of(given).id, "review_waits_device")


def test_without_a_result_of_review_1_the_review_tied_to_the_pull_request_goes_first() -> None:
    """As before: a review the hub can tie to no pull request may be of another one."""
    began = cases.NOW - 29 * MINUTE
    work = _second_waits(False, None)
    assert (work.review_waits, work.review_began, work.review_created) == (False, began, began - MINUTE)
    late = _second_waits(False, cases.NOW + 2 * MINUTE)  # both are older than the result
    assert (late.review_waits, late.review_created) == (False, began - MINUTE)


def test_a_left_over_review_1_without_a_device_does_not_hold_the_job_for_migrations() -> None:
    """The job for migrations comes in place of Review 2 once that run ended, or after its four hours while an operation
    of the task keeps the run open. Red on the old state: beside such an operation it had no end."""
    given = cases.delivered(cases.step(_left_over(), machine.State()))
    unfit = _left_over(unfit=True, review_refused=cases.NOW)
    for facts, bound in ((unfit, machine.REVIEW_IDLE), (replace(unfit, operating=True), machine.REVIEW_WAIT)):
        assert order_of(cases.step(facts, given, bound - MINUTE)).id == order_of(given).id
        job = order_of(cases.step(facts, given, bound + MINUTE))
        assert (job.reason, job.run) == (machine.MIGRATIONS, 2)


def test_a_left_over_review_1_that_got_its_device_late_moves_no_time_of_review_2() -> None:
    """An operation of the task keeps the run open. Red on the old state: its four hours counted from the first turn of
    the Review 1 left over."""
    given = cases.delivered(cases.step(_left_over(), machine.State()))
    late = _left_over(review_waits=False, review_began=cases.NOW + 60 * MINUTE, operating=True)
    assert machine._run_until(late, 2, cases.NOW, 0) == cases.NOW + machine.REVIEW_WAIT
    second = cases.step(late, given, machine.REVIEW_WAIT + MINUTE)
    assert (order_of(second).kind, second.tries) == ("review_2", 2)


@pytest.mark.parametrize(
    ("field", "minutes"),
    [
        ("own_review_since", -10),  # only one the session started itself may be older than the step
        ("own_review_since", 0),
        ("own_review_since", 120),
        ("reviewing_since", 0),
        ("reviewing_since", 120),
    ],
)
def test_a_review_holds_the_first_job_four_hours_from_its_own_start(field: str, minutes: int) -> None:
    """The start of the step moves that end in neither direction, and the job that then comes names the review as one
    that hangs. Red on the old state: four hours from the start of the step, whenever the review began."""
    start = cases.NOW + minutes * MINUTE
    observed = machine.State(step=machine.OBSERVE, repo=cases.REPO, number=7, head=cases.HEAD, since=cases.NOW)
    runs = led(**{"helpers_read": True, "helper_busy_since": start, field: start})
    end = start + machine.REVIEW_WAIT
    held = cases.step(runs, observed, end - cases.NOW)
    assert (held.order, held.wait_reason) == (None, "review_running")
    assert held.wait_until == (end if minutes else None)
    job = order_of(cases.step(runs, held, end + MINUTE - cases.NOW))
    assert job.kind == "review_1"
    assert start < job.at - texts.REVIEW_HANGS


def test_a_withdrawn_second_start_still_counts_the_first_one() -> None:
    first = cases.step(led(helpers_read=True), machine.State())
    at = machine.REVIEW_WAIT + MINUTE
    second = cases.step(led(helpers_read=True), cases.delivered(first), at)
    assert (order_of(second).kind, second.tries) == ("review_1", 2)
    own = led(helpers_read=True, helper_busy_since=cases.NOW + at, own_review_since=cases.NOW + at)
    held = cases.step(own, second, at + MINUTE)
    assert (held.order, held.wait_reason, held.tries) == (None, "review_running", 1)
    again = cases.step(own, held, at + machine.REVIEW_WAIT + MINUTE)
    assert (order_of(again).kind, again.tries) == ("review_1", 2)
    found = replace(own, own_review_since=None, review1=cases.clean(1, cases.NOW + at + MINUTE), ci="success")
    ended = cases.step(found, held, at + 2 * MINUTE)
    assert (order_of(ended).kind, ended.tries) == ("review_2", 1)  # that review gave its result: a new run


def _waiting_review(ops: Ops, now: datetime) -> tuple[str, str]:
    """A task whose newest head alone needs a review, and the review its session started itself a minute before `now`,
    which waits for a device: `(task, reviewer)`."""
    task, session = _two_pulls(ops, now)
    _unchanged(ops, OLDER)
    return task, _helper(ops, session, now - MINUTE, state="requested")


def test_a_review_the_session_started_itself_keeps_its_place_while_it_waits_for_a_device(ops: Ops) -> None:
    """It can read no pull request before its first turn, and holds the job all the same; then it has 15 minutes to read
    one and `REVIEW_WAIT` for its result. Red on the old state: 15 minutes after its creation the hub ordered a second
    review, whose text ends the one that waits."""
    now = _now(ops)
    task, reviewer = _waiting_review(ops, now)
    for minutes in (0, 16, 120):
        _sweep(ops, now + minutes * MINUTE)
        assert (_kinds(ops, task)[NEWEST], _states(ops, task)[NEWEST]["wait_reason"]) == (None, "review_waits_device")
    # it has a device now, but no turn yet
    ops.desk.execute("UPDATE hub.session SET device_id = %s WHERE id = %s", str(ops.device.id), reviewer)
    _ended(ops, reviewer, "vm_assigning", now + 121 * MINUTE)
    _sweep(ops, now + 130 * MINUTE)
    assert _kinds(ops, task)[NEWEST] is None
    began = now + 131 * MINUTE
    _ended(ops, reviewer, "working", began)
    ops.desk.execute("UPDATE hub.session SET first_working_at = %s WHERE id = %s", began, reviewer)
    _sweep(ops, began + 14 * MINUTE)
    assert (_kinds(ops, task)[NEWEST], _states(ops, task)[NEWEST]["wait_reason"]) == (None, "review_running")
    _wrote(ops, task, reviewer, _repo(ops), number=NEWEST, at=began + 14 * MINUTE, role="read")
    _sweep(ops, began + machine.REVIEW_WAIT - MINUTE)
    assert _kinds(ops, task)[NEWEST] is None
    _sweep(ops, began + machine.REVIEW_WAIT + MINUTE)
    assert _kinds(ops, task)[NEWEST] == "review_1"


def test_a_review_that_never_gets_a_device_holds_the_head_for_four_hours_only(ops: Ops) -> None:
    """The end ADR-3486 point 10 names. The hub's own job then stays, though the other review still waits, and its text
    says that it replaces an older one."""
    now = _now(ops)
    task, _reviewer = _waiting_review(ops, now)
    _sweep(ops, now)
    _sweep(ops, now + machine.REVIEW_WAIT - 2 * MINUTE)
    assert _kinds(ops, task)[NEWEST] is None
    late = now + machine.REVIEW_WAIT
    _sweep(ops, late)
    order = _states(ops, task)[NEWEST]["order"]
    assert order["kind"] == "review_1"
    assert _own_text(late) in texts.text(machine.Order.of(order), cases.REPO, NEWEST)
    _sweep(ops, late + MINUTE)
    assert _states(ops, task)[NEWEST]["order"]["id"] == order["id"]


def test_the_page_and_the_machine_agree_on_a_review_that_waits_for_a_device(ops: Ops) -> None:
    now = _now(ops)
    task, reviewer = _waiting_review(ops, now)
    key = store.key_of(cases.REPO, NEWEST)

    def holds(at: datetime) -> list[bool]:
        with transaction(ops.hub.pool) as connection:
            machines = store.working_of(connection, UUID(task), at)
            page = nextstep._tasks(connection, {UUID(task): True}, at)[UUID(task)].working
        assert page is not None
        found = [[item for item in kept.items if item.session == UUID(reviewer)] for kept in (machines, page)]
        assert [len(items) for items in found] == [1, 1]
        return [kept.own_review(items[0], key) for kept, items in zip((machines, page), found, strict=True)]

    assert holds(now + 120 * MINUTE) == [True, True]
    assert holds(now + machine.REVIEW_WAIT) == [False, False]
    began = now + 120 * MINUTE
    _ended(ops, reviewer, "working", began)
    ops.desk.execute("UPDATE hub.session SET first_working_at = %s WHERE id = %s", began, reviewer)
    assert holds(began + DELIVERY_BOUND) == [True, True]
    assert holds(began + DELIVERY_BOUND + MINUTE) == [False, False]


def test_until_when_a_review_that_read_nothing_may_be_of_any_head() -> None:
    at, longest = cases.NOW, cases.NOW + machine.REVIEW_WAIT
    new = store.Subagent(at, runs=True, reviews=True)
    assert new.unread_until == at + DELIVERY_BOUND
    assert replace(new, waits=True, moved=at).unread_until == longest
    assert replace(new, moved=at + 60 * MINUTE).unread_until == at + 60 * MINUTE + DELIVERY_BOUND
    assert replace(new, moved=longest - MINUTE).unread_until == longest
    assert replace(new, worked=longest, moved=longest + 60 * MINUTE).unread_until == longest + DELIVERY_BOUND


def test_a_review_the_session_started_itself_has_its_time_from_its_first_turn() -> None:
    """While the facts name it as one that waits for a device it holds the job, and `REVIEW_WAIT` begins with its first
    turn, as for one the hub ordered (ADR-4700); how long the facts name it so is `store.Subagent.unread_until`."""
    waits = led(helpers_read=True, own_review_since=cases.NOW, review_waits=True)
    held = cases.step(waits, machine.State())
    assert (held.order, held.wait_reason) == (None, "review_waits_device")
    late = machine.REVIEW_WAIT + MINUTE
    assert cases.step(waits, held, late).order is None
    began = replace(waits, review_waits=False, review_began=cases.NOW + late)
    runs = cases.step(began, held, late + MINUTE)
    assert (runs.order, runs.wait_reason) == (None, "review_running")
    assert order_of(cases.step(began, runs, late + machine.REVIEW_WAIT + MINUTE)).kind == "review_1"


def test_a_lane_that_waits_for_a_device_is_no_waiting_review() -> None:
    now, main, review, lane, number = cases.NOW, UUID(int=1), UUID(int=2), UUID(int=3), 7
    subagents = {
        review: store.Subagent(now - 2 * MINUTE, runs=True, reviews=True, worked=now - MINUTE),
        lane: store.Subagent(now, runs=True, reviews=True, waits=True, lane=True),
    }
    written = [(main, cases.REPO, number, now - 3 * MINUTE)]
    read = [(session, cases.REPO, number, now) for session in (review, lane)]
    working = store.attributed(subagents, [], written, read, None, now=now)
    work = store.work_on(working, store.key_of(cases.REPO, number))
    assert (work.review_waits, work.review_began) == (False, now - MINUTE)


def test_a_lane_of_a_review_is_no_review_the_session_started(ops: Ops) -> None:
    """A review subagent starts its lanes with the same profile: they hold no other pull request's first review."""
    now = _now(ops)
    task, session = _two_pulls(ops, now)
    reviewer = _helper(ops, session, now - MINUTE)
    _wrote(ops, task, reviewer, _repo(ops), number=NEWEST, at=now - MINUTE, role="read")
    lane = _helper(ops, reviewer, now)
    ops.desk.execute("UPDATE hub.session SET depth = 2 WHERE id = %s", lane)
    _sweep(ops, now)
    assert _kinds(ops, task) == {NEWEST: None, OLDER: "review_1"}
    asked, part = UUID(int=2), UUID(int=3)
    subagents = {
        asked: store.Subagent(now + 2 * MINUTE, runs=True, reviews=True),
        part: store.Subagent(now + MINUTE, runs=True, reviews=True, lane=True),
    }
    found = store.Touches([store.Touch(UUID(int=1), "o/r#1", now, job=True)], subagents)
    # a lane of another review that began first takes nothing from the review the job asked for
    assert (found.on(asked, None), found.on(part, None)) == ("o/r#1", None)
    assert (found.own_review(asked), found.own_review(part)) == (False, False)


@pytest.mark.parametrize("state", ["working", "idle"])
def test_the_page_and_the_machine_know_the_same_lanes(ops: Ops, state: str) -> None:
    """The machine reads every subagent of the task, the page only those that run: it knows a lane also while the
    review that started it rests. A review that a subagent of another profile started is none."""
    now = _now(ops)
    task, session = _two_pulls(ops, now)
    reviewer = _helper(ops, session, now - 2 * MINUTE, state=state)
    builder = _helper(ops, session, now - 2 * MINUTE, profile="development")
    lane, nested = _helper(ops, reviewer, now - MINUTE), _helper(ops, builder, now - MINUTE)
    ops.desk.execute("UPDATE hub.session SET depth = 2 WHERE id = ANY(%s::uuid[])", [lane, nested])
    with transaction(ops.hub.pool) as connection:
        machines = store.working_of(connection, UUID(task), now)
        page = nextstep._tasks(connection, {UUID(task): True}, now)[UUID(task)]
    assert (UUID(reviewer) in page.sessions) is (state == "working")
    assert {ident for ident, kept in page.sessions.items() if kept.lane} == {UUID(lane)}
    assert page.working is not None
    for found in (machines, page.working):
        assert not found.touches.own_review(UUID(lane))
        assert found.touches.own_review(UUID(nested))


def test_which_reviews_no_job_asked_for() -> None:
    now = datetime.fromisoformat("2026-12-31T12:00:00+00:00")
    main, first, second = UUID(int=1), UUID(int=2), UUID(int=3)

    def own(*touches: store.Touch, cut: datetime | None = None, reviews: bool = True) -> tuple[bool, bool]:
        subagents = {
            first: store.Subagent(now + MINUTE, runs=True, reviews=reviews),
            second: store.Subagent(now + 2 * MINUTE, runs=True, reviews=reviews),
        }
        found = store.Touches(list(touches), subagents, cut=cut)
        return found.own_review(first), found.own_review(second)

    job = store.Touch(main, "o/r#1", now, job=True)
    assert own() == (True, True)
    assert own(store.Touch(main, "o/r#1", now)) == (True, True)  # it pushed
    assert own(job) == (False, True)  # a job asks for one review
    assert own(replace(job, asks=False)) == (True, True)
    assert own(job, replace(job, pull="o/r#2")) == (False, False)  # which job each is for the hub cannot tell
    assert own(cut=now + 90 * timedelta(seconds=1)) == (False, True)
    assert own(reviews=False) == (False, False)


def test_the_row_names_the_review_the_session_started_itself() -> None:
    """The field shows what the machine waits for, also when that review began before the hub saw the head."""
    now, main, review, number = cases.NOW, UUID(int=1), UUID(int=2), 7
    key = store.key_of(cases.REPO, number)
    held = cases.step(led(helpers_read=True, own_review_since=now - MINUTE), machine.State())
    kept = nextstep.Kept(held.json(now))
    subagents = {review: store.Subagent(now - MINUTE, runs=True, reviews=True)}

    def holder(at: datetime, pushed: datetime, read: list[Any]) -> Any:
        written = [(main, cases.REPO, number, pushed)]
        working = store.attributed(subagents, [], written, read, None, now=at)
        return nextstep.Task(kept.value, {}, working=working).holder(kept, key)

    reads = [(review, cases.REPO, number, now)]
    for at, read, pull in ((now, [], None), (now + 60 * MINUTE, reads, key)):
        found = holder(at, now - 2 * MINUTE, read)
        assert (found[0], found[1].id) == (pull, review)
    assert holder(now, now, reads) is None  # it reviews the head before the newest push
    assert holder(now + 60 * MINUTE, now - 2 * MINUTE, []) is None
    assert nextstep.Task(kept.value, {}).holder(kept, key) is None
