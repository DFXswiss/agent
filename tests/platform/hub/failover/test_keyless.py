"""U-HUB-failover (ADR-940 section 2): a monitor runs only on a device that holds the workgroup key epochs its sealed
check and newest state name, while an online device holds them. The scheduler counts a device without them as one
without the keys for an active monitor's task, and the failover pass moves a resting monitor session off such a device
to one that holds them - never a run in flight, never a working session, and not at all while no online device holds
them (monitor #1635 on 2026-12-18)."""

from __future__ import annotations

import secrets
from typing import Any
from uuid import UUID

from agent_hub.failover import keyless
from agent_hub.monitor import keys
from agent_hub.monitor import store as monitors
from agent_hub.monitorops import placement
from agent_hub.sessions.effects import Effects
from agent_runner.monitor import seal
from tests.platform.hub.failover.test_outdated import _monitor_on, _monitor_sweep, _old, _prompted, _runs
from tests.platform.hub.failover.test_sweep import context, mains, routed, sweep, two, working
from tests.platform.hub.orgs.support import Actor
from tests.platform.hub.tasks.support import Desk

__all__ = ["two"]

EPOCH = 4242
"""An epoch of the workgroup key that only the devices a test gives a wrap hold."""


def _sealed(desk: Desk, task: str, epoch: int, kind: str = "check", ref: str = "") -> bytes:
    """A part sealed by the runner's own code (`agent_runner.monitor.seal.seal`) under `epoch`."""
    value = {"state": None} if kind == "state" else {"interpreter": "python3", "salt": "", "script": ""}
    return seal.seal(secrets.token_bytes(32), epoch, value, kind=kind, wg_id=desk.wg, task_id=task, ref=ref)


def _wrap(desk: Desk, device: Actor, epoch: int = EPOCH) -> None:
    desk.execute(
        "INSERT INTO hub.key_wrap (scope, scope_id, epoch, recipient_id, wrap, wrapped_by, sig, created_at)"
        " VALUES ('wg', %s, %s, %s, %s, %s, %s, %s)",
        desk.wg,
        epoch,
        device.id,
        b"wrap",
        device.id,
        bytes(64),
        desk.hub.clock(),
    )


def _check(desk: Desk, task: str, session: str, epoch: int = EPOCH) -> None:
    """Version 1 of the task's check, sealed under `epoch`."""
    desk.execute(
        "INSERT INTO hub.monitor_check (task_id, version, sealed, sha256, size, set_by_session, set_at)"
        " VALUES (%s, 1, %s, %s, 1, %s, %s)",
        task,
        _sealed(desk, task, epoch),
        "0" * 64,
        session,
        desk.hub.clock(),
    )


def _resting_monitor(desk: Desk) -> tuple[str, str]:
    """A monitor task whose main session rests on the scene's device, with a published check sealed under `EPOCH`."""
    task, lost = working(desk)
    desk.transition(lost, "idle")
    _monitor_on(desk, task, check_version=1)
    _check(desk, task, lost)
    return task, lost


def _handle(desk: Desk, task: str) -> bool:
    """`keyless.handle` of the task, directly (the conditions it checks again under the lock)."""
    online = context(desk).config.device_online_seconds
    with desk.hub.pool.connection() as connection, connection.transaction():
        return keyless.handle(connection, UUID(task), desk.hub.clock(), online, Effects())


def _due(desk: Desk, connection: Any) -> list[UUID]:
    return keyless.due(connection, desk.hub.clock(), context(desk).config.device_online_seconds)


def _place(desk: Desk, task: str) -> bool:
    online = context(desk).config.device_online_seconds
    with desk.hub.pool.connection() as connection, connection.transaction():
        return placement.place(connection, UUID(task), desk.hub.clock(), online_seconds=online, effects=Effects())


def test_the_hub_reads_the_runner_s_head_and_the_active_rule_of_the_store() -> None:
    """The hub's reading of the head follows the runner's format, and its active rule is the store's."""
    assert keys.MAGIC == seal.MAGIC
    task = "01a289db-0000-7000-8000-000000000001"
    for epoch in (1, 7, 2**31):
        sealed = seal.seal(bytes(32), epoch, {"state": 1}, kind="state", wg_id=task, task_id=task, ref=task)
        assert keys.epoch_of(sealed) == seal.epoch_of(sealed) == epoch
        assert keys.epoch_of(memoryview(sealed)) == epoch
    assert keys.epoch_of(None) is None
    assert keys.epoch_of(b"mon1\x00") is None
    assert keys.epoch_of(b"nope" + bytes(4)) is None
    assert keys.ACTIVE == monitors.ACTIVE


