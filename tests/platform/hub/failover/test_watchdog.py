"""U-HUB-failover (HOT-51 point 2, ADR-368): every transitional session state has a maximum duration. A session that
stays longer - on 2026-12-01 a task sat 7.5 hours `starting` with its session `resuming` and two prompts unanswered -
is ended by the hub's watchdog (`failed`/`stalled`, its device told to reconcile) and started again by the platform
with its unanswered instructions; a stop that never ends is ended `stopped`. A session whose device is away is the
device failure's, a local session is never watched."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import Any

import pytest

from agent_hub.failover import jobs as failover_jobs
from agent_hub.failover import watchdog
from agent_hub.sessions import prompts
from agent_hub.sessions.effects import Effects
from agent_hub.stream.publish import MemoryPublisher
from tests.platform.hub.tasks.support import Desk, audit_rows, hints

START_CHAIN = ("vm_assigning", "vm_ready", "sandbox_ready", "agent_starting", "prompt_delivering")


def context(desk: Desk) -> Any:
    return desk.hub.app.state.hub


def run(desk: Desk) -> int:
    return watchdog.run(context(desk))


def mains(desk: Desk, task: str) -> list[tuple[str, str, str | None, str | None]]:
    """`(session, state, state_reason, recovery_cause)` of the task's main sessions, oldest first."""
    return [
        (str(row[0]), row[1], row[2], row[3])
        for row in desk.rows(
            "SELECT id, state, state_reason, recovery_cause FROM hub.session WHERE task_id = %s AND depth = 0"
            " ORDER BY created_at, id",
            task,
        )
    ]


def reconciled(published: MemoryPublisher) -> list[str]:
    """The devices that got the hint `reconcile`."""
    return [
        str(item.audience.id)
        for item in published.items()
        if item.audience.kind == "device" and item.frame == watchdog.RECONCILE_HINT
    ]


def keep_online(desk: Desk) -> None:
    desk.online(desk.scene.device)
    desk.online(desk.scene.other_device)


def test_the_job_is_registered() -> None:
    assert [job.name for job in failover_jobs.JOBS] == ["failover.sweep", "failover.watchdog"]
    assert failover_jobs.JOBS[1].interval_seconds == failover_jobs.WATCHDOG_SECONDS
    assert set(watchdog.MAX_SECONDS) == {"requested", *START_CHAIN, "resuming", "stopping"}


@pytest.mark.parametrize("state", ["requested", *START_CHAIN, "resuming"])
def test_a_state_that_does_not_end_is_ended_and_started_again(
    desk: Desk, published: MemoryPublisher, state: str
) -> None:
    task, first = desk.started()
    if state == "resuming":
        desk.walk(first, "vm_assigning", "prompt_delivering", "working", "idle", "suspended")
        desk.hub.clock.advance(1)
        desk.prompt(desk.scene.writer, task)
        desk.prompt(desk.scene.writer, task)
    if state != "requested":
        desk.transition(first, state)
    desk.hub.clock.advance(watchdog.MAX_SECONDS[state] - 1)
    keep_online(desk)
    assert run(desk) == 0
    assert desk.session(first)["state"] == state
    desk.hub.clock.advance(1)
    keep_online(desk)
    published.clear()
    assert run(desk) == 1
    found = mains(desk, task)
    assert found[0][1:3] == ("failed", "stalled")
    assert found[1][1:] == ("requested", None, "stalled")
    assert (desk.task(task)["state"], desk.task(task)["state_reason"]) == ("scheduling", "recovering")
    assert reconciled(published) == [desk.session(first)["device_id"]]
    assert hints(published, kind="session.start") == []  # the attempt waits for its time
    [failed] = audit_rows(desk, "session.failed")
    assert (failed[0], failed[2], failed[3]["reason"]) == ("hub", first, "stalled")
    assert [row[3]["cause"] for row in audit_rows(desk, "session.recovered")] == ["stalled"]
    with desk.hub.pool.connection() as connection:
        routed = prompts.routing(connection, [task])
    assert [p.event_id for p in routed[found[1][0]].pending] == [
        str(row[0])
        for row in desk.rows("SELECT id FROM hub.event WHERE task_id = %s AND kind = 'prompt' ORDER BY scope_seq", task)
    ]
    # the device's late report of the ended session is refused, nothing changes
    assert run(desk) == 0


