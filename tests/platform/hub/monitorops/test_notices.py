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
from agent_hub.device import signals as device_signals
from agent_hub.monitorops import notices, signals
from tests.platform.hub.monitor.test_monitor import _checked, _now, _on, _report, _run, _section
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


def _put(ops: Ops, notice: str, device: Any = None) -> Any:
    return ops.fleet.client(device or ops.device).put(f"/v1/device/monitor/notices/{notice}", json={})


def test_a_brake_orders_a_notice_that_waits_for_the_orchestrator(ops: Ops) -> None:
    now = _now(ops)
    task, _session = _on(ops)
    _checked(ops, task)
    run = _run(ops, task, now)
    assert _report(ops, task, run, outcome="error", error_code="exit_nonzero", hits=[]).status_code == 200
    assert [event for event, _at in _notices(ops, task)] == ["degraded"]
    assert _section(ops)["notices"] == []  # the owner has no hosted orchestrator: the notice waits
    orchestrator = _orchestrator(ops)
    [listed] = _section(ops)["notices"]
    assert (listed["task_id"], listed["event"], listed["session_id"]) == (task, "degraded", orchestrator)
    assert isinstance(listed["task_number"], int)
    assert _section(ops, ops.scene.other_device)["notices"] == []  # not the orchestrator's device
    assert _put(ops, listed["notice_id"], ops.scene.other_device).status_code == 404
    assert _put(ops, new_id()).status_code == 404
    delivered = _put(ops, listed["notice_id"])
    assert delivered.status_code == 200, delivered.text
    assert _put(ops, listed["notice_id"]).status_code == 200  # a repeat changes nothing
    assert _section(ops)["notices"] == []
    [row] = audit_rows(ops.desk, "monitor.notice")
    assert (row[0], row[3]) == ("device", {"notice_id": listed["notice_id"], "event": "degraded"})
    ops.desk.execute("UPDATE hub.session SET state = 'stopped' WHERE id = %s", orchestrator)
    assert _report(ops, task, _run(ops, task, now + timedelta(seconds=60))).status_code == 200  # recovered
    assert _section(ops)["notices"] == []  # its session is not live: the notice waits
    assert [event for event, _at in _notices(ops, task)] == ["degraded", "recovered"]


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
    assert _ended(ops, task, now) is None  # no wake, no prompt of the orchestrator
    _deliver_wake(ops, task, now)
    later = _now(ops) + timedelta(seconds=1)
    assert _ended(ops, task, later) is not None
    assert _ended(ops, task, later + timedelta(seconds=1)) is None  # told already
    assert [event for event, _at in _notices(ops, task)] == ["turn_end"]
    assert _ended(ops, new_id(), later) is None  # no monitor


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
    now = _now(ops)
    with ops.hub.pool.connection() as connection, connection.transaction():
        assert not notices.asked(connection, uuid.UUID(task), now)  # no acting agent
        for acting, expected in ((other, False), (new_id(), False), (agent, True)):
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
