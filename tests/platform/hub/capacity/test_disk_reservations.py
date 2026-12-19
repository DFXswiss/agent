"""What the hub granted on a device since it measured its disk (#1855, `agent_hub.scheduler.diskroom.reservations`).

The review of #1855 at 89f8827: no caller passed what the hub had granted since the device's last heartbeat, so a
grant closed before the next heartbeat - its VM not in the measured growth yet - left its disk free on paper, and a
second start could be granted on the same disk. Now every work start granted and every session VM created since the
device's capacity last changed counts once - not after the measurement that holds it (never twice), not beyond
`WINDOW`, and never the ticket judged now (a ticket judged again loses its grant time).
"""

from __future__ import annotations

from datetime import timedelta

import pytest

from agent_hub.scheduler import diskroom
from tests.platform.hub.capacity.test_moves import ROOM, Moves
from tests.platform.hub.device.support import Fleet, org_device_scene
from tests.platform.hub.orgs.support import World
from tests.platform.hub.tasks.support import Desk

GIB = 1024


@pytest.fixture
def scene(world: World, fleet: Fleet) -> Moves:
    desk = Desk(org_device_scene(world))
    desk.online(desk.scene.device, ROOM)
    desk.online(desk.scene.other_device, ROOM)
    return Moves(desk, fleet)


def grant(scene: Moves, session: str, ticket: int, *, gib: int, granted: object, closed: object = None) -> None:
    device = scene.short.id
    now = scene.now()
    scene.desk.execute(
        "INSERT INTO hub.work_start (session_id, ticket, caller, kind, cpus, memory_mib, disk_mib, created_at,"
        " expires_at, retry_at, target, closed_at, granted_at) VALUES (%s, %s, %s, 'work', 1, 2048, %s, %s, %s, %s,"
        " %s, %s, %s)",
        session,
        f"{ticket:016x}",
        device,
        gib * GIB,
        now,
        now + timedelta(minutes=1),
        now,
        device if closed is None and granted is not None else None,
        closed,
        granted,
    )


def reserved(scene: Moves) -> diskroom.Reserved:
    with scene.desk.hub.pool.connection() as connection:
        found = diskroom.reservations(connection, [str(scene.short.id)], scene.now())
    return found[str(scene.short.id)]


def test_grants_and_new_session_vms_count_once_until_the_device_measures_them(scene: Moves) -> None:
    now = scene.now()
    measured_at = now - timedelta(seconds=30)
    scene.desk.execute("UPDATE hub.device SET updated_at = %s WHERE id = %s", measured_at, scene.short.id)
    _task, session = scene.task()
    grant(scene, session, 1, gib=15, granted=now - timedelta(seconds=10))  # open, granted after the measurement
    grant(scene, session, 2, gib=30, granted=now - timedelta(seconds=5), closed=now)  # closed before the next heartbeat
    grant(scene, session, 3, gib=60, granted=measured_at - timedelta(seconds=1), closed=now)  # in the measurement
    grant(scene, session, 4, gib=120, granted=None)  # judged again: its grant is void, it never counts itself
    vm = scene.desk.vm(scene.short, "running")  # a session VM created now with its 20 GiB
    assert reserved(scene) == diskroom.Reserved(work_mib=45 * GIB, session_mib=20 * GIB)

    # the next heartbeat measures them: its changed capacity moves `updated_at`, and nothing counts twice
    scene.desk.execute(
        "UPDATE hub.device SET updated_at = %s WHERE id = %s", now + timedelta(seconds=1), scene.short.id
    )
    assert reserved(scene) == diskroom.Reserved()
    assert vm


def test_a_reservation_ends_with_its_window(scene: Moves) -> None:
    """A device whose capacity did not change for a long time: a grant older than `WINDOW` (its VM never came, or is
    long measured) frees its disk."""
    now = scene.now()
    scene.desk.execute("UPDATE hub.device SET updated_at = %s WHERE id = %s", now - timedelta(hours=1), scene.short.id)
    _task, session = scene.task()
    grant(scene, session, 1, gib=15, granted=now - diskroom.WINDOW - timedelta(seconds=1), closed=now)
    grant(scene, session, 2, gib=30, granted=now - diskroom.WINDOW + timedelta(seconds=10), closed=now)
    assert reserved(scene) == diskroom.Reserved(work_mib=30 * GIB)
