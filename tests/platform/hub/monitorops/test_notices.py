"""U-HUB-monitorops notices: a monitor's notices to its owner's hosted orchestrator (ADR-940 section 7, P3;
`agent_hub.monitorops.notices`, `signals`, the section `monitor` and `PUT /v1/device/monitor/notices/{notice}`)."""

from __future__ import annotations

import secrets
import uuid
from collections.abc import Iterator
from datetime import timedelta
from typing import Any

import pytest

from agent_hub.audit.chain import ACTING_AGENT
from agent_hub.crypto.ids import uuid7
from agent_hub.device import signals as device_signals
from agent_hub.monitorops import notices, signals
from tests.platform.hub.monitor.test_monitor import _alerts, _checked, _now, _on, _report, _run, _section
from tests.platform.hub.operations.support import Ops
from tests.platform.hub.orgs.support import new_id
from tests.platform.hub.tasks.support import audit_rows


def _orchestrator(ops: Ops) -> str:
    """A hosted orchestrator of the writer (the owner of every task of `ops`) with a working main session on the
    device; its session."""
    task, session = ops.session()
    ops.desk.execute(
        "INSERT INTO hub.hosted_orchestrator_task (task_id, user_id, created_at, number) VALUES (%s, %s, now(), 1)",
        task,
        ops.scene.writer.id,
    )
    return session


def _notices(ops: Ops, task: str) -> list[tuple[str, Any]]:
    rows = ops.desk.rows(
        "SELECT event, delivered_at FROM hub.monitor_notice WHERE task_id = %s ORDER BY ordered_at, id", task
    )
    return [(row[0], row[1]) for row in rows]


def _put(ops: Ops, notice: str, carried: list[str] | None = None, device: Any = None) -> Any:
    body = {"notices": [notice] if carried is None else carried}
    return ops.fleet.client(device or ops.device).put(f"/v1/device/monitor/notices/{notice}", json=body)


def _insert(ops: Ops, task: str, event: str, at: Any, owner: str | None = None) -> str:
    """A notice ordered at `at` (as `notices.order` writes it)."""
    notice = str(uuid7())
    ops.desk.execute(
        "INSERT INTO hub.monitor_notice (id, task_id, owner_id, event, ordered_at) VALUES (%s, %s, %s, %s, %s)",
        notice,
        task,
        owner or ops.scene.writer.id,
        event,
        at,
    )
    return notice


def test_a_brake_without_an_orchestrator_orders_no_notice(ops: Ops) -> None:
    now = _now(ops)
    task, _session = _on(ops)
    _checked(ops, task)
    run = _run(ops, task, now)
    assert _report(ops, task, run, outcome="error", error_code="exit_nonzero", hits=[]).status_code == 200
    assert _alerts(ops, task) == ["degraded"]  # the in-app notification and its push tell the owner
    assert _notices(ops, task) == []  # nothing piles up for an orchestrator that may never come
    orchestrator = _orchestrator(ops)
    assert _report(ops, task, _run(ops, task, now + timedelta(seconds=60))).status_code == 200  # recovered
    [listed] = _section(ops)["notices"]
    assert (listed["task_id"], listed["event"], listed["session_id"]) == (task, "recovered", orchestrator)
    assert isinstance(listed["task_number"], int)
    assert _section(ops, ops.scene.other_device)["notices"] == []  # not the orchestrator's device
    assert _put(ops, listed["notice_id"], device=ops.scene.other_device).status_code == 404
    assert _put(ops, str(uuid7())).status_code == 404
    assert _put(ops, listed["notice_id"], [str(uuid7())]).status_code == 404  # the path is not among the notices
    delivered = _put(ops, listed["notice_id"])
    assert delivered.status_code == 200, delivered.text
    assert _put(ops, listed["notice_id"]).status_code == 200  # a repeat changes nothing
    assert _section(ops)["notices"] == []
    [row] = audit_rows(ops.desk, "monitor.notice")
    detail = {"notice_id": listed["notice_id"], "event": "recovered", "delivery_id": listed["notice_id"]}
    assert (row[0], row[3]) == ("device", {**detail, "superseded": 0})
    stale = _insert(ops, task, "stale", now + timedelta(seconds=90))
    # a newer main session of the orchestrator on another device: this device's older one serves nothing
    ops.desk.execute(
        "INSERT INTO hub.session SELECT (jsonb_populate_record(NULL::hub.session, to_jsonb(s)"
        " || jsonb_build_object('id', %s::uuid, 'created_at', s.created_at + interval '1 second',"
        " 'device_id', %s::uuid))).* FROM hub.session s WHERE s.id = %s",
        str(uuid7()),
        ops.scene.other_device.id,
        orchestrator,
    )
    assert _section(ops)["notices"] == []
    ops.desk.execute(
        "UPDATE hub.session SET state = 'stopped' WHERE task_id = (SELECT task_id FROM hub.session WHERE id = %s)",
        orchestrator,
    )
    assert _section(ops)["notices"] == []  # its session is not live: the notice waits
    assert _section(ops, ops.scene.other_device)["notices"] == []
    assert _put(ops, stale).status_code == 404  # no live orchestrator session takes a report


