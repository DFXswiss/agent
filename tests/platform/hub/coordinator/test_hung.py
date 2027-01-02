"""U-HUB-coordinator, turns that hang, reviews without a device, refused and finished reviews, parked jobs (ADR-4700;
`store.hung`, `store.wake`, `machine._review`, `agent_hub.coordinator.given`), against a real PostgreSQL."""

from __future__ import annotations

from datetime import datetime, timedelta
from typing import Any
from uuid import UUID

import psycopg
import pytest

from agent_hub.coordinator import failing, given, machine, store
from agent_hub.crypto.ids import uuid7
from agent_hub.db.pool import transaction
from agent_hub.stream.publish import MemoryPublisher
from agent_hub.supervision.rules import DELIVERY_BOUND
from tests.platform.hub.conftest import HubDatabase
from tests.platform.hub.contexts.test_core_pull_task import CoreOrg, core_org
from tests.platform.hub.coordinator.support import lead
from tests.platform.hub.coordinator.test_coordinator import (
    HEAD,
    NUMBER,
    _driver,
    _ended,
    _helper,
    _hinted,
    _jobs,
    _main_sessions,
    _now,
    _on,
    _post,
    _pull,
    _review,
    _session,
    _state,
    _sweep,
    _tied,
    _turn,
)
from tests.platform.hub.coordinator.test_coordinator_timing import LINKS, OPERATIONS, RED, _timed
from tests.platform.hub.coordinator.test_leads import _test_run, _wrote
from tests.platform.hub.operations.support import Ops
from tests.platform.hub.quiet import quiet
from tests.platform.hub.tasks.support import audit_rows

__all__ = ["CoreOrg", "core_org"]
MINUTE = timedelta(minutes=1)
HUNG = machine.FIX_WAIT + MINUTE

pytestmark = pytest.mark.usefixtures("leads")


def _online(ops: Ops, at: datetime) -> None:
    for device in (ops.device, ops.scene.other_device):
        ops.desk.online(device, seen=at)


def _order(ops: Ops, task: str) -> machine.Order:
    order = _state(ops, task).order
    assert order is not None
    return order


def _reasons(ops: Ops) -> list[str]:
    rows = audit_rows(ops.desk, "task.mode_driver")
    return [row[3]["reason"] for row in rows if row[0] == "hub" and "reason" in row[3]]


def _operation(ops: Ops, session: str, kind: str, state: str, *, at: datetime, error: str | None = None) -> None:
    """An operation of the session, created and ended at `at`."""
    ops.desk.execute(
        "INSERT INTO hub.operation (id, org_id, wg_id, task_id, session_id, device_id, actor_id, type, state,"
        " error_code, created_at, finished_at) SELECT %s, org_id, wg_id, task_id, id, %s, owner_id, %s, %s, %s, %s, %s"
        " FROM hub.session WHERE id = %s",
        *(str(uuid7()), str(ops.device.id), kind, state, error, at, at, session),
    )


def _in_a_turn(ops: Ops, *, conflict: bool = False) -> tuple[str, str, datetime]:
    """A task whose head has a Review 1 with defects while the turn of its session, begun at the returned time, runs:
    the fix is not ordered before the end of that turn, and the job of a `conflict` waits for it. The session pushed
    the head when the turn began, so the turn works on this pull request (`store.Touches.on`)."""
    task, session = _on(ops)
    now = _now(ops)
    # both links are of the hub's clock: one of the database's time, which is later, would be a sign of work
    repo = _pull(ops, task, repo=_tied(ops, task, now), **({"mergeable": "conflict"} if conflict else {}))
    _wrote(ops, task, session, repo, number=NUMBER, at=now)
    _review(ops, repo, 1, "defects", comment=None, at=now, record=(task, session))
    _ended(ops, session, "working", now)
    _online(ops, now)
    _sweep(ops, now)
    order = _state(ops, task).order
    if conflict:
        assert order is not None
        assert (order.kind, order.parked) == (machine.CONFLICT, True)
    else:
        assert (order, _state(ops, task).wait_reason) == (None, machine.TURN_OPEN)
    return task, session, now


