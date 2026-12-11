"""ADR-953 decision 1, "Values stored under the old formula" (REVIEW.md, "A new formula, old data"): the runner's RAM
reading changed (app memory + wired + compressed instead of `Pages active` + wired + compressed). The hub converts
nothing: the rows of `hub.device_load` measured before the runner's release keep their figures (append-only, E-66),
the device's current score and its stored `device.capacity` are replaced by its first heartbeat after the release, and
the score of the old formula stops being fresh two intervals after its last heartbeat (ADR-819 section 6)."""

from __future__ import annotations

from typing import Any

from agent_hub.scheduler.core import LOAD_FRESH_SECONDS, score
from tests.platform.hub.conftest import HubHarness
from tests.platform.hub.events.support import Scene
from tests.platform.hub.stream.support import LiveHub, device_key, wait_for
from tests.platform.hub.stream.test_device_load import CAPACITY, INTERVAL_S, current, rows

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
