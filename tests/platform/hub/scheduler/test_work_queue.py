"""U-HUB-scheduler (work VM queue): a device whose VM start queue holds a work start that waits longer than
`WORK_WAIT_SECONDS` cannot start a work VM now, so a new session goes to another device with room; it is still chosen
when every device with room is such a device, without a waiting reason (03-api.md section 4.6.2,
`agent_hub.scheduler.load`, until ADR-631 moves tasks).

The queue comes from `hub.device_vm_queue` (VM-QUEUE), the table every hub process reads alike, so a restart of the hub
or a second hub decides the same way.
"""

from __future__ import annotations

from datetime import datetime, timedelta
from typing import Any

from psycopg.types.json import Jsonb

from agent_hub.crypto.encoding import format_time
from agent_hub.scheduler import load
from agent_hub.scheduler.core import WORK_WAIT_SECONDS
from tests.platform.hub.device.support import org_device_scene
from tests.platform.hub.orgs.support import Actor, World, new_id
from tests.platform.hub.tasks.support import CAPACITY, Desk

LOW = {**CAPACITY, "vm_slots_free": 1, "pool_ready": 0}
"""The other device: fewer free slots and no warm pool, so without a queue the scene's device wins."""


def entry(sampled: datetime, waited: float, kind: str = "work") -> dict[str, Any]:
    """A waiting start of the queue that had waited `waited` seconds when the device took the sample at `sampled`."""
    return {
        "kind": kind,
        "task_id": None,
        "memory_mib": 8192,
        "cpus": 4,
        "since": format_time(sampled - timedelta(seconds=waited)),
        "reason": "cpu",
        "hold": False,
    }


def report(desk: Desk, device: Actor, *entries: dict[str, Any], sampled: datetime) -> None:
    """The device's newest VM start queue as `agent_hub.outbox.handlers_metrics` stores it."""
    counts = {kind: sum(1 for item in entries if item["kind"] == kind) for kind in ("session", "work", "ci")}
    desk.execute(
        "INSERT INTO hub.device_vm_queue (device_id, ts, counts, entries) VALUES (%s, %s, %s, %s)"
        " ON CONFLICT (device_id) DO UPDATE SET ts = EXCLUDED.ts, counts = EXCLUDED.counts, entries = EXCLUDED.entries",
        device.id,
        sampled,
        Jsonb(counts),
        Jsonb(list(entries)),
    )


def waits(desk: Desk) -> dict[str, bool]:
    with desk.hub.pool.connection() as connection:
        found = load.candidates(connection, desk.wg, desk.hub.clock(), 30)
    return {item.device_id: item.work_waits for item in found}


def test_a_device_whose_work_starts_wait_is_passed_over(world: World) -> None:
    desk = Desk(org_device_scene(world))
    device, other = desk.scene.device, desk.scene.other_device
    desk.online(device)  # the better device: more free slots and a warm pool
    desk.online(other, LOW)
    now = desk.hub.clock()
    # no queue reported: absence proves no wait, the ordinary order decides
    assert waits(desk) == {device.id: False, other.id: False}
    _task, session = desk.started()
    assert desk.session(session)["device_id"] == device.id
    # the incident: a work start of the better device has waited longer than the bound; the other one has a short wait
    report(desk, device, entry(now, 30), entry(now, WORK_WAIT_SECONDS + 1), sampled=now)
    report(desk, other, entry(now, WORK_WAIT_SECONDS), sampled=now)
    assert waits(desk) == {device.id: True, other.id: False}
    _task, second = desk.started()
    assert desk.session(second)["device_id"] == other.id
    # the start left the queue: the ordinary order is back
    report(desk, device, sampled=now)
    assert waits(desk) == {device.id: False, other.id: False}
    _task, third = desk.started()
    assert desk.session(third)["device_id"] == device.id


def test_only_a_fresh_work_start_that_waited_too_long_counts(world: World) -> None:
    desk = Desk(org_device_scene(world))
    device, other = desk.scene.device, desk.scene.other_device
    desk.online(device)
    desk.online(other, LOW)
    now = desk.hub.clock()
    # a session start and a CI start wait long, but no work start: the device can start a work VM
    report(desk, device, entry(now, 600, "session"), entry(now, 600, "ci"), sampled=now)
    # a long work wait in a sample older than the monitoring's stale bound: not known any more
    report(desk, other, entry(now, 600), sampled=now - timedelta(seconds=61))
    assert waits(desk) == {device.id: False, other.id: False}
    # the age counts at the device's own sample time, not at the hub's clock: an old sample of a short wait stays short
    report(desk, device, entry(now - timedelta(seconds=50), 20), sampled=now - timedelta(seconds=50))
    assert waits(desk) == {device.id: False, other.id: False}


def test_every_device_waits_so_the_order_stays_as_before(world: World) -> None:
    desk = Desk(org_device_scene(world))
    device, other = desk.scene.device, desk.scene.other_device
    desk.online(device)
    desk.online(other, LOW)
    now = desk.hub.clock()
    report(desk, device, entry(now, 900), sampled=now)
    report(desk, other, entry(now, 900), sampled=now)
    assert waits(desk) == {device.id: True, other.id: True}
    task, session = desk.started()
    assert desk.session(session)["device_id"] == device.id  # never refused for the queue: the ordinary order decides
    assert desk.task(task)["state_reason"] is None


def test_a_chosen_device_keeps_its_rule_although_its_work_starts_wait(world: World) -> None:
    desk = Desk(org_device_scene(world))
    device, other = desk.scene.device, desk.scene.other_device
    desk.online(device)
    desk.online(other)
    now = desk.hub.clock()
    report(desk, device, entry(now, 900), sampled=now)
    writer = desk.scene.writer
    task = new_id()
    body = {"task_id": task, "wg_id": desk.wg, "events": desk.task_events(writer, task)}
    response = writer.browser.post("/v1/tasks", json={**body, "placement": {"device_id": device.id}})
    assert response.status_code == 200, response.text
    assert response.json()["session"]["device_id"] == device.id  # the person's choice stands


def test_the_only_device_with_room_is_chosen_although_its_work_starts_wait(world: World) -> None:
    desk = Desk(org_device_scene(world))
    device, other = desk.scene.device, desk.scene.other_device
    desk.online(device)
    desk.online(other, {**LOW, "vm_slots_free": 0})  # online, but no room for a session
    now = desk.hub.clock()
    report(desk, device, entry(now, 900), sampled=now)
    task, session = desk.started()
    assert desk.session(session)["device_id"] == device.id
    assert desk.task(task)["state_reason"] is None