@pytest.mark.parametrize("conflict", [False, True], ids=["the fix comes after the turn", "a parked job"])
def test_a_session_whose_turn_hangs_is_replaced(ops: Ops, conflict: bool) -> None:
    """Red on the old state: nothing ended the turn, so the fix was never ordered and the parked job never handed."""
    task, session, now = _in_a_turn(ops, conflict=conflict)
    before = _state(ops, task).order
    _online(ops, now + machine.FIX_WAIT - MINUTE)
    _sweep(ops, now + machine.FIX_WAIT - MINUTE)
    assert _main_sessions(ops, task) == [(session, "working", None)]
    _online(ops, now + HUNG)
    _sweep(ops, now + HUNG)
    old, new = _main_sessions(ops, task)
    assert (old[:2], new[1:]) == ((session, "stopped"), ("requested", "platform_open_pull"))
    order = _order(ops, task)
    assert (order.kind, order.parked, str(order.woken)) == (
        machine.CONFLICT if conflict else machine.FIX_REVIEW,
        False,
        new[0],
    )
    assert before is None or before.id == order.id
    assert _reasons(ops)[-1] == machine.TURN_HUNG
    # the new session starts with its own time: the next passes replace nothing
    _online(ops, now + HUNG + MINUTE)
    _sweep(ops, now + HUNG + MINUTE)
    assert len(_main_sessions(ops, task)) == 2


@pytest.mark.parametrize(
    "sign", ["test run", "subagent", "waiting subagent", "ended operation", "model request", "push", "quota", "offline"]
)
def test_a_turn_with_a_sign_of_work_or_a_reason_to_wait_never_hangs(ops: Ops, sign: str) -> None:
    task, session, now = _in_a_turn(ops, conflict=True)
    recent, later = now + timedelta(minutes=30), now + HUNG
    _online(ops, later)
    if sign == "test run":
        _test_run(ops, session, now)
    elif sign == "subagent":
        _helper(ops, session, now)
    elif sign == "waiting subagent":
        _helper(ops, session, now, state="requested")
    elif sign == "ended operation":
        _operation(ops, session, "github.get_checks", "succeeded", at=recent)
    elif sign == "model request":
        ops.desk.execute(
            "INSERT INTO hub.usage_counter (session_id, cost_basis, updated_at) VALUES (%s, 'provider', %s)",
            *(session, recent),
        )
    elif sign == "push":
        [(repo,)] = ops.desk.rows("SELECT repo_id::text FROM hub.core_pull WHERE number = %s", NUMBER)
        _wrote(ops, task, session, repo, number=NUMBER, at=recent)
    elif sign == "quota":
        ops.desk.execute("UPDATE hub.session SET wait_until = %s WHERE id = %s", later + MINUTE, session)
    else:
        ops.desk.offline(ops.device)
    _sweep(ops, later)
    assert _main_sessions(ops, task) == [(session, "working", None)]
    assert _order(ops, task).parked


@pytest.mark.parametrize("conflict", [False, True], ids=["no job", "a job of the time the hub led"])
def test_a_workgroup_the_hub_does_not_lead_keeps_a_turn_that_hangs(ops: Ops, conflict: bool) -> None:
    """Red on the old state for the job: it keeps the setting of its order, and the session was replaced by it."""
    task, session, now = _in_a_turn(ops, conflict=conflict)
    lead(ops.desk, enabled=False)
    _online(ops, now + HUNG)
    _sweep(ops, now + HUNG)
    assert _main_sessions(ops, task) == [(session, "working", None)]


def test_a_parked_job_is_named_so_and_never_overdue(ops: Ops, published: MemoryPublisher) -> None:
    """Red on the old state: it was audited `undelivered` after 15 minutes, though nobody could hand it over yet. Its
    device is told once the turn ended, and the time of its delivery begins then."""
    task, session, now = _in_a_turn(ops, conflict=True)
    for minutes in (16, 46):
        published.clear()
        _sweep(ops, now + timedelta(minutes=minutes))
        assert _hinted(published) == []
    assert (_order(ops, task).overdue, _reasons(ops)) == (False, [machine.PARKED])
    ended = now + timedelta(minutes=50)
    _ended(ops, session, "idle", ended)
    published.clear()
    _sweep(ops, ended + MINUTE)
    assert _hinted(published) == [str(ops.device.id)]
    _sweep(ops, ended + timedelta(minutes=14))
    assert _reasons(ops) == [machine.PARKED]
    _sweep(ops, ended + timedelta(minutes=17))
    assert _reasons(ops) == [machine.PARKED, "undelivered"]


