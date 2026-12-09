"""U-HUB-stream (device load, ADR-819 sections 2, 3 and 9; rule E-69): every online device reports its CPU use and RAM
use in the heartbeat it sends every 15 seconds, and the hub stores exactly one measurement per such heartbeat - stamped
with its own clock, append-only (E-66) - and keeps the newest score on the device. A heartbeat without a measurement
stores nothing; the two counters of a runner before the change are accepted and dropped."""

from __future__ import annotations

import functools
import json
import uuid
from datetime import datetime, timedelta
from typing import Any

import psycopg
import pytest

from agent_hub.scheduler.core import LOAD_FRESH_SECONDS, Capacity, score
from agent_hub.stream import presence
from agent_hub.stream.ws import DROPPED_CAPACITY_KEYS, OPTIONAL_CAPACITY_KEYS, FrameInvalid, parse_heartbeat
from agent_runner.sync.ws import HEARTBEAT_S
from tests.platform.hub.conftest import HubHarness
from tests.platform.hub.events.support import Scene
from tests.platform.hub.stream.support import LiveHub, device_key, wait_for

CAPACITY = {
    "vm_memory_budget_mib": 28672,
    "vm_memory_used_mib": 16853,
    "vm_slots_total": 3,
    "vm_slots_free": 1,
    "pool_ready": 0,
}
INTERVAL_S = 15
"""The owner's interval (E-69): every server is rated every 15 seconds."""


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
    """The runner measures at every heartbeat and sends one every 15 s (`HEARTBEAT_S`): no second interval exists. A
    score stays fresh for two of them."""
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
            assert kept == capacity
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
    without = {**CAPACITY, "vm_slots_free": 2}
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
    client.heartbeat({**old, "vm_slots_free": 0})
    assert wait_for(lambda: current(hub, scene.device.id)[2] == {**kept, "vm_slots_free": 0})
    assert sorted(DROPPED_CAPACITY_KEYS) == ["cpu_load_max_pct", "cpu_load_pct"]
    assert not DROPPED_CAPACITY_KEYS & OPTIONAL_CAPACITY_KEYS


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
    assert checks == [(3,)]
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
