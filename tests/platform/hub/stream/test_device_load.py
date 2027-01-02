"""U-HUB-stream (device load, ADR-819 sections 2, 3 and 9; rule E-71): every online device reports its CPU use and RAM
use in the heartbeat it sends every 15 seconds, and the hub stores exactly one measurement per such heartbeat - stamped
with its own clock, append-only (E-66) - and keeps the newest score on the device. A heartbeat without a measurement
stores nothing; the counters of a runner before a change are accepted and dropped."""

from __future__ import annotations

import functools
import json
import uuid
from datetime import datetime, timedelta
from typing import Any

import psycopg
import pytest

from agent_hub.scheduler import signals as scheduler_signals
from agent_hub.scheduler.core import (
    LOAD_FRESH_SECONDS,
    LOAD_KEYS,
    Candidate,
    Capacity,
    Load,
    Placement,
    choose,
    score,
)
from agent_hub.stream import presence
from agent_hub.stream.ws import (
    CAPACITY_KEYS,
    DROPPED_CAPACITY_KEYS,
    OPTIONAL_CAPACITY_KEYS,
    FrameInvalid,
    parse_heartbeat,
)
from agent_runner.sync import ws as runner_ws
from agent_runner.sync.ws import HEARTBEAT_S, split_heartbeat
from tests.platform.hub.conftest import HubHarness, contracts_registry
from tests.platform.hub.events.support import Scene
from tests.platform.hub.orgs.support import new_id
from tests.platform.hub.stream.support import LiveHub, device_key, wait_for
from tests.platform.hub.tasks.support import Desk

CAPACITY = {
    "vm_memory_budget_mib": 28672,
    "vm_memory_used_mib": 16853,
}
VM_COUNTERS = {"vm_slots_total": 3, "vm_slots_free": 1, "sessions_per_vm": 16, "vms_max": 0}
"""The counters of a number of VMs an older runner still sends (contracts/changes/VM-SLOTS.md)."""
RESERVE_COUNTERS = {"pool_ready": 2, "vm_pool_cpus": 4, "workvm_disk_pool_mib": 61440}
"""The counters of reserve VMs an older runner still sends (contracts/changes/ADR-5856.md)."""
INTERVAL_S = 15
"""The owner's interval (E-71): every server is rated every 15 seconds."""


def rows(hub: HubHarness, device: str) -> list[tuple[datetime, int, int, int]]:
    """The stored measurements of a device, oldest first: the hub's time, CPU use, RAM use and score."""
    with hub.pool.connection() as connection:
        found = connection.execute(
            "SELECT measured_at, cpu_use_pct, memory_use_pct, score FROM hub.device_load WHERE device_id = %s"
            " ORDER BY measured_at",
            (uuid.UUID(device),),
        ).fetchall()
    return [(row[0], int(row[1]), int(row[2]), int(row[3])) for row in found]


def current(hub: HubHarness, device: str) -> tuple[Any, Any, Any]:
    """The device's current score with its time, and its stored capacity (`hub.device`)."""
    with hub.pool.connection() as connection:
        ((value, measured_at, capacity),) = connection.execute(
            "SELECT load_score, load_measured_at, capacity FROM hub.device WHERE id = %s", (uuid.UUID(device),)
        ).fetchall()
    return value, measured_at, capacity


def test_the_interval_of_the_measurement_is_the_heartbeat_of_15_seconds() -> None:
    """The runner measures with its regular heartbeat, which it sends every 15 s (`HEARTBEAT_S`): no second interval
    exists. A score stays fresh for two of them."""
    assert HEARTBEAT_S == INTERVAL_S
    assert LOAD_FRESH_SECONDS == 2 * INTERVAL_S