def test_a_job_a_running_turn_does_not_take_names_that_turn(ops: Ops) -> None:
    """Red on the old state: a review job beside a turn that hangs was `undelivered` after 15 minutes, and nothing said
    why it waits until the turn counted as hung after two hours."""
    task, session = _on(ops)
    _pull(ops, task)
    now = _now(ops)
    _session(ops, session, "idle")
    _sweep(ops, now)
    assert _order(ops, task).kind == machine.REVIEW_1
    _ended(ops, session, "working", now + MINUTE)
    for minutes, held in ((10, None), (17, machine.SESSION_BUSY), (60, machine.SESSION_BUSY)):
        _online(ops, now + timedelta(minutes=minutes))
        _sweep(ops, now + timedelta(minutes=minutes))
        order = _order(ops, task)
        assert (order.delivered_at, order.held) == (None, held), minutes
    assert [reason for reason in _reasons(ops) if reason in machine.TAKE_HOLDS] == [machine.SESSION_BUSY]
    _ended(ops, session, "idle", now + timedelta(minutes=61))
    _online(ops, now + timedelta(minutes=62))
    _sweep(ops, now + timedelta(minutes=62))
    assert _order(ops, task).held is None
    assert _main_sessions(ops, task) == [(session, "idle", None)]


def test_a_turn_is_named_only_while_the_hub_leads(ops: Ops) -> None:
    task, session = _on(ops)
    _pull(ops, task)
    now = _now(ops)
    _session(ops, session, "idle")
    _sweep(ops, now)
    _ended(ops, session, "working", now + MINUTE)
    lead(ops.desk, enabled=False)
    _sweep(ops, now + timedelta(minutes=17))
    assert _order(ops, task).held is None


def _reviewing(ops: Ops) -> tuple[str, str, datetime]:
    """A task whose session got the job of Review 1 at the returned time, with its turn over."""
    task, session = _on(ops)
    _pull(ops, task)
    now = _now(ops)
    _session(ops, session, "idle")
    _sweep(ops, now)
    [job] = _jobs(ops)
    assert _post(ops, job["id"], session).status_code == 200
    _turn(ops, session)
    return task, session, now


def test_a_review_that_waits_for_a_device_is_no_running_one(ops: Ops) -> None:
    """Red on the old state: four hours after the job a second review was ordered beside the one that still waited."""
    task, session, now = _reviewing(ops)
    job = _order(ops, task)
    helper = _helper(ops, session, now + MINUTE, state="requested")
    for hours in (1, 5):
        _sweep(ops, now + timedelta(hours=hours))
        state = _state(ops, task)
        assert state.wait_reason == machine.REVIEW_WAITS_DEVICE
        assert _order(ops, task).id == job.id
    assert _reasons(ops).count(machine.REVIEW_WAITS_DEVICE) == 1
    # its four hours begin with its first turn
    began = now + timedelta(hours=5, minutes=30)
    _ended(ops, helper, "working", began)
    ops.desk.execute("UPDATE hub.session SET first_working_at = %s WHERE id = %s", began, helper)
    _sweep(ops, began + machine.REVIEW_WAIT - MINUTE)
    assert (_state(ops, task).wait_reason, _order(ops, task).id) == (machine.REVIEW_RUNNING, job.id)
    _sweep(ops, began + machine.REVIEW_WAIT + MINUTE)
    assert (_order(ops, task).kind, _order(ops, task).id != job.id, _state(ops, task).tries) == ("review_1", True, 2)


