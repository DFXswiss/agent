"""U-HUB-operations (ADR-4686, KONZEPT E-106): what a subagent on another device waits for, as its parent's device reads
it in `remote_children[].wait` (`agent_hub.sessions.child_wait`)."""

from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta
from typing import Any, cast
from uuid import UUID

import pytest

from agent_hub.crypto.encoding import format_time
from agent_hub.sessions import child_wait, job_end, work
from agent_hub.sessions.effects import Effects
from agent_hub.sessions.taskstate import HUB, lock_task
from agent_hub.sessions.transitions import lock_session, record
from agent_hub.stream.publish import MemoryPublisher
from tests.platform.hub.operations.support import Ops
from tests.platform.hub.operations.test_remote_children import _remote_child, _route, _state, reconciled
from tests.platform.hub.tasks.support import frames

NOW = datetime(2026, 12, 31, 12, 0, tzinfo=UTC)
STOPPED = NOW - timedelta(minutes=5)
SINCE = NOW - timedelta(minutes=30)
DUE = NOW + timedelta(minutes=3)
LATER = NOW + timedelta(hours=2)
RATE, LOGIN, BILLING = "model_rate_limit", "model_authentication_failed", "model_billing_error"
MISSING, USED_UP = "model_access_unavailable", "model_quota_exhausted"


def _wait(reason: str, since: datetime, until: datetime | None = None) -> dict[str, str]:
    found = {"reason": reason, "since": format_time(since)}
    return found if until is None else {**found, "until": format_time(until)}


@pytest.mark.parametrize(
    ("state", "stop", "retry", "order", "expected"),
    [
        ("idle", RATE, DUE, None, _wait(RATE, STOPPED, DUE)),
        # the time just passed: the turn starts within the minute; passed longer ago, no continuation is known
        ("idle", RATE, NOW - timedelta(seconds=59), None, _wait(RATE, STOPPED, NOW - timedelta(seconds=59))),
        ("idle", RATE, NOW - timedelta(seconds=60), None, _wait(RATE, STOPPED)),
        ("suspended", RATE, None, None, _wait(RATE, STOPPED)),
        ("idle", LOGIN, DUE, MISSING, _wait(LOGIN, STOPPED)),
        ("idle", RATE, DUE, MISSING, _wait(MISSING, SINCE)),
        ("idle", RATE, DUE, USED_UP, _wait(RATE, STOPPED, DUE)),
        ("suspended", None, None, MISSING, _wait(MISSING, SINCE)),
        ("suspended", None, None, USED_UP, _wait(USED_UP, SINCE, LATER)),
        # nothing the hub knows: a resting child on the access it holds, a turn the platform does not continue, a
        # child that rests, and one that works
        ("idle", None, None, USED_UP, None),
        ("idle", BILLING, None, None, None),
        ("idle", None, None, None, None),
        ("suspended", None, None, None, None),
        ("working", RATE, DUE, MISSING, None),
    ],
)
def test_the_wait_of_a_child_between_two_turns(
    state: str, stop: str | None, retry: datetime | None, order: str | None, expected: dict[str, str] | None
) -> None:
    ordered = (None, None, None) if order is None else (order, SINCE, LATER)
    found = (stop, None if stop is None else STOPPED, retry, *ordered, None)
    assert child_wait.wait_of(state, found, NOW) == expected


@pytest.mark.parametrize("state", ["stopping", "stopped", "idle"])
def test_only_an_end_that_waits_for_a_job_names_it(state: str) -> None:
    """ADR-088 amendment PR-5819."""
    kept = work.meaning(work.WAIT, work.Wait(work.RUNNING_JOB, SINCE))
    nothing = (None,) * 6
    expected = _wait("running_job", SINCE) if state == "stopping" else None
    assert child_wait.wait_of(state, (*nothing, kept), NOW) == expected
    for other in (None, work.meaning(work.REST), work.meaning(work.WAIT, work.Wait(work.QUOTA_WAIT, SINCE))):
        assert child_wait.wait_of(state, (*nothing, other), NOW) is None


def _end_job_done(ops: Ops, task: str, child: str) -> datetime:
    """The hub ends the child because its job is done, in the transition itself; its time."""
    effects, now = Effects(), ops.hub.clock()
    with ops.hub.pool.connection() as connection, connection.transaction():
        found, session = lock_task(connection, UUID(task)), lock_session(connection, child)
        assert found is not None
        assert session is not None
        record(
            connection,
            found,
            session,
            "stopping",
            job_end.REASON,
            at=now,
            received_at=now,
            actor=HUB,
            effects=effects,
        )
    effects.flush()
    [(received,)] = ops.desk.rows(
        "SELECT received_at FROM hub.session_transition WHERE session_id = %s ORDER BY seq DESC LIMIT 1", child
    )
    return cast(datetime, received)


