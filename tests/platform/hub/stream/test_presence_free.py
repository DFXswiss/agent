"""U-HUB-stream (free figure, ADR-2020 D-2020-15, package ML-21): with every heartbeat that carries a load measurement
the hub computes the device's free capacity - the smallest free share of CPU, memory and disk, the disk less the hub's
reservations on the device - in the transaction of the score, stores it in the append-only history `hub.device_load`
and copies the newest one to `hub.device` (never moved back); the device lists serve it from those columns. A device
that reports no container size or no disk figures has no figure (`agent_hub.stream.presence.record_load`), through
the real device socket."""

from __future__ import annotations

import uuid
from datetime import datetime, timedelta
from typing import Any

import pytest
from psycopg.types.json import Jsonb

from agent_hub.scheduler import diskroom
from agent_hub.scheduler.core import DISK_SIZE
from agent_hub.stream import presence
from tests.platform.hub.conftest import HubHarness
from tests.platform.hub.events.support import Scene
from tests.platform.hub.stream.support import LiveHub, device_key, wait_for
from tests.platform.hub.tasks.support import Desk

CAPACITY = {
    "vm_memory_budget_mib": 28672,
    "vm_memory_used_mib": 16853,
    "pool_ready": 0,
}
GIB = 1024
SIZE = 228 * GIB + 225
"""An M6's APFS container of 228.22 GiB in MiB (the inventory of 2026-12-22)."""
INTERVAL_S = 15


def measured(cpu: int, memory: int, **disk: int) -> dict[str, int]:
    """A regular heartbeat's capacity: the load measurement and the disk figures given (by their capacity keys)."""
    return {**CAPACITY, "cpu_use_pct": cpu, "memory_use_pct": memory, **disk}


def figures(free_mib: int, growth_mib: int, at: datetime, size: int | None = SIZE) -> dict[str, int]:
    """The disk figures of a heartbeat measured at `at` (the device's clock in whole seconds)."""
    found = {
        diskroom.CONTAINER_FREE: free_mib,
        diskroom.CONTAINER_GROWTH: growth_mib,
        diskroom.MEASURED_AT: int(at.timestamp()),
    }
    return found if size is None else {**found, DISK_SIZE: size}


def history(hub: HubHarness, device: str) -> list[tuple[Any, ...]]:
    """The stored free figures of a device, oldest first: time, figure, binding and the three shares."""
    with hub.pool.connection() as connection:
        return connection.execute(
            "SELECT measured_at, free_milli, free_binding, free_cpu_milli, free_memory_milli, free_disk_milli"
            " FROM hub.device_load WHERE device_id = %s ORDER BY measured_at",
            (uuid.UUID(device),),
        ).fetchall()


def on_device(hub: HubHarness, device: str) -> tuple[Any, ...]:
    """The copy on the device: the figure, its binding and the time of the measurement."""
    with hub.pool.connection() as connection:
        ((free, binding, at),) = connection.execute(
            "SELECT free_milli, free_binding, load_measured_at FROM hub.device WHERE id = %s", (uuid.UUID(device),)
        ).fetchall()
    return free, binding, at


def served(scene: Scene, device: str) -> dict[str, Any]:
    """The `load` of the device's row in `GET /v1/orgs/{org}/devices` (checked against its contract by the client)."""
    response = scene.writer.browser.get(f"/v1/orgs/{scene.org}/devices")
    assert response.status_code == 200, response.text
    (row,) = [item for item in response.json()["devices"] if item["device_id"] == device]
    load: dict[str, Any] = row["load"]
    return load