def test_the_needed_epochs_are_the_check_s_and_the_newest_ok_state_s_while_the_monitor_may_run(two: Desk) -> None:
    task, lost = _resting_monitor(two)
    now = two.hub.clock()
    with two.hub.pool.connection() as connection:
        assert keys.needed(connection, task) == {EPOCH}
    insert = (
        "INSERT INTO hub.monitor_run (id, task_id, session_id, device_id, check_version, state, timeout_s, ordered_at,"
        " started_at, ended_at, reported_at, operations, hits, state_sealed)"
        " VALUES (gen_random_uuid(), %s, %s, %s, 1, %s, 60, %s, %s, %s, %s, 0, 0, %s)"
    )
    device = two.scene.device.id
    two.execute(insert, task, lost, device, "ok", now, now, now, now, _sealed(two, task, 3, "state", lost))
    two.hub.clock.advance(1)
    later = two.hub.clock()
    two.execute(insert, task, lost, device, "ok", later, later, later, later, _sealed(two, task, 5, "state", lost))
    two.execute(insert, task, lost, device, "error", later, later, later, later, None)
    both = [two.scene.device.id, two.scene.other_device.id]
    with two.hub.pool.connection() as connection:
        assert keys.needed(connection, task) == {EPOCH, 5}  # only the newest successful run's state
        assert keys.needed(connection, UUID(int=0)) == frozenset()
        _wrap(two, two.scene.other_device, 5)
        assert keys.lacking(connection, two.wg, both, {EPOCH, 5}) == set(both)
        _wrap(two, two.scene.other_device)
        assert keys.lacking(connection, two.wg, both, {EPOCH, 5}) == {device}
        assert keys.lacking(connection, two.wg, [device], frozenset()) == set()
        assert keys.lacking(connection, two.wg, [], {EPOCH}) == set()
    two.execute("UPDATE hub.task_mode SET state = 'off' WHERE task_id = %s", task)
    with two.hub.pool.connection() as connection:
        assert keys.needed(connection, task) == frozenset()  # the mode off: nothing needs the epochs


def test_a_resting_monitor_session_on_a_device_without_the_epoch_continues_where_it_is_held(two: Desk) -> None:
    device, other = two.scene.device, two.scene.other_device
    task, lost = _resting_monitor(two)
    _wrap(two, other)
    with two.hub.pool.connection() as connection:
        assert _due(two, connection) == [UUID(task)]
    assert sweep(two) == 1
    successor = mains(two, task)[1]
    assert mains(two, task)[0][:4] == (lost, "stopped", "device_failed", device.id)
    assert successor[1:] == ("requested", None, other.id, lost)
    two.walk(successor[0], "vm_assigning", "prompt_delivering", "idle", device=other)
    _monitor_sweep(two)
    assert _runs(two, task) == [(other.id, "ordered")]
    assert sweep(two) == 0


def test_a_pending_prompt_moves_with_the_session(two: Desk) -> None:
    """A resting session with a pending prompt: its successor is the prompt's (`failover.successor`)."""
    other = two.scene.other_device
    task, lost = _resting_monitor(two)
    event = _prompted(two, task)
    _wrap(two, other)
    assert _handle(two, task)
    successor = mains(two, task)[1]
    assert successor[1:] == ("requested", None, other.id, lost)
    assert [prompt.event_id for prompt in routed(two, task)[successor[0]].pending] == [event]


def test_without_an_online_device_that_holds_the_epoch_the_session_stays(two: Desk) -> None:
    """Neither device holds it: the scheduler judges as before, and such a choice does not help. The only holder
    offline, or no other candidate at all: the same. The runs keep naming `key_missing` there, and the session can
    still publish its check again."""
    device, other = two.scene.device, two.scene.other_device
    task, lost = _resting_monitor(two)
    with two.hub.pool.connection() as connection:
        assert _due(two, connection) == []  # no holder: no lock and no scheduler turn
    assert sweep(two) == 0
    assert not _handle(two, task)  # the scheduler chose a device without the epoch
    two.offline(other)
    assert not _handle(two, task)  # no candidate
    _wrap(two, other)
    with two.hub.pool.connection() as connection:
        assert _due(two, connection) == []  # the holder is offline
    assert not _handle(two, task)
    assert mains(two, task) == [(lost, "idle", None, device.id, None)]
    _monitor_sweep(two)
    assert _runs(two, task) == [(device.id, "ordered")]