def test_a_review_a_limit_refused_is_no_try(ops: Ops) -> None:
    """Red on the old state: after two refusals the run counted as lost, though no review ever ran; and the wait for the
    next order was named `review_running`."""
    task, session, now = _reviewing(ops)
    at = now
    for refusals in (1, 2, 3):
        job = _order(ops, task)
        assert job.delivered_at is not None
        at = max(at, job.delivered_at) + timedelta(seconds=30)
        _operation(ops, session, "subagent.request", "denied", at=at, error="limit_exceeded")
        # the wait grows with each refusal: 15, 30, 60 minutes
        grown = timedelta(minutes=15 * 2 ** (refusals - 1))
        later = at + grown + MINUTE
        _sweep(ops, at + MINUTE)
        waits = _state(ops, task)
        assert (waits.wait_reason, _order(ops, task).id) == (machine.REVIEW_REFUSED, job.id)
        assert waits.wait_until is not None
        assert job.delivered_at + grown <= waits.wait_until < later
        assert _reasons(ops).count(machine.REVIEW_REFUSED) == refusals
        _sweep(ops, later)
        order = _order(ops, task)
        assert (order.kind, order.id != job.id, order.rested) == ("review_1", True, refusals)
        assert _state(ops, task).tries == 1
        ops.desk.execute(
            "UPDATE hub.task_mode SET driver_state = jsonb_set(driver_state, '{order}', (driver_state -> 'order')"
            " || jsonb_build_object('delivered_at', driver_state -> 'order' -> 'at', 'session_id', %s::text))"
            " WHERE task_id = %s",
            *(session, task),
        )
        at = later


def test_a_review_that_was_refused_a_subagent_of_its_own_is_a_try(ops: Ops) -> None:
    """Its review ran and ended without a verdict, so the run counts, and after the last try the job `ask` comes. Red on
    the old state: the refusal of its lane was taken for one of the review itself, and the job never reached `ask`."""
    task, session, at = _reviewing(ops)
    for kind in ("review_1", machine.ASK):
        reviewer = _helper(ops, session, at + MINUTE)
        _operation(ops, reviewer, "subagent.request", "denied", at=at + 2 * MINUTE, error="limit_exceeded")
        _ended(ops, reviewer, "stopped", at + 3 * MINUTE)
        _sweep(ops, at + 4 * MINUTE)
        assert _state(ops, task).wait_reason != machine.REVIEW_REFUSED
        at += timedelta(minutes=30)
        _sweep(ops, at)
        order = _order(ops, task)
        assert (order.kind, order.rested) == (kind, 0)
        if kind == "review_1":
            assert _state(ops, task).tries == 2
            ops.desk.execute(
                "UPDATE hub.task_mode SET driver_state = jsonb_set(driver_state, '{order}', (driver_state -> 'order')"
                " || jsonb_build_object('delivered_at', driver_state -> 'order' -> 'at', 'session_id', %s::text))"
                " WHERE task_id = %s",
                *(session, task),
            )
    assert machine.REVIEW_REFUSED not in _reasons(ops)


def test_a_refusal_just_after_the_delivery_still_counts_at_the_end_of_the_longest_wait(ops: Ops) -> None:
    """Red on the old state: the refusal was read for `REVIEW_WAIT` only, so a pass right after the longest wait of a
    job did not see it and counted a try."""
    task, session, now = _reviewing(ops)
    _operation(ops, session, "subagent.request", "denied", at=now + MINUTE, error="limit_exceeded")
    with transaction(ops.hub.pool) as connection:
        for minutes, read in ((2, 1), (14, 1), (17, 0)):
            found = store.working_of(connection, UUID(task), now + machine.REVIEW_WAIT + timedelta(minutes=minutes))
            assert len(found.refused) == read, minutes


def _gave_verdict(ops: Ops, session: str, now: datetime) -> str:
    """A review subagent on the test's device that gave its verdict and rests since two minutes after `now`."""
    helper = _helper(ops, session, now)
    ops.desk.execute("UPDATE hub.session SET device_id = %s WHERE id = %s", str(ops.device.id), helper)
    _ended(ops, helper, "working", now)
    _operation(ops, helper, "review.verdict", "succeeded", at=now + MINUTE)
    _ended(ops, helper, "idle", now + 2 * MINUTE)
    return helper