def test_every_measured_heartbeat_stores_the_free_figure_and_the_lists_serve_it(
    scene: Scene, hub: HubHarness, live: LiveHub
) -> None:
    """The production case of 2026-12-22 13:44 UTC: CPU 19 %, memory 14 %, and a container with 120 GiB free - less the
    reserve of a tenth the disk binds at 0.425, whatever the disks may still grow (ADR-2928). The next heartbeat binds
    on the CPU. Each is a row of the history and the device holds the newest; a heartbeat without a measurement stores
    nothing; the device's row of the API serves the stored figure."""
    device = scene.device.id
    client = live.device(device_key(hub.keys, scene.device, scene.org))
    assert client.hint()["type"] == "hello"
    first = hub.clock()
    client.heartbeat(measured(19, 14, **figures(120 * GIB, 115 * GIB + 512, first)))
    assert wait_for(lambda: len(history(hub, device)) == 1)
    assert history(hub, device) == [(first, 425, "disk", 810, 860, 425)]
    assert on_device(hub, device) == (425, "disk", first)
    assert served(scene, device) | {"measured_at": None} == {
        "score_pct": 19,
        "cpu_pct": 19,
        "memory_pct": 14,
        "measured_at": None,
        "fresh": True,
        "free": 0.425,
        "free_binding": "disk",
        "free_shares": {"cpu": 0.81, "memory": 0.86, "disk": 0.425},
    }
    second = hub.clock.advance(INTERVAL_S)
    client.heartbeat(measured(90, 40, **figures(200 * GIB, 20 * GIB, second)))
    assert wait_for(lambda: len(history(hub, device)) == 2)
    assert history(hub, device)[1] == (second, 100, "cpu", 100, 600, 776)
    assert on_device(hub, device) == (100, "cpu", second)
    load = served(scene, device)
    assert (load["free"], load["free_binding"], load["free_shares"]) == (
        0.1,
        "cpu",
        {"cpu": 0.1, "memory": 0.6, "disk": 0.776},
    )
    # an early heartbeat, without a measurement: no row, the device's figure as it was
    hub.clock.advance(5)
    client.heartbeat({**CAPACITY, **figures(10 * GIB, 10 * GIB, second)})
    assert wait_for(lambda: on_device(hub, device) == (100, "cpu", second) and len(history(hub, device)) == 2)


def test_an_older_measurement_never_moves_the_device_s_figure_back(scene: Scene, hub: HubHarness) -> None:
    """The copy on the device is the newest row: a measurement stored for an earlier time is in the history only.
    Each measurement's figures are the device's stored capacity before its load is recorded, as `presence.heartbeat`
    writes them: beside another capacity the disk has no share while the hub counts the image builds
    (`diskroom.Reserved.measured`, switch `central_images`)."""
    device = uuid.UUID(scene.device.id)
    now = hub.clock()
    older = now - timedelta(seconds=INTERVAL_S)
    with hub.pool.connection() as connection, connection.transaction():
        for at, use, free in ((now, 10, 50 * GIB), (older, 99, 200 * GIB)):
            found = figures(free, 0, at)
            connection.execute(
                "UPDATE hub.device SET capacity = %s, updated_at = %s WHERE id = %s",
                (Jsonb({**CAPACITY, **found}), at, device),
            )
            assert presence.record_load(connection, device, at, use, use, figures=found)
    assert on_device(hub, str(device)) == (119, "disk", now)
    assert [row[1:3] for row in history(hub, str(device))] == [(10, "cpu"), (119, "disk")]


@pytest.mark.parametrize(
    ("stored_s", "shares"),
    [
        (0, (338, "disk", 1000, 1000, 338)),
        (INTERVAL_S, (None, None, 1000, 1000, None)),  # a newer connection's heartbeat measured the disk again
        (-INTERVAL_S, (None, None, 1000, 1000, None)),  # the heartbeat that waited was the first with its figures
    ],
    ids=["same", "newer", "older"],
)
def test_a_measurement_of_an_ended_connection_has_a_free_figure_only_beside_its_own_disk_figures(
    scene: Scene, hub: HubHarness, stored_s: int, shares: tuple[Any, ...]
) -> None:
    """The reservations are counted from the stored capacity: beside another heartbeat's disk figures they would count
    a VM twice, or take the whole disk share while the hub counts the image builds."""
    device = uuid.UUID(scene.device.id)
    at = hub.clock()
    stored = figures(100 * GIB, 0, at + timedelta(seconds=stored_s))
    with hub.pool.connection() as connection, connection.transaction():
        connection.execute(
            "UPDATE hub.device SET capacity = %s, updated_at = %s, owner_org = %s WHERE id = %s",
            (Jsonb({**CAPACITY, **stored}), at, scene.org, device),
        )
        beat = presence.heartbeat(
            connection,
            device,
            instance="ended",
            connected_at=at,
            now=at,
            capacity=measured(0, 0, **figures(100 * GIB, 0, at)),
        )
    assert beat == presence.Heartbeat(current=False, capacity_changed=True)
    assert history(hub, str(device)) == [(at, *shares)]
    assert on_device(hub, str(device)) == (*shares[:2], at)


