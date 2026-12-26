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
    scene.desk.execute("UPDATE hub.session SET vm_id = %s WHERE id = %s", vm, session)  # the runner named it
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
    found = reserved(scene)
    assert (found.work_mib, found.session_mib) == (30 * GIB, 0)


def test_a_heartbeat_measured_before_a_grant_never_ends_its_reservation(scene: Moves) -> None:
    """Review 2 of #1855: the hub receives a heartbeat after a grant whose disk it was measured without. A device that
    says when it measured (`disk_measured_s`) keeps every grant after that time less `SKEW`; one that does not keeps
    those after the receive time, as before."""
    now = scene.now()
    _task, session = scene.task()
    grant(scene, session, 1, gib=15, granted=now - timedelta(seconds=10), closed=now)
    grant(scene, session, 2, gib=30, granted=now - timedelta(seconds=200), closed=now)  # long in the measurement
    scene.desk.execute("UPDATE hub.device SET updated_at = %s WHERE id = %s", now, scene.short.id)
    assert reserved(scene).work_mib == 0  # an older runner: its receive time ends both
    measured = int((now - timedelta(seconds=40)).timestamp())
    scene.desk.execute(
        "UPDATE hub.device SET capacity = capacity || jsonb_build_object('disk_measured_s', %s::bigint) WHERE id = %s",
        measured,
        scene.short.id,
    )
    assert reserved(scene).work_mib == 15 * GIB


def test_placed_sessions_reserve_their_session_vm_until_the_runner_names_it(scene: Moves) -> None:
    """Review 2 of #1855: a session placed on the device whose VM the runner has not named yet reserves the disk of a
    session VM of its workgroup; its own placement counts it itself (`Reserved.without`)."""
    _task, session = scene.task()
    found = reserved(scene)
    [(wg, mib)] = found.pending
    assert mib > 0
    assert found.container_mib == mib
    # the claim a ready pool VM of its cores may serve instead (review 1 of #1855 at 8dc1bfc)
    [(claim_wg, cpus, vms)] = found.claims
    assert (claim_wg, vms) == (wg, 1)
    assert found.pool_claims(cpus) == (1, mib)
    assert found.pool_claims(cpus + 1) == (0, 0)
    assert found.without(wg) == diskroom.Reserved()
    assert found.without("another") == found
    vm = scene.desk.vm(scene.short, "running")
    scene.desk.execute("UPDATE hub.session SET vm_id = %s WHERE id = %s", vm, session)
    assert reserved(scene).pending == ()


def test_a_session_placed_beside_a_live_vm_of_its_workgroup_reserves_no_new_vm(scene: Moves) -> None:
    """2026-12-26: every such session kept the disk of a whole new session VM reserved until the runner named its VM,
    so other workgroups and work starts found no room on a device with room. The live VM takes them; the sessions stay
    counted for the work VMs they let expect. A stopped or a deleted VM is no such VM."""
    vm = scene.desk.vm(scene.short, "running")
    scene.task()
    scene.task()
    found = reserved(scene)
    assert (found.pending, found.claims) == ((), ())
    with scene.desk.hub.pool.connection() as connection:
        [counted] = diskroom.reservations(connection, [str(scene.short.id)], scene.now(), sessions=True).values()
    assert [count for _wg, count in counted.sessions] == [2]
    for state in ("stopped", "deleted"):
        scene.desk.execute("UPDATE hub.vm SET state = %s WHERE id = %s", state, vm)
        found = reserved(scene)
        [(wg, mib)] = found.pending  # two sessions of one workgroup: one new VM by the placement's count
        assert mib > 0
        assert found.without(wg).pending == ()  # its own placement counts it in its own fit


def test_the_new_vms_follow_the_placement_s_count() -> None:
    """`pending_vms`: for a runner that measures each VM's room none beside a live VM, else one; for an older one one
    per `sessions_per_vm` sessions - the number `Candidate.fit` counts as `pending_new`; `_pending` names the disk of
    the workgroup's session VM."""
    assert [diskroom.pending_vms(n, 0) for n in (0, 1, 5)] == [0, 1, 1]
    assert [diskroom.pending_vms(n, 0, live=True) for n in (0, 1, 5)] == [0, 0, 0]
    assert [diskroom.pending_vms(n, 2) for n in (1, 2, 3, 4)] == [1, 1, 2, 2]
    assert diskroom.pending_vms(3, 2, live=True) == 2
    assert diskroom._pending(["wg:4:3:0"], "M6", 0) == (("wg", 60 * GIB),)
    assert diskroom._pending(["wg:4:3:1"], "M6", 0) == ()
    assert diskroom._pending(["wg:4:3:0"], "M6", 1) == (("wg", 3 * 60 * GIB),)


def test_a_placement_reads_the_reservations_again_after_the_placement_lock(scene: Moves) -> None:
    """The candidates of a placement are read before the placement lock; what another transaction promised meanwhile
    - here a work start granted on the device - counts in the decision, because `refreshed` reads the reservations
    again after the lock."""
    from agent_hub.scheduler import load  # noqa: PLC0415 - only this test

    now = scene.now()
    scene.desk.execute(
        "UPDATE hub.device SET updated_at = %s WHERE id = %s", now - timedelta(seconds=30), scene.short.id
    )
    _task, session = scene.task()
    online = scene.context.config.device_online_seconds
    with scene.desk.hub.pool.connection() as connection:
        wg = connection.execute("SELECT wg_id::text FROM hub.session WHERE id = %s", (session,)).fetchone()[0]
        before = {item.device_id: item for item in load.candidates(connection, wg, now, online)}
    device = str(scene.short.id)
    assert before[device].reserved.work_mib == 0
    grant(scene, session, 1, gib=45, granted=now, closed=now)  # committed by another transaction meanwhile
    with scene.desk.hub.pool.connection() as connection, connection.transaction():
        after = {item.device_id: item for item in load.refreshed(connection, list(before.values()))}
    assert after[device].reserved.work_mib == 45 * GIB
    assert after[device].reserved.pending == ()  # its own workgroup's placed session stays its own fit's


def test_a_device_without_a_class_reserves_no_session_vm() -> None:
    assert diskroom._pending(["wg:4:1:0"], None, 0) == ()
    assert diskroom._pending(["wg:4:1:0"], "M6", 0) == (("wg", 60 * GIB),)
    assert diskroom._restarts(["vm-0a1b2c3d:20"]) == (("vm-0a1b2c3d", 20 * GIB),)
    assert diskroom._claims(["wg:4:1:0"], None, 0) == ()
    assert diskroom._claims(["wg:4:3:0"], "M6", 0) == (("wg", 4, 1),)
    assert diskroom._claims(["wg:4:3:1"], "M6", 0) == ()
    assert diskroom._claims(["wg:4:3:0"], "M6", 2) == (("wg", 4, 2),)