def test_a_finished_review_another_writer_holds_is_left_to_the_next_pass(ops: Ops) -> None:
    """Red on the old state: the pass waited for the row while it held the global audit lock."""
    task, session = _on(ops)
    _pull(ops, task)
    now = _now(ops)
    held, free = _gave_verdict(ops, session, now), _gave_verdict(ops, session, now)
    later = now + 2 * MINUTE + DELIVERY_BOUND + MINUTE
    _online(ops, later)

    def states() -> dict[str, str]:
        rows = ops.desk.rows("SELECT id::text, state FROM hub.session WHERE task_id = %s AND depth > 0", task)
        return {str(row[0]): str(row[1]) for row in rows}

    with transaction(ops.hub.pool) as other:
        other.execute("SELECT 1 FROM hub.session WHERE id = %s FOR NO KEY UPDATE", (held,))
        _sweep(ops, later)
        assert states() == {held: "idle", free: "stopping"}
    _sweep(ops, later + MINUTE)
    assert states()[held] == "stopping"


@pytest.mark.parametrize("part", ["finished", "end"])
def test_a_failure_to_end_the_reviews_undoes_no_decision(ops: Ops, monkeypatch: pytest.MonkeyPatch, part: str) -> None:
    """It belongs to no pull request (`given.KEY`, `failing`): the job of the pass is kept, the next pass ends them."""
    task, session = _on(ops)
    _pull(ops, task)
    now = _now(ops)
    helper = _gave_verdict(ops, session, now)
    _session(ops, session, "idle")
    later = now + 2 * MINUTE + DELIVERY_BOUND + MINUTE
    _online(ops, later)

    def broken(*_args: Any, **_values: Any) -> Any:
        raise RuntimeError("an invented failure")

    def state() -> str:
        return str(ops.desk.rows("SELECT state FROM hub.session WHERE id = %s", helper)[0][0])

    with monkeypatch.context() as patched:
        patched.setattr(given, part, broken)
        _sweep(ops, later)
    order, failed = _order(ops, task), _driver(ops, task)[failing.FAILED]
    assert (order.kind, state()) == ("review_1", "idle")
    assert {key: (entry["count"], entry["error"]) for key, entry in failed.items()} == {given.KEY: (1, "RuntimeError")}
    _sweep(ops, later + MINUTE)
    assert (_order(ops, task).id, state()) == (order.id, "stopping")
    assert failing.FAILED not in _driver(ops, task)


@pytest.mark.parametrize("open_", [True, False], ids=["open", "just ended"])
def test_no_review_ends_while_its_parent_instructs_a_subagent(ops: Ops, open_: bool) -> None:
    """The hub cannot read which subagent an instruction is for, so none of that parent ends until it was taken."""
    task, session = _on(ops)
    _pull(ops, task)
    now = _now(ops)
    helper = _gave_verdict(ops, session, now)
    told = now + DELIVERY_BOUND
    if open_:
        _test_run(ops, session, told, "subagent.instruct")
    else:
        _operation(ops, session, "subagent.instruct", "succeeded", at=told)
    for later, state in ((told + 3 * MINUTE, "idle"), (told + DELIVERY_BOUND + MINUTE, "stopping")):
        _online(ops, later)
        _sweep(ops, later)
        [(found,)] = ops.desk.rows("SELECT state FROM hub.session WHERE id = %s", helper)
        assert found == ("idle" if open_ else state)


SESSIONS, OF_TASK = 20_000, 400
"""Ended sessions of other tasks, and finished review subagents of the measured one, beside the operations and links of
`test_coordinator_timing` (`RED`, `OPERATIONS`, `LINKS`)."""


