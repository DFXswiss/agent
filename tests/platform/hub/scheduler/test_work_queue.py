"""U-HUB-scheduler (work VM queue): a device whose VM start queue holds a work start that waits longer than
`WORK_WAIT_SECONDS` cannot start a work VM now, so a new session goes to another device with room; it is still chosen
when every device with room is such a device, without a waiting reason (03-api.md section 4.6.2,
`agent_hub.scheduler.load`, until ADR-631 moves tasks).

The queue comes from `hub.device_vm_queue` (VM-QUEUE), the table every hub process reads alike, so a restart of the hub
or a second hub decides the same way.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
from psycopg.types.json import Jsonb

from agent_hub.crypto.encoding import format_time
from agent_hub.scheduler import load
from agent_hub.scheduler.core import WORK_WAIT_SECONDS
from tests.platform.hub.device.support import Fleet, org_device_scene
from tests.platform.hub.orgs.support import Actor, World, new_id
from tests.platform.hub.outbox.support import Outbox, item, sample
from tests.platform.hub.tasks.support import CAPACITY, Desk

IMPOSSIBLE = "2026-02-31T00:00:00.000Z"
"""A time the outbox's pattern accepts (the day 31 exists) that names no real day."""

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


def test_an_impossible_since_from_the_outbox_never_breaks_a_placement(world: World, fleet: Fleet) -> None:
    """Review 2 of #726: the outbox checks only the pattern of `since`, so a day such as 02-31 is stored; the placement
    passes over that entry and still judges the others."""
    outbox = Outbox(Desk(org_device_scene(world)), fleet)
    desk = outbox.desk
    device, other = desk.scene.device, desk.scene.other_device
    desk.online(device)
    desk.online(other, LOW)
    now = desk.hub.clock()
    broken = {**entry(now, 0), "since": IMPOSSIBLE}

    def push(origin_seq: int, *entries: dict[str, Any]) -> None:
        counts = {"session": 0, "work": len(entries), "ci": 0}
        queued = sample("device", device.id, outbox.now(), vm_queue={"counts": counts, "entries": list(entries)})
        assert outbox.statuses(item(origin_seq, "metrics", {"samples": [queued]})) == [(origin_seq, "ok", None)]

    push(1, broken)
    assert waits(desk) == {device.id: False, other.id: False}
    task, session = desk.started()
    assert (desk.session(session)["device_id"], desk.task(task)["state_reason"]) == (device.id, None)
    # beside a readable entry that waited too long the device is passed over
    push(2, broken, entry(now, WORK_WAIT_SECONDS + 1))
    assert waits(desk) == {device.id: True, other.id: False}
    _task, second = desk.started()
    assert desk.session(second)["device_id"] == other.id


@pytest.mark.parametrize("ts", ["9999-12-31T23:59:59.999Z", "0001-01-01T00:00:00.000Z", "2999-01-01T00:00:00.000Z"])
def test_a_sample_time_out_of_range_never_breaks_a_placement(world: World, fleet: Fleet, ts: str) -> None:
    """Review 2 of #726, second pass: the outbox accepts any `ts` of the pattern. The placement judges the stored `ts`
    in the database: a row that is not within the stale bound of the hub's clock is not fresh, so it never raises,
    never passes its device over, and never changes the judgement of another device's row."""
    outbox = Outbox(Desk(org_device_scene(world)), fleet)
    desk = outbox.desk
    device, other = desk.scene.device, desk.scene.other_device
    desk.online(device)
    desk.online(other)
    now = desk.hub.clock()
    queued = sample(
        "device",
        device.id,
        ts,
        vm_queue={"counts": {"session": 0, "work": 1, "ci": 0}, "entries": [entry(now, 900)]},
    )
    assert outbox.statuses(item(1, "metrics", {"samples": [queued]})) == [(1, "ok", None)]
    assert desk.rows("SELECT count(*) FROM hub.device_vm_queue WHERE device_id = %s", device.id) == [(1,)]
    report(desk, other, entry(now, 900), sampled=now)  # the other device's row is judged as before
    assert waits(desk) == {device.id: False, other.id: True}
    task, session = desk.started()
    assert (desk.session(session)["device_id"], desk.task(task)["state_reason"]) == (device.id, None)


def test_a_sample_is_fresh_within_the_stale_bound_behind_or_ahead(world: World) -> None:
    desk = Desk(org_device_scene(world))
    device, other = desk.scene.device, desk.scene.other_device
    desk.online(device)
    desk.online(other)
    now = desk.hub.clock()
    for shift, fresh in ((-60, True), (-61, False), (60, True), (61, False)):
        sampled = now + timedelta(seconds=shift)
        report(desk, device, entry(sampled, 900), sampled=sampled)
        assert waits(desk) == {device.id: fresh, other.id: False}, shift


SAMPLED = datetime(2026, 12, 7, 12, 0, tzinfo=UTC)
LONG = {"kind": "work", "since": "2026-12-07T11:58:00.000Z"}
"""A work start that had waited 120 s at `SAMPLED`."""


@pytest.mark.parametrize(
    ("entries", "waits_long"),
    [
        ([LONG], True),
        ({"0": LONG}, False),
        (None, False),
        ([], False),
        # a malformed entry next to a valid long-waiting one: passed over, the valid one still counts
        ([{**LONG, "since": IMPOSSIBLE}, LONG], True),
        ([{**LONG, "since": 17}, LONG], True),
        ([{"kind": "work"}, LONG], True),
        (["work", None, LONG], True),
        ([{**LONG, "since": IMPOSSIBLE}, "work", {"kind": "work"}], False),
        ([{**LONG, "kind": "ci"}, {**LONG, "kind": None}], False),
        ([{"kind": "work", "since": "2026-12-07T11:59:00.000Z"}], False),
        # the extremes of the pattern: far in the past waits long, in the future proves no wait; neither raises
        ([{"kind": "work", "since": "0001-01-01T00:00:00.000Z"}], True),
        ([{"kind": "work", "since": "9999-12-31T23:59:59.999Z"}], False),
    ],
)
def test_work_waits_never_raises_for_stored_entries(entries: object, waits_long: bool) -> None:
    assert load.work_waits(SAMPLED, entries) is waits_long


def test_work_waits_counts_the_kinds_it_is_given() -> None:
    """A CI check waits behind work and CI starts (`agent_hub.handover.target.CI_KINDS`); the default is work only."""
    ci = {**LONG, "kind": "ci"}
    assert not load.work_waits(SAMPLED, [ci])
    assert load.work_waits(SAMPLED, [ci], kinds=frozenset({"work", "ci"}))
    assert not load.work_waits(SAMPLED, [LONG], kinds=frozenset({"ci"}))
    assert not load.work_waits(SAMPLED, [{**ci, "since": "2026-12-07T11:59:30.000Z"}], kinds=frozenset({"ci"}))