def test_an_end_that_waits_for_a_job_is_named_to_the_parent_and_to_people(ops: Ops, published: MemoryPublisher) -> None:
    """ADR-088 amendment PR-5819: cause and beginning stand in the child's row, in its frame and in the device state of
    its parent from the order on; the task does not wait with it. A stop that takes the reason away ends the wait."""
    task, parent, request, child = _remote_child(ops)
    other = ops.scene.other_device
    _route(ops, request, child, "accepted", other)
    for state in ("vm_assigning", "working", "idle"):
        ops.outbox.statuses(ops.outbox.transition(ops.outbox.position(other) + 1, child, state), device=other)
    before = ops.desk.task(task)
    published.clear()
    since = _end_job_done(ops, task, child)
    named = {"kind": "wait", "cause": "running_job", "since": format_time(since)}
    row = ops.desk.session(child)
    assert (row["state"], row["meaning"]) == ("stopping", named)
    assert [frame["session"]["meaning"] for frame in frames(published, "session")] == [named]
    assert ops.device.id in reconciled(published)  # the parent's device reads it at once
    [entry] = _state(ops, ops.device)["remote_children"]
    assert (entry["state"], entry["wait"]) == ("stopping", _wait("running_job", since))
    assert (ops.desk.task(task)["state"], ops.desk.task(task).get("waits")) == (before["state"], before.get("waits"))

    stop = ops.decide(parent, "subagent.stop")[0]
    published.clear()
    assert _route(ops, stop, child)[0][1] == "ok"
    ends = {"kind": "end", "cause": None, "since": None}
    assert ops.desk.session(child)["meaning"] == ends
    assert [frame["session"]["meaning"] for frame in frames(published, "session")] == [ends]
    [entry] = _state(ops, ops.device)["remote_children"]
    assert (entry["state"], "wait" in entry) == ("stopping", False)


def test_the_parents_device_reads_what_a_remote_child_waits_for(ops: Ops, published: MemoryPublisher) -> None:
    """The device state and its hints are checked against the contracts by the test clients."""
    _task, _parent, request, child = _remote_child(ops)
    other = ops.scene.other_device
    _route(ops, request, child, "accepted", other)

    def report(state: str, reason: str | None = None) -> None:
        seq = ops.outbox.position(other) + 1
        answer = ops.outbox.statuses(ops.outbox.transition(seq, child, state, reason), device=other)
        assert answer == [(seq, "ok", None)]

    def listed() -> dict[str, Any]:
        [entry] = _state(ops, ops.device)["remote_children"]
        assert entry["session_id"] == child
        return dict(entry)

    report("vm_assigning")
    report("working")
    assert "wait" not in listed()
    published.clear()
    report("idle", RATE)
    assert ops.device.id in reconciled(published)  # its parent's device reads the state again at once
    [(stopped,)] = ops.desk.rows(
        "SELECT received_at FROM hub.session_transition WHERE session_id = %s ORDER BY seq DESC LIMIT 1", child
    )
    assert (listed()["state"], listed()["wait"]) == ("idle", _wait(RATE, stopped))
    due = ops.hub.clock() + timedelta(minutes=5)
    ops.desk.execute("UPDATE hub.session SET retry_wait_until = %s WHERE id = %s", due, child)
    assert listed()["wait"] == _wait(RATE, stopped, due)
    # its credential is gone: the missing access since its beginning, no next try
    since = ops.hub.clock()
    ops.desk.execute(
        "INSERT INTO hub.session_access (session_id, seq, wait, cause, applied, decided_at)"
        " VALUES (%s, 1, %s, %s, false, %s) ON CONFLICT (session_id) DO UPDATE SET seq = session_access.seq + 1,"
        " kind = NULL, source = NULL, key = NULL, wait = EXCLUDED.wait, cause = EXCLUDED.cause, applied = false,"
        " decided_at = EXCLUDED.decided_at",
        child,
        json.dumps({"until": format_time(since + timedelta(minutes=15)), "dfx_choice": False}),
        json.dumps({"trigger": "timer", "reason": MISSING, "since": format_time(since)}),
        since,
    )
    assert listed()["wait"] == _wait(MISSING, since)
    report("suspended")
    assert (listed()["state"], listed()["wait"]) == ("suspended", _wait(MISSING, since))
    # the next turn ends the wait
    report("resuming")
    report("working")
    assert "wait" not in listed()


def test_a_plain_rest_of_a_remote_child_names_no_wait_and_tells_nobody(ops: Ops, published: MemoryPublisher) -> None:
    """Also the listing of a child whose runner reports no reason of a refusal: the hub names nothing it does not
    know."""
    _task, _parent, request, child = _remote_child(ops)
    other = ops.scene.other_device
    _route(ops, request, child, "accepted", other)
    for state in ("vm_assigning", "working"):
        seq = ops.outbox.position(other) + 1
        ops.outbox.statuses(ops.outbox.transition(seq, child, state), device=other)
    published.clear()
    seq = ops.outbox.position(other) + 1
    ops.outbox.statuses(ops.outbox.transition(seq, child, "idle"), device=other)
    assert ops.device.id not in reconciled(published)
    [entry] = _state(ops, ops.device)["remote_children"]
    assert entry["state"] == "idle"
    assert "wait" not in entry
