"""The volume data set's central work starts (`scripts/hub_test_volume.py`, `Seeder.work_starts`, WORK-DISK): the rows
the seed writes into the hub's queue are tickets that wait - the hub's own count (`starts.waiting`, the source of the
fleet answer's `work_starts`) reports every device with all of its tickets, each reason of the hub twice and the
tickets not judged yet - so the platform overview's page of central work starts lists every device of the fleet."""

from __future__ import annotations

from datetime import timedelta
from typing import Any

import pytest

from agent_hub.capacity import starts
from tests.platform.hub.capacity.test_moves import ROOM, Moves
from tests.platform.hub.device.support import Fleet, org_device_scene
from tests.platform.hub.orgs.support import World
from tests.platform.hub.tasks.support import Desk
from tests.platform.hub.test_volume_cache import Director, script


@pytest.fixture
def scene(world: World, fleet: Fleet) -> Moves:
    desk = Desk(org_device_scene(world))
    desk.online(desk.scene.device, ROOM)
    desk.online(desk.scene.other_device, ROOM)
    return Moves(desk, fleet)


def test_the_volume_seed_writes_central_work_starts_that_wait_for_every_device(scene: Moves) -> None:
    volume: Any = script("hub_test_volume")
    seeder = volume.Seeder(Director(scene.desk.hub.pool))
    _, first = scene.task(state="working")
    _, second = scene.task(state="working")
    seeder.live = [("task-1", first), ("task-2", second)]
    devices = [scene.short.id, scene.room.id]
    at = scene.now()
    with scene.desk.hub.pool.connection() as connection, connection.transaction(), connection.cursor() as cursor:
        cursor.executemany(volume.WORK_START_ROW, seeder.work_starts(devices, at))
    per_device = volume.WORK_STARTS_PER_DEVICE
    with scene.desk.hub.pool.connection() as connection:
        found = starts.waiting(connection, devices, at)
        # still waiting long after the lane started: the lease of every ticket is live for a day
        later = starts.waiting(connection, devices, at + timedelta(hours=12))
    assert sorted(found) == sorted(devices)
    assert {device: (entry["waiting"], entry["reasons"]) for device, entry in later.items()} == {
        device: (entry["waiting"], entry["reasons"]) for device, entry in found.items()
    }
    for device in devices:
        entry = found[device]
        assert entry["waiting"] == per_device
        assert entry["reasons"] == {**dict.fromkeys(starts.REASONS, 2), "new": per_device - 2 * len(starts.REASONS)}
        assert 0 < entry["oldest_seconds"] <= 3600
    # a data set without a live session (shrunk to none) writes no ticket
    seeder.live = []
    assert seeder.work_starts(devices, at) == []