def test_a_run_in_flight_a_working_session_or_no_due_work_is_never_cut(two: Desk) -> None:
    device, other = two.scene.device, two.scene.other_device
    task, lost = _resting_monitor(two)
    _wrap(two, other)
    _monitor_sweep(two)
    assert _runs(two, task) == [(device.id, "ordered")]
    with two.hub.pool.connection() as connection:
        assert _due(two, connection) == []
    assert not _handle(two, task)  # a run in flight
    two.execute(
        "UPDATE hub.monitor_run SET state = 'error', error_code = 'key_missing', reported_at = %s WHERE task_id = %s",
        two.hub.clock(),
        task,
    )
    two.execute("UPDATE hub.monitor SET last_started_at = %s WHERE task_id = %s", two.hub.clock(), task)
    with two.hub.pool.connection() as connection:
        assert _due(two, connection) == []  # nothing due and no wake
    assert not _handle(two, task)  # nothing due and no wake: no work for the session
    two.execute("UPDATE hub.monitor SET last_started_at = NULL WHERE task_id = %s", task)
    two.transition(lost, "working")
    assert not _handle(two, task)  # a working session
    assert mains(two, task) == [(lost, "working", None, device.id, None)]


def test_a_session_where_the_epoch_is_held_or_a_closed_task_stays(two: Desk) -> None:
    device = two.scene.device
    task, lost = _resting_monitor(two)
    _wrap(two, two.scene.other_device)
    two.execute("UPDATE hub.task SET state = 'closed', closed_at = now() WHERE id = %s", task)
    assert not _handle(two, task)  # closed
    two.execute("UPDATE hub.task SET state = 'idle', closed_at = NULL WHERE id = %s", task)
    _wrap(two, device)
    assert sweep(two) == 0
    assert not _handle(two, task)  # its device holds the epoch
    assert mains(two, task) == [(lost, "idle", None, device.id, None)]


def test_the_monitor_s_placement_takes_a_device_that_holds_the_epoch_while_one_is_online(two: Desk) -> None:
    other = two.scene.other_device
    task, lost = _resting_monitor(two)
    two.transition(lost, "stopped")
    assert _place(two, task)
    assert mains(two, task)[1][3] is not None  # no device holds it: placed as before, never waiting for one

    task, lost = _resting_monitor(two)
    _wrap(two, other)
    two.transition(lost, "stopped")
    assert _place(two, task)
    assert mains(two, task)[1][1:4] == ("requested", None, other.id)


def test_a_monitor_with_a_chosen_model_is_placed_only_where_its_model_runs(two: Desk) -> None:
    """The only holder does not run the task's chosen model: the monitor's placement judges it as every placement of
    a main session does (KONZEPT E-65) - it counts as no holder, and the session goes where the model runs."""
    device, other = two.scene.device, two.scene.other_device
    task, lost = _resting_monitor(two)
    _wrap(two, other)
    two.execute("UPDATE hub.task SET model_id = 'claude-opus-5-5', model_by_role = false WHERE id = %s", task)
    two.execute(
        "UPDATE hub.device SET features = array_append(array_remove(features, 'task.model'), 'task.model')"
        " WHERE id = %s",
        device.id,
    )
    two.execute("UPDATE hub.device SET features = array_remove(features, 'task.model') WHERE id = %s", other.id)
    two.transition(lost, "stopped")
    assert _place(two, task)
    assert mains(two, task)[1][1:4] == ("requested", None, device.id)


def test_a_holder_the_move_may_not_take_counts_as_none(two: Desk) -> None:
    """The session rests on an organization's own device and only a platform device holds the epochs: a move off an
    organization's device stays within the organization (`load.elsewhere`), so the task is not due and takes no lock."""
    other = two.scene.other_device
    task, _lost = _resting_monitor(two)
    _wrap(two, other)
    with two.hub.pool.connection() as connection:
        assert _due(two, connection) == [UUID(task)]  # an organization's device of the same organization: it may
    two.execute("UPDATE hub.device SET kind = 'platform', owner_org = NULL WHERE id = %s", other.id)
    with two.hub.pool.connection() as connection:
        assert _due(two, connection) == []


def test_a_holder_the_scheduler_cannot_choose_counts_as_none(two: Desk) -> None:
    """The only holder runs below the minimum runner version: the monitor is neither moved nor kept waiting for it -
    its placement takes the device without the epoch, as without any holder."""
    device, other = two.scene.device, two.scene.other_device
    task, lost = _resting_monitor(two)
    _wrap(two, other)
    _old(two, other)
    with two.hub.pool.connection() as connection:
        assert _due(two, connection) == []
    assert sweep(two) == 0
    assert mains(two, task) == [(lost, "idle", None, device.id, None)]
    two.transition(lost, "stopped")
    assert _place(two, task)
    assert mains(two, task)[1][1:4] == ("requested", None, device.id)