def test_the_hub_s_reservations_count_against_the_disk_share(scene: Scene, hub: HubHarness, live: LiveHub) -> None:
    """A session VM of 20 GiB the hub registered on the device after its last disk measurement is not yet in the
    measured figures: the disk share counts what it takes at its start (16 GiB) (`diskroom.reservations`), as the
    placement does. Once a heartbeat measured more than `diskroom.SKEW` after the VM's creation holds the VM in its
    figures, the reservation ends with that very heartbeat: the hub writes its changed capacity (`disk_measured_s`)
    before it records the load. With the former order the reservations were read against the previous heartbeat's
    measurement and counted the VM a second time beside the measured disk that already holds it (0.180 instead of
    0.250)."""
    desk = Desk(scene)
    device = scene.device.id
    client = live.device(device_key(hub.keys, scene.device, scene.org))
    assert client.hint()["type"] == "hello"
    before = hub.clock()
    client.heartbeat(measured(0, 0, **figures(100 * GIB, 20 * GIB, before)))
    assert wait_for(lambda: len(history(hub, device)) == 1)
    assert history(hub, device)[0][1:] == (338, "disk", 1000, 1000, 338)  # 100 GiB less the reserve, of 228.22
    created = hub.clock.advance(INTERVAL_S)
    desk.vm(scene.device, "running")  # 20 GiB, created now
    # measured a second after the VM's creation: the measurement does not hold it yet, the hub reserves it
    soon = hub.clock.advance(1)
    client.heartbeat(measured(0, 0, **figures(100 * GIB, 20 * GIB, soon)))
    assert wait_for(lambda: len(history(hub, device)) == 2)
    assert history(hub, device)[1][1:] == (268, "disk", 1000, 1000, 268)  # 16 GiB less
    assert served(scene, device)["free"] == 0.268
    # measured 100 s after the creation (beyond `SKEW`): the VM's 20 GiB are in the measured free space, no reservation
    later = hub.clock.advance((created + timedelta(seconds=100) - soon).total_seconds())
    assert later - created > diskroom.SKEW
    client.heartbeat(measured(0, 0, **figures(80 * GIB, 20 * GIB, later)))
    assert wait_for(lambda: len(history(hub, device)) == 3)
    assert history(hub, device)[2][1:] == (250, "disk", 1000, 1000, 250)  # the VM counted once
    assert on_device(hub, device) == (250, "disk", later)


def test_a_device_without_the_size_or_the_disk_figures_has_no_figure(
    scene: Scene, hub: HubHarness, live: LiveHub
) -> None:
    """A runner before the size (version 11) and one without disk figures: the CPU and memory shares are stored, the
    disk share, the figure and its binding are NULL - no fallback - and the lists serve null for them."""
    device = scene.device.id
    client = live.device(device_key(hub.keys, scene.device, scene.org))
    assert client.hint()["type"] == "hello"
    at = hub.clock()
    client.heartbeat(measured(25, 13, **figures(100 * GIB, 20 * GIB, at, size=None)))
    assert wait_for(lambda: len(history(hub, device)) == 1)
    hub.clock.advance(INTERVAL_S)
    client.heartbeat(measured(25, 13))
    assert wait_for(lambda: len(history(hub, device)) == 2)
    assert [row[1:] for row in history(hub, device)] == [(None, None, 750, 870, None)] * 2
    assert on_device(hub, device)[:2] == (None, None)
    load = served(scene, device)
    assert (load["free"], load["free_binding"], load["free_shares"]) == (
        None,
        None,
        {"cpu": 0.75, "memory": 0.87, "disk": None},
    )