def test_an_owner_s_notices_are_listed_newest_per_task_and_delivered_by_one_report(ops: Ops) -> None:
    now = _now(ops)
    first, _one = _on(ops)
    second, _two = _on(ops)
    orchestrator = _orchestrator(ops)
    stale = _insert(ops, first, "stale", now - timedelta(seconds=30))
    recovered = _insert(ops, first, "recovered", now - timedelta(seconds=20))
    degraded = _insert(ops, second, "degraded", now - timedelta(seconds=10))
    foreign = _insert(ops, second, "stale", now - timedelta(seconds=5), owner=ops.scene.reader.id)
    listed = _section(ops)["notices"]
    assert [(item["notice_id"], item["event"]) for item in listed] == [(recovered, "recovered"), (degraded, "degraded")]
    assert {item["session_id"] for item in listed} == {orchestrator}
    assert _put(ops, degraded, [recovered, degraded, foreign]).status_code == 404  # notices of two owners
    assert _put(ops, degraded, [recovered, degraded, str(uuid7())]).status_code == 404  # an unknown notice
    delivered = _put(ops, degraded, [recovered, degraded])
    assert delivered.status_code == 200, delivered.text
    assert [at is not None for _event, at in _notices(ops, first)] == [True, True]  # the stale one was superseded
    assert _section(ops)["notices"] == []
    rows = sorted(row[3]["notice_id"] for row in audit_rows(ops.desk, "monitor.notice"))
    assert rows == sorted([recovered, degraded])
    details = {row[3]["notice_id"]: row[3] for row in audit_rows(ops.desk, "monitor.notice")}
    assert (details[recovered]["superseded"], details[degraded]["superseded"]) == (1, 0)
    assert {detail["delivery_id"] for detail in details.values()} == {degraded}
    assert stale not in details
    [row] = ops.desk.rows("SELECT delivered_at FROM hub.monitor_notice WHERE id = %s", foreign)
    assert row[0] is None  # another owner's notice is untouched
    assert _put(ops, foreign).status_code == 404  # its owner has no hosted orchestrator


def _deliver_wake(ops: Ops, task: str, now: Any) -> None:
    run = _run(ops, task, now)
    hit = {"digest": "A" * 42 + "A", "fingerprint": "B" * 42 + "A", "severity": "warn"}
    wake = _report(ops, task, run, hits=[hit]).json()["wake_id"]
    assert ops.fleet.client(ops.device).put(f"/v1/device/tasks/{task}/monitor/wakes/{wake}", json={}).status_code == 200


def _ended(ops: Ops, task: str, at: Any) -> uuid.UUID | None:
    with ops.hub.pool.connection() as connection, connection.transaction():
        return notices.turn_ended(connection, uuid.UUID(task), at)


def test_the_end_of_a_turn_after_a_wake_is_told_once(ops: Ops) -> None:
    now = _now(ops)
    task, _session = _on(ops)
    _checked(ops, task)
    _orchestrator(ops)
    assert _ended(ops, task, now) is None  # no wake, no prompt of the orchestrator
    _deliver_wake(ops, task, now)
    later = _now(ops) + timedelta(seconds=1)
    assert _ended(ops, task, later) is not None
    assert _ended(ops, task, later + timedelta(seconds=1)) is None  # told already
    assert [event for event, _at in _notices(ops, task)] == ["turn_end"]
    assert _ended(ops, new_id(), later) is None  # no monitor