def test_every_heartbeat_with_a_measurement_stores_exactly_one_row(
    scene: Scene, hub: HubHarness, live: LiveHub
) -> None:
    """Over the real device socket, for both online devices of the scene: one stored measurement per heartbeat per
    device, at the hub's time of its receipt, with the score the hub computed; the device's two columns are the copy of
    its newest row. Four heartbeats 15 s apart are four rows 45 s apart from first to last - 5 760 a day."""
    devices = (scene.device, scene.other_device)
    clients = [live.device(device_key(hub.keys, device, scene.org)) for device in devices]
    for client in clients:
        assert client.hint()["type"] == "hello"
    measured = [(12, 40), (97, 41), (50, 50), (0, 100)]

    def counted(device_id: str, count: int) -> bool:
        return len(rows(hub, device_id)) == count

    start = hub.clock()
    for beat, (cpu, memory) in enumerate(measured):
        for index, (device, client) in enumerate(zip(devices, clients, strict=True)):
            figures = (cpu, memory) if index == 0 else (memory, cpu)
            capacity = {**CAPACITY, "cpu_use_pct": figures[0], "memory_use_pct": figures[1]}
            client.heartbeat(capacity)
            assert wait_for(functools.partial(counted, device.id, beat + 1))
            # never a second row for the same heartbeat
            assert len(rows(hub, device.id)) == beat + 1
            value, measured_at, kept = current(hub, device.id)
            assert (value, measured_at) == (max(figures), hub.clock())
            assert kept == CAPACITY  # the measurement is in the history and the two columns, not in the capacity
        hub.clock.advance(INTERVAL_S)
    times = [start + timedelta(seconds=INTERVAL_S * beat) for beat in range(len(measured))]
    assert rows(hub, scene.device.id) == [
        (at, cpu, memory, score(cpu, memory)) for at, (cpu, memory) in zip(times, measured, strict=True)
    ]
    assert rows(hub, scene.other_device.id) == [
        (at, memory, cpu, score(cpu, memory)) for at, (cpu, memory) in zip(times, measured, strict=True)
    ]
    assert [row[3] for row in rows(hub, scene.device.id)] == [40, 97, 50, 100]
    # the history is the truth, the device's columns its newest row
    for device in devices:
        newest = rows(hub, device.id)[-1]
        assert current(hub, device.id)[:2] == (newest[3], newest[0])
    per_day = 24 * 3600 // INTERVAL_S
    assert per_day == 5760


def test_a_heartbeat_without_a_measurement_stores_nothing_and_the_score_ages(
    scene: Scene, hub: HubHarness, live: LiveHub
) -> None:
    """ADR-819 sections 3 and 6: no row and the two columns as they were; the hub invents no figure, so the score
    stops being fresh after 30 seconds."""
    client = live.device(device_key(hub.keys, scene.device, scene.org))
    assert client.hint()["type"] == "hello"
    first = {**CAPACITY, "cpu_use_pct": 63, "memory_use_pct": 47}
    client.heartbeat(first)
    assert wait_for(lambda: len(rows(hub, scene.device.id)) == 1)
    measured_at = hub.clock()
    hub.clock.advance(INTERVAL_S)
    without = {**CAPACITY, "vms_running": 2}
    client.heartbeat(without)
    assert wait_for(lambda: current(hub, scene.device.id)[2] == without)
    assert rows(hub, scene.device.id) == [(measured_at, 63, 47, 63)]
    assert current(hub, scene.device.id)[:2] == (63, measured_at)
    # the stored capacity of that heartbeat gives no measurement of its own
    assert not {"cpu_use_pct", "memory_use_pct"} & set(Capacity.of(without).optional)