def test_a_stop_that_does_not_end_is_ended(desk: Desk, published: MemoryPublisher) -> None:
    task, first = desk.started()
    desk.walk(first, "vm_assigning", "prompt_delivering", "working")
    response = desk.scene.writer.browser.post(f"/v1/sessions/{first}/control", json={"action": "stop"})
    assert response.status_code == 200, response.text
    assert desk.session(first)["state"] == "stopping"
    desk.hub.clock.advance(watchdog.MAX_SECONDS["stopping"])
    keep_online(desk)
    published.clear()
    assert run(desk) == 1
    assert mains(desk, task) == [(first, "stopped", "stalled", None)]
    assert desk.task(task)["state"] == "idle"
    assert reconciled(published) == [desk.session(first)["device_id"]]


def test_what_is_not_watched(desk: Desk) -> None:
    """A working session, a session waiting for a device (not placed), a local session, an interrupted session and a
    session whose device is offline: the watchdog leaves them alone."""
    working_task, working = desk.started()
    desk.walk(working, "vm_assigning", "prompt_delivering", "working")
    _local_task, local = desk.started()
    desk.execute("UPDATE hub.session SET local_session = true WHERE id = %s", local)
    _interrupted_task, interrupted = desk.started()
    desk.execute("UPDATE hub.session SET interrupted_at = created_at WHERE id = %s", interrupted)
    _waiting_task, waiting = desk.started()
    desk.execute("UPDATE hub.session SET device_id = NULL WHERE id = %s", waiting)
    desk.hub.clock.advance(max(watchdog.MAX_SECONDS.values()) + 1)
    keep_online(desk)
    assert run(desk) == 0
    desk.offline(desk.scene.device)
    desk.offline(desk.scene.other_device)
    _gone_task, gone = desk.started()
    desk.hub.clock.advance(max(watchdog.MAX_SECONDS.values()) + 1)
    assert run(desk) == 0
    assert desk.task(working_task)["state"] == "working"
    assert all(desk.session(item)["state"] != "failed" for item in (local, interrupted, waiting, gone))


def test_a_session_another_writer_holds_or_that_moved_on_is_left(desk: Desk) -> None:
    task, first = desk.started()
    desk.transition(first, "vm_assigning")
    desk.hub.clock.advance(watchdog.MAX_SECONDS["vm_assigning"])
    keep_online(desk)
    effects = Effects()
    with desk.hub.pool.connection() as holder, holder.transaction():
        holder.execute("SELECT 1 FROM hub.session WHERE id = %s FOR UPDATE", (first,))
        with desk.hub.pool.connection() as connection, connection.transaction():
            assert not watchdog.handle(connection, task, first, desk.hub.clock(), effects)
    with desk.hub.pool.connection() as holder, holder.transaction():
        holder.execute("SELECT 1 FROM hub.task WHERE id = %s FOR UPDATE", (task,))
        with desk.hub.pool.connection() as connection, connection.transaction():
            assert not watchdog.handle(connection, task, first, desk.hub.clock(), effects)
    desk.transition(first, "prompt_delivering")  # it moved on: the age is new
    with desk.hub.pool.connection() as connection, connection.transaction():
        assert not watchdog.handle(connection, task, first, desk.hub.clock(), effects)
    assert desk.session(first)["state"] == "prompt_delivering"


def test_a_stalled_child_is_ended_without_an_attempt(desk: Desk) -> None:
    task, first = desk.started()
    desk.walk(first, "vm_assigning", "prompt_delivering", "working")
    child = "01900000-0000-7000-8000-00000000c41e"
    desk.execute(
        "INSERT INTO hub.session (id, task_id, org_id, wg_id, owner_id, device_id, parent_session_id, depth, state,"
        " agent_kind, created_at) SELECT %s, task_id, org_id, wg_id, owner_id, device_id, id, 1, 'requested',"
        " agent_kind, created_at FROM hub.session WHERE id = %s",
        child,
        first,
    )
    desk.hub.clock.advance(watchdog.MAX_SECONDS["requested"])
    keep_online(desk)
    assert run(desk) == 1
    assert desk.rows("SELECT state, state_reason FROM hub.session WHERE id = %s", child) == [("failed", "stalled")]
    assert len(mains(desk, task)) == 1
    assert desk.task(task)["state"] == "working"


def test_overdue() -> None:
    now = datetime(2026, 12, 1, 18, 0, tzinfo=UTC)
    limit = timedelta(seconds=watchdog.MAX_SECONDS["prompt_delivering"])
    assert watchdog.overdue("prompt_delivering", now - limit, now)
    assert not watchdog.overdue("prompt_delivering", now - limit + timedelta(seconds=1), now)
    assert not watchdog.overdue("working", now - timedelta(days=1), now)  # no transitional state
