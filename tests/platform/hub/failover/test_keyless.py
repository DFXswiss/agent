"""U-HUB-failover (ADR-940 section 2): a monitor runs only on a device that holds the workgroup key epochs its sealed
check and newest state name. The scheduler counts a device without them as one without the keys for a monitor task,
and the failover pass moves a resting monitor session off such a device to one that holds them - never a run in
flight, and not at all while no device holds them (monitor #1635 on 2026-12-18)."""

from __future__ import annotations

import struct
from uuid import UUID

from agent_hub.failover import keyless
from agent_hub.monitor import keys
from agent_hub.monitorops import placement
from agent_hub.sessions.effects import Effects
from tests.platform.hub.failover.test_outdated import _monitor_on, _monitor_sweep, _runs
from tests.platform.hub.failover.test_sweep import context, mains, sweep, two, working
from tests.platform.hub.orgs.support import Actor
from tests.platform.hub.tasks.support import Desk

__all__ = ["two"]

EPOCH = 4242
"""An epoch of the workgroup key that only the devices a test gives a wrap hold."""


def _sealed(epoch: int) -> bytes:
    """A sealed monitor part of `epoch` (its head as `agent_runner.monitor.seal.seal` writes it)."""
    return keys.MAGIC + struct.pack(">I", epoch) + bytes(28)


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
        _sealed(epoch),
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


def test_the_epoch_of_a_sealed_part_is_read_from_its_plain_head() -> None:
    assert keys.epoch_of(_sealed(7)) == 7
    assert keys.epoch_of(memoryview(_sealed(2**31))) == 2**31
    assert keys.epoch_of(None) is None
    assert keys.epoch_of(b"mon1\x00") is None
    assert keys.epoch_of(b"nope" + struct.pack(">I", 7)) is None


def test_the_needed_epochs_are_the_check_s_and_the_newest_ok_state_s(two: Desk) -> None:
    task, lost = _resting_monitor(two)
    now = two.hub.clock()
    with two.hub.pool.connection() as connection:
        assert keys.needed(connection, task) == {EPOCH}
    insert = (
        "INSERT INTO hub.monitor_run (id, task_id, session_id, device_id, check_version, state, timeout_s, ordered_at,"
        " started_at, ended_at, reported_at, operations, hits, state_sealed)"
        " VALUES (gen_random_uuid(), %s, %s, %s, 1, %s, 60, %s, %s, %s, %s, 0, 0, %s)"
    )
    two.execute(insert, task, lost, two.scene.device.id, "ok", now, now, now, now, _sealed(3))
    two.hub.clock.advance(1)
    later = two.hub.clock()
    two.execute(insert, task, lost, two.scene.device.id, "ok", later, later, later, later, _sealed(5))
    two.execute(insert, task, lost, two.scene.device.id, "error", later, later, later, later, None)
    with two.hub.pool.connection() as connection:
        assert keys.needed(connection, task) == {EPOCH, 5}  # only the newest successful run's state
        assert keys.needed(connection, UUID(int=0)) == frozenset()
        _wrap(two, two.scene.other_device, 5)
        assert keys.lacking(connection, two.wg, [two.scene.device.id, two.scene.other_device.id], {EPOCH, 5}) == {
            two.scene.device.id,
            two.scene.other_device.id,
        }
        _wrap(two, two.scene.other_device)
        assert keys.lacking(connection, two.wg, [two.scene.device.id, two.scene.other_device.id], {EPOCH, 5}) == {
            two.scene.device.id
        }
        assert keys.lacking(connection, two.wg, [two.scene.device.id], frozenset()) == set()


def test_a_resting_monitor_session_on_a_device_without_the_epoch_continues_where_it_is_held(two: Desk) -> None:
    device, other = two.scene.device, two.scene.other_device
    task, lost = _resting_monitor(two)
    _wrap(two, other)
    with two.hub.pool.connection() as connection:
        assert keyless.due(connection) == [UUID(task)]
    assert sweep(two) == 1
    successor = mains(two, task)[1]
    assert mains(two, task)[0][:4] == (lost, "stopped", "device_failed", device.id)
    assert successor[1:] == ("requested", None, other.id, lost)
    two.walk(successor[0], "vm_assigning", "prompt_delivering", "idle", device=other)
    _monitor_sweep(two)
    assert _runs(two, task) == [(other.id, "ordered")]
    assert sweep(two) == 0


def test_without_a_device_that_holds_the_epoch_the_session_stays(two: Desk) -> None:
    """The runs keep naming `key_missing` there, and the session can still publish its check again."""
    device = two.scene.device
    task, lost = _resting_monitor(two)
    assert sweep(two) == 0
    assert mains(two, task) == [(lost, "idle", None, device.id, None)]
    _monitor_sweep(two)
    assert _runs(two, task) == [(device.id, "ordered")]


def test_a_run_in_flight_is_never_cut(two: Desk) -> None:
    device, other = two.scene.device, two.scene.other_device
    task, lost = _resting_monitor(two)
    _monitor_sweep(two)
    assert _runs(two, task) == [(device.id, "ordered")]
    _wrap(two, other)
    with two.hub.pool.connection() as connection:
        assert keyless.due(connection) == []
    assert sweep(two) == 0
    assert mains(two, task) == [(lost, "idle", None, device.id, None)]


def test_a_session_on_a_device_that_holds_the_epoch_stays(two: Desk) -> None:
    device = two.scene.device
    task, lost = _resting_monitor(two)
    _wrap(two, device)
    _wrap(two, two.scene.other_device)
    assert sweep(two) == 0
    assert mains(two, task) == [(lost, "idle", None, device.id, None)]


def test_the_monitor_s_placement_takes_only_a_device_that_holds_the_epoch(two: Desk) -> None:
    other = two.scene.other_device
    task, lost = _resting_monitor(two)
    two.transition(lost, "stopped")
    with two.hub.pool.connection() as connection, connection.transaction():
        online = context(two).config.device_online_seconds
        assert placement.place(connection, UUID(task), two.hub.clock(), online_seconds=online, effects=Effects())
    waiting = mains(two, task)[1]
    assert waiting[1:4] == ("requested", None, None)  # no device holds the epoch: it waits for the keys
    assert (two.task(task)["state"], two.task(task)["state_reason"]) == ("scheduling", "keys_pending")

    task, lost = _resting_monitor(two)
    _wrap(two, other)
    two.transition(lost, "stopped")
    with two.hub.pool.connection() as connection, connection.transaction():
        assert placement.place(connection, UUID(task), two.hub.clock(), online_seconds=online, effects=Effects())
    assert mains(two, task)[1][1:4] == ("requested", None, other.id)