def test_the_counters_of_a_runner_before_the_change_are_accepted_and_dropped(
    scene: Scene, hub: HubHarness, live: LiveHub
) -> None:
    """Roll-out step 1 (ADR-819 section 9): a device that still runs the old runner sends `cpu_load_pct` and
    `cpu_load_max_pct`. It stays connected; the two counters are not stored, not read and give no measurement, so the
    device has no score until it is updated."""
    client = live.device(device_key(hub.keys, scene.device, scene.org))
    assert client.hint()["type"] == "hello"
    old = {**CAPACITY, "cpus": 36, "memory_free_mib": 11818, "cpu_load_pct": 167, "cpu_load_max_pct": 94}
    client.heartbeat(old)
    kept = {key: value for key, value in old.items() if key not in DROPPED_CAPACITY_KEYS}
    assert wait_for(lambda: current(hub, scene.device.id)[2] == kept)
    assert rows(hub, scene.device.id) == []
    assert current(hub, scene.device.id)[:2] == (None, None)
    # still connected: the next heartbeat is taken as well
    client.heartbeat({**old, "vms_running": 1})
    assert wait_for(lambda: current(hub, scene.device.id)[2] == {**kept, "vms_running": 1})
    assert sorted(DROPPED_CAPACITY_KEYS) == [
        "cpu_load_max_pct",
        "cpu_load_pct",
        "disk_container_expected_mib",
        "disk_work_expected_mib",
        "pool_ready",
        "sessions_per_vm",
        "vm_pool_cpus",
        "vm_slots_free",
        "vm_slots_total",
        "vms_max",
        "workvm_disk_pool_mib",
    ]
    assert not DROPPED_CAPACITY_KEYS & (OPTIONAL_CAPACITY_KEYS | CAPACITY_KEYS)


@pytest.mark.parametrize("sent", [VM_COUNTERS, RESERVE_COUNTERS])
def test_a_heartbeat_with_and_without_the_former_counters_is_stored_alike_and_placed_alike(
    scene: Scene, hub: HubHarness, live: LiveHub, sent: dict[str, int]
) -> None:
    """contracts/changes/VM-SLOTS.md and ADR-5856.md: an older runner still sends the counters of a number of VMs and of
    its reserve VMs. Its heartbeat is accepted, stored as the same heartbeat without them and gives the same placement,
    whatever the counters say."""
    figures = {**CAPACITY, "memory_free_mib": 11818, "memory_measured_free_mib": 11818, "cpus": 12}
    older = live.device(device_key(hub.keys, scene.device, scene.org))
    newer = live.device(device_key(hub.keys, scene.other_device, scene.org))
    for client, heartbeat in ((older, {**figures, **sent}), (newer, figures)):
        assert client.hint()["type"] == "hello"
        client.heartbeat(heartbeat)
    for device in (scene.device, scene.other_device):
        assert wait_for(functools.partial(lambda item: current(hub, item.id)[2] == figures, device))
    now = hub.clock()

    def decide(capacity: dict[str, Any]) -> Any:
        item = Candidate(device_id="d", online=True, capacity=Capacity.of(capacity), load=Load(10, now))
        return choose([item], now=now)

    assert isinstance(decide(figures), Placement)
    # also for a capacity an earlier hub stored with them, also when they say that no place is free
    for counters in ({}, sent, dict.fromkeys(sent, 0)):
        assert decide({**figures, **counters}) == decide(figures)
        assert Capacity.of({**figures, **counters}) == Capacity.of(figures)


def test_a_runner_that_sends_the_expected_disk_figures_stays_connected(
    scene: Scene, hub: HubHarness, live: LiveHub
) -> None:
    """The runner of 2026-12-26 sends `disk_container_expected_mib` and `disk_work_expected_mib`
    (contracts/changes/DISK-FREE.md): both are dropped, the other figures of the heartbeat count."""
    client = live.device(device_key(hub.keys, scene.device, scene.org))
    assert client.hint()["type"] == "hello"
    kept = {**CAPACITY, "disk_container_free_mib": 500_000, "disk_container_size_mib": 900_000}
    sent = {**kept, "disk_container_expected_mib": 16_384, "disk_work_expected_mib": 0}
    client.send_raw(json.dumps({"type": "heartbeat", "capacity": sent, "sessions": [], "vms": []}))
    assert wait_for(lambda: current(hub, scene.device.id)[2] == kept)
    client.heartbeat({**kept, "vms_running": 1})
    assert wait_for(lambda: current(hub, scene.device.id)[2] == {**kept, "vms_running": 1})


def test_a_heartbeat_with_half_a_measurement_closes_the_connection(
    scene: Scene, hub: HubHarness, live: LiveHub
) -> None:
    client = live.device(device_key(hub.keys, scene.device, scene.org))
    assert client.hint()["type"] == "hello"
    frame = {"type": "heartbeat", "capacity": {**CAPACITY, "cpu_use_pct": 63}, "sessions": [], "vms": []}
    client.send_raw(json.dumps(frame))
    assert client.close_code() == 1008
    assert rows(hub, scene.device.id) == []