def _wake(ops: Ops, task: str, now: Any, key: str = "A") -> tuple[str, Any]:
    """A wake ordered by a run's new hit `key`, not delivered yet; its ID and its order time."""
    hit = {"digest": key * 42 + "A", "fingerprint": "B" * 42 + "A", "severity": "warn"}
    wake = _report(ops, task, _run(ops, task, now), hits=[hit]).json()["wake_id"]
    [row] = ops.desk.rows("SELECT ordered_at FROM hub.monitor_wake WHERE id = %s", wake)
    return wake, row[0]


def _state(ops: Ops, task: str, state: str, at: Any) -> None:
    """The task's state `state` since `at`, with its transition (as `taskstate._write_state` writes it)."""
    ops.desk.execute("UPDATE hub.task SET state = %s, state_reason = NULL WHERE id = %s", state, task)
    ops.desk.execute(
        "INSERT INTO hub.task_transition (task_id, seq, state, reason, at, by_id) VALUES (%s,"
        " (SELECT COALESCE(MAX(seq), 0) + 1 FROM hub.task_transition WHERE task_id = %s), %s, NULL, %s, NULL)",
        task,
        task,
        state,
        at,
    )


def _delivered(ops: Ops, task: str, wake: str) -> int:
    return int(ops.fleet.client(ops.device).put(f"/v1/device/tasks/{task}/monitor/wakes/{wake}", json={}).status_code)


def test_a_turn_that_ends_before_the_wake_s_report_is_told_once(ops: Ops) -> None:
    """The device reports a wake after its prompt; the turn it started ends first (a short turn, a late report): the
    end finds no start, the report orders the notice - exactly one."""
    now = _now(ops)
    task, _session = _on(ops)
    _checked(ops, task)
    _orchestrator(ops)
    _state(ops, task, "idle", now - timedelta(seconds=30))  # idle since before the wake
    wake, ordered_at = _wake(ops, task, now)
    _state(ops, task, "working", ordered_at + timedelta(milliseconds=10))  # the wake's prompt starts a turn
    _state(ops, task, "idle", ordered_at + timedelta(milliseconds=20))  # and it ends before the report
    assert _ended(ops, task, ordered_at + timedelta(milliseconds=20)) is None  # the end finds no start yet
    assert _delivered(ops, task, wake) == 200
    assert [event for event, _at in _notices(ops, task)] == ["turn_end"]
    [listed] = _section(ops)["notices"]
    assert (listed["task_id"], listed["event"]) == (task, "turn_end")
    assert _delivered(ops, task, wake) == 200  # a repeat of the report changes nothing
    assert _ended(ops, task, _now(ops) + timedelta(seconds=5)) is None  # a later look at that end: told already
    assert [event for event, _at in _notices(ops, task)] == ["turn_end"]


def test_a_wake_reported_while_its_turn_runs_or_before_it_starts_orders_no_notice(ops: Ops) -> None:
    now = _now(ops)
    task, _session = _on(ops)
    _checked(ops, task)
    _orchestrator(ops)
    _state(ops, task, "idle", now - timedelta(seconds=30))
    wake, ordered_at = _wake(ops, task, now)
    assert _delivered(ops, task, wake) == 200  # idle since before the wake: its turn has not ended
    assert _notices(ops, task) == []
    later, ordered_later = _wake(ops, task, now + timedelta(seconds=200), key="C")
    _state(ops, task, "idle", ordered_later + timedelta(milliseconds=10))
    _state(ops, task, "working", ordered_later + timedelta(milliseconds=20))
    assert _delivered(ops, task, later) == 200  # its turn runs: the end will tell it
    assert _notices(ops, task) == []
    assert ordered_at < ordered_later


