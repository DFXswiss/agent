"""ADR-953 decision 1, "Values stored under the old formula" (REVIEW.md, "A new formula, old data"): the runner's RAM
reading changed (app memory + wired + compressed instead of `Pages active` + wired + compressed). The hub converts
nothing: the rows of `hub.device_load` measured before the runner's release keep their figures (append-only, E-66),
the device's current score and its stored `device.capacity` are replaced by its first heartbeat after the release, and
the score of the old formula stops being fresh two intervals after its last heartbeat (ADR-819 section 6)."""

from __future__ import annotations

from datetime import datetime
from typing import Any

from agent_hub.monitoring import rollup
from agent_hub.scheduler.core import LOAD_FRESH_SECONDS, score
from tests.platform.hub.conftest import HubHarness
from tests.platform.hub.events.support import Scene
from tests.platform.hub.monitoring.support import insert_sample
from tests.platform.hub.stream.support import LiveHub, device_key, wait_for
from tests.platform.hub.stream.test_device_load import CAPACITY, INTERVAL_S, current, rows

MIB = 1024 * 1024
OLD: dict[str, Any] = {
    **CAPACITY,
    "vm_memory_used_mib": 20372,  # `Pages active` + wired + compressed on the 32 GiB device of 2026-12-11
    "memory_measured_free_mib": 8300,
    "cpu_use_pct": 20,
    "memory_use_pct": 62,
}
NEW: dict[str, Any] = {
    **CAPACITY,
    "vm_memory_used_mib": 10000,  # app memory + wired + compressed of the same host
    "memory_measured_free_mib": 18672,
    "cpu_use_pct": 20,
    "memory_use_pct": 31,
}


def test_values_of_the_old_memory_formula_stay_as_stored_and_the_next_heartbeat_takes_over(
    scene: Scene, hub: HubHarness, live: LiveHub
) -> None:
    client = live.device(device_key(hub.keys, scene.device, scene.org))
    assert client.hint()["type"] == "hello"
    client.heartbeat(OLD)
    assert wait_for(lambda: len(rows(hub, scene.device.id)) == 1)
    old_at = hub.clock()
    assert current(hub, scene.device.id)[0] == score(20, 62) == 62
    stored = current(hub, scene.device.id)[2]
    assert (stored["vm_memory_used_mib"], stored["memory_measured_free_mib"]) == (20372, 8300)
    # the runner is released: its next heartbeat measures with the new formula
    hub.clock.advance(INTERVAL_S)
    client.heartbeat(NEW)
    assert wait_for(lambda: len(rows(hub, scene.device.id)) == 2)
    # the old row is kept as it was measured - no conversion, no rewrite, no invented row
    assert rows(hub, scene.device.id) == [(old_at, 20, 62, 62), (hub.clock(), 20, 31, 31)]
    value, measured_at, capacity = current(hub, scene.device.id)
    assert (value, measured_at) == (31, hub.clock())  # the score is the newest row's
    assert (capacity["vm_memory_used_mib"], capacity["memory_measured_free_mib"]) == (10000, 18672)
    # an old-formula score alone would have stopped counting after two intervals
    assert LOAD_FRESH_SECONDS == 2 * INTERVAL_S


def samples(hub: HubHarness, device: str) -> list[tuple[datetime, int]]:
    with hub.pool.connection() as connection:
        found = connection.execute(
            "SELECT ts, mem_used_bytes FROM hub.metric_sample WHERE entity_kind = 'device' AND entity_id = %s"
            " ORDER BY ts",
            (device,),
        ).fetchall()
    return [(row[0], int(row[1])) for row in found]


def rollups(hub: HubHarness, device: str) -> list[tuple[datetime, int, int]]:
    with hub.pool.connection() as connection:
        found = connection.execute(
            "SELECT ts, mem_used_bytes_avg, mem_used_bytes_max FROM hub.metric_rollup WHERE entity_kind = 'device'"
            " AND entity_id = %s ORDER BY ts",
            (device,),
        ).fetchall()
    return [(row[0], int(row[1]), int(row[2])) for row in found]


def test_device_samples_and_rollups_of_the_old_formula_stay_as_stored(scene: Scene, hub: HubHarness) -> None:
    """Review 1 of 557e54e7, D3: the device sample's `mem_used_bytes` (`hub.metric_sample`) and its 5-minute rollup
    (`hub.metric_rollup`) measured before the runner's release keep their old-formula value; the samples after it are
    added with the new reading and roll up into their own buckets - nothing is converted or rewritten."""
    device = scene.device.id
    old_bytes, new_bytes = 20372 * MIB, 10000 * MIB
    before = rollup.bucket_start(hub.clock())
    insert_sample(hub, "device", device, before, device, mem_used_bytes=old_bytes)
    with hub.pool.connection() as connection:
        rollup.roll_up(connection, hub.clock())
    assert rollups(hub, device) == [(before, old_bytes, old_bytes)]
    hub.clock.advance(rollup.BUCKET_SECONDS)
    after = rollup.bucket_start(hub.clock())
    insert_sample(hub, "device", device, after, device, mem_used_bytes=new_bytes)
    with hub.pool.connection() as connection:
        rollup.roll_up(connection, hub.clock())
    assert samples(hub, device) == [(before, old_bytes), (after, new_bytes)]
    assert rollups(hub, device) == [(before, old_bytes, old_bytes), (after, new_bytes, new_bytes)]