def test_the_parser_takes_both_figures_or_neither_from_0_to_100() -> None:
    def frame(**more: Any) -> str:
        return json.dumps({"type": "heartbeat", "capacity": {**CAPACITY, **more}, "sessions": [], "vms": []})

    assert parse_heartbeat(frame(cpu_use_pct=0, memory_use_pct=100)) == {
        **CAPACITY,
        "cpu_use_pct": 0,
        "memory_use_pct": 100,
    }
    assert parse_heartbeat(frame()) == CAPACITY
    # the old counters are checked as counters, then left out - also beside a measurement
    assert parse_heartbeat(frame(cpu_load_pct=167, cpu_load_max_pct=94)) == CAPACITY
    assert parse_heartbeat(frame(**VM_COUNTERS)) == CAPACITY
    for key, value in VM_COUNTERS.items():
        assert parse_heartbeat(frame(**{key: value})) == CAPACITY
    both = parse_heartbeat(frame(cpu_load_pct=167, cpu_use_pct=5, memory_use_pct=6))
    assert both == {**CAPACITY, "cpu_use_pct": 5, "memory_use_pct": 6}
    for more in (
        {"cpu_use_pct": 63},
        {"memory_use_pct": 47},
        {"cpu_use_pct": 101, "memory_use_pct": 47},
        {"cpu_use_pct": 63, "memory_use_pct": 101},
        {"cpu_use_pct": -1, "memory_use_pct": 47},
        {"cpu_use_pct": 63.5, "memory_use_pct": 47},
        {"cpu_use_pct": True, "memory_use_pct": 47},
        {"cpu_load_pct": -1},
        {"cpu_load_max_pct": 0.94},
        {"vm_slots_total": -1},
        {"vm_slots_free": 1.5},
        {"sessions_per_vm": True},
        {"vms_max": "3"},
    ):
        with pytest.raises(FrameInvalid):
            parse_heartbeat(frame(**more))


def test_the_history_is_append_only_and_a_measurement_is_never_replaced(scene: Scene, hub: HubHarness) -> None:
    """E-66: a stored measurement is neither changed nor removed - not by the hub's own role, not by a second
    measurement at the same time, not by removing its device (no cascade) - and an older measurement never moves the
    device's current score back."""
    device = uuid.UUID(scene.device.id)
    now = hub.clock()
    with hub.pool.connection() as connection, connection.transaction():
        assert presence.record_load(connection, device, now, 63, 47)
        assert not presence.record_load(connection, device, now, 10, 10)  # the first one stays
        assert presence.record_load(connection, device, now - timedelta(seconds=INTERVAL_S), 99, 99)
    assert rows(hub, scene.device.id) == [(now - timedelta(seconds=INTERVAL_S), 99, 99, 99), (now, 63, 47, 63)]
    assert current(hub, scene.device.id)[:2] == (63, now)
    for statement in (
        "UPDATE hub.device_load SET score = 0",
        "DELETE FROM hub.device_load",
        "TRUNCATE hub.device_load",
        "DELETE FROM hub.device WHERE id = %s",
    ):
        with (
            pytest.raises(psycopg.Error),
            hub.pool.connection() as connection,
            connection.transaction(),
        ):
            connection.execute(statement, (device,) if "%s" in statement else None)
    assert len(rows(hub, scene.device.id)) == 2
    with hub.pool.connection() as connection:
        (rule,) = connection.execute(
            "SELECT confdeltype FROM pg_constraint WHERE conrelid = 'hub.device_load'::regclass AND contype = 'f'"
        ).fetchall()
        checks = connection.execute(
            "SELECT count(*) FROM pg_constraint WHERE conrelid = 'hub.device_load'::regclass AND contype = 'c'"
        ).fetchall()
    assert rule[0] in ("a", b"a")  # NO ACTION: removing a device never removes its measurements
    # the three of the figures and the four of the free figure (migration 20261222145000_device_free_figure)
    assert checks == [(7,)]
    for values in ((101, 0, 50), (0, -1, 50), (0, 0, 101)):
        with (
            pytest.raises(psycopg.Error),
            hub.pool.connection() as connection,
            connection.transaction(),
        ):
            connection.execute(
                "INSERT INTO hub.device_load (device_id, measured_at, cpu_use_pct, memory_use_pct, score)"
                " VALUES (%s, now(), %s, %s, %s)",
                (device, *values),
            )