def _agent(ops: Ops, user: str, session: str | None) -> str:
    """An active agent of `user`, of the session `session` (none without)."""
    created = new_id()
    ops.desk.execute(
        "INSERT INTO hub.agent (id, user_id, kem_pub, sig_pub, state, bundle_ct, label_ct, claim_hash, created_at,"
        " expires_at, confirmed_at, claimed_at, session_id, device_id, device_sig) VALUES (%s, %s, %s, %s, 'active',"
        " %s, %s, %s, now() - interval '1 second', now() + interval '10 minutes', now(), now(), %s, %s, %s)",
        created,
        user,
        secrets.token_bytes(32),
        secrets.token_bytes(32),
        secrets.token_bytes(140),
        secrets.token_bytes(80),
        secrets.token_bytes(32),
        session,
        None if session is None else ops.scene.device.id,
        None if session is None else secrets.token_bytes(64),
    )
    return created


@pytest.fixture
def bound(ops: Ops) -> Iterator[None]:
    previous = device_signals.bound()
    device_signals.bind(ops.hub.app.state.hub)
    yield
    signals.wait()
    device_signals._context.pop("hub", None)
    if previous is not None:
        device_signals.bind(previous)


def test_the_orchestrator_s_prompt_and_the_signal_of_an_ended_turn(ops: Ops, bound: None) -> None:
    task, _session = _on(ops)
    _checked(ops, task)
    orchestrator = _orchestrator(ops)
    agent = _agent(ops, ops.scene.writer.id, orchestrator)
    other = _agent(ops, ops.scene.reader.id, None)
    # another member's own hosted orchestrator, whose agent prompts the writer's monitor: never the owner's
    foreign_task, foreign_session = ops.session()
    ops.desk.execute(
        "INSERT INTO hub.hosted_orchestrator_task (task_id, user_id, created_at, number) VALUES (%s, %s, now(), 1)",
        foreign_task,
        ops.scene.reader.id,
    )
    foreign = _agent(ops, ops.scene.reader.id, foreign_session)
    now = _now(ops)
    with ops.hub.pool.connection() as connection, connection.transaction():
        assert not notices.asked(connection, uuid.UUID(task), now)  # no acting agent
        for acting, expected in ((other, False), (foreign, False), (new_id(), False), (agent, True)):
            token = ACTING_AGENT.set(uuid.UUID(acting))
            try:
                assert notices.asked(connection, uuid.UUID(task), now) is expected
            finally:
                ACTING_AGENT.reset(token)
    signals.on_task_state("task.state", {"task_id": uuid.UUID(task), "state": "working"})  # no end of a turn
    signals.wait()
    assert _notices(ops, task) == []
    signals.on_task_state("task.state", {"task_id": uuid.UUID(task), "state": "idle"})
    signals.wait()
    assert [event for event, _at in _notices(ops, task)] == ["turn_end"]
    [listed] = _section(ops)["notices"]
    assert listed["event"] == "turn_end"
    signals.on_task_state("task.state", {"task_id": uuid.UUID(task), "state": "idle"})
    signals.wait()
    assert len(_notices(ops, task)) == 1  # told once per start


def test_the_signal_does_nothing_without_a_bound_context_or_a_monitor(ops: Ops, bound: None) -> None:
    signals.on_task_state("task.state", {"task_id": uuid.UUID(new_id()), "state": "idle"})  # no monitor
    signals.wait()
    device_signals._context.pop("hub", None)
    signals.on_task_state("task.state", {"task_id": uuid.UUID(new_id()), "state": "idle"})
    assert signals._pending == []


def test_a_failure_of_the_look_is_logged(ops: Ops, caplog: pytest.LogCaptureFixture) -> None:
    class Broken:
        pool = ops.hub.pool

        @staticmethod
        def clock() -> Any:
            raise RuntimeError("no clock")

    signals.run(Broken(), uuid.UUID(new_id()))
    assert "could not be ordered" in caplog.text

    class Closed:
        class pool:
            closed = True

    signals.run(Closed(), uuid.UUID(new_id()))


def test_devices_of_a_notice(ops: Ops) -> None:
    with ops.hub.pool.connection() as connection:
        assert notices.devices_of(connection, uuid.UUID(new_id())) == []