@pytest.mark.timing
def test_the_reads_of_a_task_that_hangs_or_ends_reviews_stay_below_the_maximum(
    ops: Ops, owner: psycopg.Connection[Any], migrated_db: HubDatabase
) -> None:
    """The four reads of ADR-4700, each in every one of `CALLS` calls (ADR-1191 section 6): whether nothing of the task
    shows work (`store.hung`, `_NO_SIGN`), the refused requests of the task (`_REFUSED`), the reviews to end
    (`given._FINISHED`) and when a session first worked (`store._FIRST_WORKED`). The measured task has `OPERATIONS`
    ended operations, `OF_TASK` review subagents and as many links; beside it lie `SESSIONS` sessions, `RED` operations
    and `LINKS` links of other tasks."""
    task, session, now = _in_a_turn(ops, conflict=True)
    later = now + HUNG
    owner.execute(
        "INSERT INTO hub.session (id, task_id, org_id, wg_id, owner_id, device_id, depth, state, created_at)"
        " SELECT gen_random_uuid(), gen_random_uuid(), org_id, wg_id, owner_id, device_id, 0, 'stopped', created_at"
        " FROM hub.session, generate_series(1, %s) WHERE id = %s",
        (SESSIONS, session),
    )
    for _ in range(OF_TASK):
        _gave_verdict(ops, session, now - timedelta(hours=1))
    for whose, count in (("gen_random_uuid()", RED), ("s.task_id", OPERATIONS)):
        owner.execute(
            "INSERT INTO hub.operation (id, org_id, wg_id, task_id, session_id, device_id, actor_id, type, state,"
            f" created_at, finished_at) SELECT gen_random_uuid(), s.org_id, s.wg_id, {whose}, s.id, s.device_id,"
            " s.owner_id, 'github.push', 'succeeded', %s, %s FROM hub.session s, generate_series(1, %s) n"
            " WHERE s.id = %s",
            (now, now, count, session),
        )
    owner.execute(
        "INSERT INTO hub.core_pull_task (id, org_id, repo_id, number, task_id, source, at)"
        " SELECT gen_random_uuid(), l.org_id, l.repo_id, 1000 + n, gen_random_uuid(), 'title', now()"
        " FROM (SELECT org_id, repo_id FROM hub.core_pull_task WHERE task_id = %s LIMIT 1) l, generate_series(1, %s) n",
        (task, LINKS),
    )
    ops.desk.execute("UPDATE hub.session SET active_at = %s WHERE task_id = %s", now, task)
    _online(ops, later)
    quiet(migrated_db, "hub.session", "hub.session_transition", "hub.operation", "hub.core_pull_task")
    pool, task_id = ops.hub.pool, UUID(task)

    def hangs() -> None:
        with transaction(pool) as connection:
            assert store.hung(connection, store.newest_main(connection, task_id), later)

    def refused() -> None:
        with transaction(pool) as connection:
            assert connection.execute(store._REFUSED, (task_id, now - machine.REVIEW_WAIT)).fetchall() == []

    def finished() -> None:
        with transaction(pool) as connection:
            assert len(given.finished(connection, task_id, later)) == given.LIMIT

    ops.desk.execute("UPDATE hub.session SET first_working_at = %s WHERE id = %s", now, session)

    def worked() -> None:
        with transaction(pool) as connection:
            assert store.first_worked(connection, UUID(session)) == now

    _timed(
        (
            ("hung (_NO_SIGN)", hangs, lambda: None),
            ("_REFUSED", refused, lambda: None),
            ("given.finished (_FINISHED)", finished, lambda: None),
            ("first_worked (_FIRST_WORKED)", worked, lambda: None),
        )
    )


@pytest.mark.parametrize("case", ["finished", "young", "no verdict", "works", "operation", "offline"])
def test_a_review_that_gave_its_verdict_is_ended(ops: Ops, case: str) -> None:
    """Red on the old state: it stayed `idle` and counted for the live sessions of its task."""
    task, session = _on(ops)
    _pull(ops, task)
    now = _now(ops)
    helper = _helper(ops, session, now)
    ops.desk.execute("UPDATE hub.session SET device_id = %s WHERE id = %s", str(ops.device.id), helper)
    _ended(ops, helper, "working", now)
    if case != "no verdict":
        _operation(ops, helper, "review.verdict", "succeeded", at=now + MINUTE)
    if case != "works":
        _ended(ops, helper, "idle", now + 2 * MINUTE)
    if case == "operation":
        _test_run(ops, helper, now + MINUTE)
    later = now + 2 * MINUTE + DELIVERY_BOUND + (-MINUTE if case == "young" else MINUTE)
    _online(ops, later)
    if case == "offline":
        ops.desk.offline(ops.device)
    _sweep(ops, later)
    [(state,)] = ops.desk.rows("SELECT state FROM hub.session WHERE id = %s", helper)
    assert state == ("stopping" if case == "finished" else "working" if case == "works" else "idle")
    assert _state(ops, task).head == HEAD