def seen(hub: HubHarness, device: str) -> Any:
    """The hub's time of the device's last heartbeat (`device_presence`)."""
    with hub.pool.connection() as connection:
        ((at,),) = connection.execute(
            "SELECT last_heartbeat_at FROM hub.device_presence WHERE device_id = %s", (uuid.UUID(device),)
        ).fetchall()
    return at


def changed(hub: HubHarness, device: str) -> Any:
    """When the device's row was last written (`device.updated_at`: a stored capacity that changed)."""
    with hub.pool.connection() as connection:
        ((at,),) = connection.execute(
            "SELECT updated_at FROM hub.device WHERE id = %s", (uuid.UUID(device),)
        ).fetchall()
    return at


def announced(emitted: list[tuple[str, dict[str, Any]]], device: str) -> int:
    """How often the hub announced `device.capacity` for the device."""
    return [(name, ids["device_id"]) for name, ids in emitted].count(("device.capacity", uuid.UUID(device)))


def test_a_split_heartbeat_stores_exactly_one_measurement(scene: Scene, hub: HubHarness, live: LiveHub) -> None:
    """A heartbeat with more sessions or VMs than one frame holds comes as several frames (ADR-088 section 3), and
    the hub takes each on its own. The runner puts the measurement into the first frame only, so the heartbeat stores
    one row - also when the frames arrive at different times of the hub's clock - and the frames without it leave the
    score and the stored capacity as they are."""
    client = live.device(device_key(hub.keys, scene.device, scene.org))
    assert client.hint()["type"] == "hello"
    capacity = {**CAPACITY, "cpu_use_pct": 63, "memory_use_pct": 47}
    sessions = [{"session_id": new_id(), "state": "idle"} for _ in range(runner_ws.MAX_LIST_ITEMS * 2 + 1)]
    frames = split_heartbeat({"type": "heartbeat", "capacity": capacity, "sessions": sessions, "vms": []})
    assert len(frames) == 3
    for text in frames:
        contracts_registry().validate("ws/device/heartbeat.json", json.loads(text))
    assert [set(LOAD_KEYS) <= set(json.loads(text)["capacity"]) for text in frames] == [True, False, False]
    times = []
    for text in frames:
        times.append(hub.clock.advance(1))
        client.send_raw(text)
        assert wait_for(lambda: seen(hub, scene.device.id) == hub.clock())
    assert rows(hub, scene.device.id) == [(times[0], 63, 47, 63)]
    assert current(hub, scene.device.id) == (63, times[0], CAPACITY)
    # the frames without the measurement did not write the capacity again
    assert changed(hub, scene.device.id) == times[0]


def test_a_score_that_is_fresh_again_places_the_waiting_session(scene: Scene, hub: HubHarness, live: LiveHub) -> None:
    """ADR-819 section 6, through the real device socket: the device stays online with heartbeats that carry no
    measurement while its score ages past 30 s, so a new task waits with `load_unknown`. Its next measurement - with
    the very same capacity - announces `device.capacity`, and the scheduler places the waiting session there."""
    desk = Desk(scene)
    client = live.device(device_key(hub.keys, scene.device, scene.org))
    assert client.hint()["type"] == "hello"
    client.heartbeat({**CAPACITY, "cpu_use_pct": 63, "memory_use_pct": 47})
    assert wait_for(lambda: len(rows(hub, scene.device.id)) == 1)
    for step in (INTERVAL_S, INTERVAL_S + 1):
        hub.clock.advance(step)
        client.heartbeat(CAPACITY)
        assert wait_for(lambda: seen(hub, scene.device.id) == hub.clock())
    task, session = desk.started()
    detail = desk.task(task)
    assert (detail["state"], detail["state_reason"]) == ("scheduling", "load_unknown")
    assert desk.session(session)["device_id"] is None
    client.heartbeat({**CAPACITY, "cpu_use_pct": 10, "memory_use_pct": 20})
    assert wait_for(lambda: desk.session(session)["device_id"] == scene.device.id)
    scheduler_signals.wait()
    assert desk.task(task)["state"] == "starting"
    assert current(hub, scene.device.id) == (20, hub.clock(), CAPACITY)


def test_only_a_changed_capacity_or_a_score_fresh_again_is_announced(
    scene: Scene, hub: HubHarness, live: LiveHub, emitted: list[tuple[str, dict[str, Any]]]
) -> None:
    """`device.capacity` re-runs the placement. A heartbeat announces it when the stored capacity changed or when its
    measurement gives the device a fresh score again - not for a further measurement of a score that is fresh, and
    not for a heartbeat without a measurement (an early one), which also leaves the stored capacity unwritten."""
    device = scene.device.id
    client = live.device(device_key(hub.keys, scene.device, scene.org))
    assert client.hint()["type"] == "hello"
    client.heartbeat({**CAPACITY, "cpu_use_pct": 63, "memory_use_pct": 47})
    assert wait_for(lambda: announced(emitted, device) == 1)  # a new capacity and its first score
    written = changed(hub, device)
    # a fresh score and the identical capacity: a further measurement, nothing to announce
    hub.clock.advance(INTERVAL_S)
    client.heartbeat({**CAPACITY, "cpu_use_pct": 70, "memory_use_pct": 47})
    assert wait_for(lambda: len(rows(hub, device)) == 2)
    # heartbeats without a measurement: no row, the score as it was, the capacity not written, nothing announced
    for step in (5, INTERVAL_S + 1 + 10):
        hub.clock.advance(step)
        client.heartbeat(CAPACITY)
        assert wait_for(lambda: seen(hub, device) == hub.clock())
    assert len(rows(hub, device)) == 2
    assert current(hub, device)[0] == 70
    assert changed(hub, device) == written
    assert announced(emitted, device) == 1
    # the score is 31 s old now: the next measurement makes it fresh again and is announced, the capacity being the same
    client.heartbeat({**CAPACITY, "cpu_use_pct": 12, "memory_use_pct": 40})
    assert wait_for(lambda: announced(emitted, device) == 2)
    assert current(hub, device) == (40, hub.clock(), CAPACITY)
    assert changed(hub, device) == written


def test_a_measurement_that_is_not_stored_announces_nothing(
    scene: Scene, hub: HubHarness, live: LiveHub, emitted: list[tuple[str, dict[str, Any]]]
) -> None:
    """The history already holds a measurement of the device at exactly the hub's time of the heartbeat: that one
    stays (`record_load`), the device's score is not set by the heartbeat, and nothing is announced for it."""
    device = scene.device.id
    client = live.device(device_key(hub.keys, scene.device, scene.org))
    assert client.hint()["type"] == "hello"
    client.heartbeat(CAPACITY)
    assert wait_for(lambda: announced(emitted, device) == 1)  # the new capacity
    with hub.pool.connection() as connection, connection.transaction():
        connection.execute(
            "INSERT INTO hub.device_load (device_id, measured_at, cpu_use_pct, memory_use_pct, score)"
            " VALUES (%s, %s, 1, 1, 1)",
            (uuid.UUID(device), hub.clock()),
        )
    client.heartbeat({**CAPACITY, "cpu_use_pct": 63, "memory_use_pct": 47})
    # the next heartbeat, with another capacity, is announced: the one before it was not
    client.heartbeat({**CAPACITY, "vms_running": 1})
    assert wait_for(lambda: announced(emitted, device) == 2)
    assert wait_for(lambda: current(hub, device)[2] == {**CAPACITY, "vms_running": 1})
    assert announced(emitted, device) == 2
    assert rows(hub, device) == [(hub.clock(), 1, 1, 1)]
    assert current(hub, device)[:2] == (None, None)
