"""`POST /v1/device/work-start` reads the disk reservations of a device once per call (V23 of the hub call inventory,
`agent_hub.scheduler.diskroom.Reads`).

#2163 caught three reads of the reservations (`diskroom.RESERVED_SQL`) in one call of 151.3 ms (25.9, 22.1 and 12.9 ms).
Counted per request at production volume (V23): a main session's admission read them four times - for the caller, with
the workgroup's candidates, in their refresh and in the refresh of the plan of a move - the disk paths, the due poll and
a pinned start without a grant three times, a placed run twice and a work VM placed anywhere three times. Every read
of them in a judgement - `starts._admit`, `starts._admit_run` and the work VM placed anywhere
(`agent_hub.workplace.store.admit`) - comes after the placement lock (`starts.dispatch` takes it first), and every
promise of disk is written under that lock, so the first read of a device is the deciding one (#1855, ADR-1452). Here
each path of a judgement reads each device's reservations at most once, and two starts judged at the same time on a
device with the disk for one still give exactly one grant: the other sees the first one's disk taken.
"""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from threading import Barrier
from typing import Any

import pytest

from agent_hub.capacity import disk
from agent_hub.scheduler import diskroom
from tests.platform.hub.capacity.test_moves import ROOM, Moves
from tests.platform.hub.capacity.test_run_placement import operation, placed, poll
from tests.platform.hub.capacity.test_work_start import PATH, judged, waits
from tests.platform.hub.capacity.test_work_start_disk import GIB, MINI_FULL, ROOMY, _settled, child, m6, sized, ticket
from tests.platform.hub.capacity.test_work_start_placed import announced
from tests.platform.hub.device.support import Fleet, org_device_scene
from tests.platform.hub.orgs.support import World
from tests.platform.hub.tasks.support import Desk


@pytest.fixture
def scene(world: World, fleet: Fleet) -> Moves:
    """The scene of `test_work_start_disk`: the session's device `short` and the other device `room`, both online with
    RAM to spare and of the class sold (M6)."""
    desk = Desk(org_device_scene(world))
    desk.online(desk.scene.device, ROOM)
    desk.online(desk.scene.other_device, ROOM)
    moves = Moves(desk, fleet)
    m6(moves, moves.short, moves.room)
    return moves


@pytest.fixture
def reads(monkeypatch: pytest.MonkeyPatch) -> list[list[str]]:
    """From now on every statement of the disk reservations (`diskroom.reservations`, one `RESERVED_SQL` each) appends
    the devices it read."""
    found: list[list[str]] = []
    original = diskroom.reservations

    def counted(connection: Any, devices: Any, now: Any, **options: Any) -> dict[str, diskroom.Reserved]:
        asked = sorted(set(devices))
        found.append(asked)
        return original(connection, asked, now, **options)

    monkeypatch.setattr(diskroom, "reservations", counted)
    return found


def _once(found: list[list[str]]) -> None:
    """No device was read twice in the call."""
    devices = [device for read in found for device in read]
    assert len(devices) == len(set(devices)), found


def test_a_main_session_reads_the_reservations_once_whether_it_moves_waits_or_is_granted(
    scene: Moves, reads: list[list[str]]
) -> None:
    """The judgement of a main session reads the workgroup's candidates, refreshes them under its turn and may plan a
    move: one statement of the reservations for all of it, the caller's own disk included - before, four."""
    _, moving = scene.task(state="working")
    _, waiting = scene.task(state="working")
    _, granted = scene.task(state="working")
    short, room = str(scene.short.id), str(scene.room.id)
    scene.desk.online(scene.short, ROOMY, load=(55, 30))
    scene.desk.online(scene.room, ROOMY, load=(5, 10))
    client = scene.fleet.client(scene.short)
    reads.clear()
    assert client.post(PATH, json=sized(moving, 1, 1)).json() == {"state": "moving"}
    assert reads == [sorted([short, room])], reads
    # the caller waits for its disk while the other device has it, and no device takes part in moves: the record of
    # room elsewhere weighs the other device with the same reservations
    scene.desk.execute("UPDATE hub.device SET features = array_remove(features, 'capacity.move')")
    scene.desk.online(scene.short, MINI_FULL, load=(55, 30))
    reads.clear()
    assert waits(client.post(PATH, json=sized(waiting, 2, 2)).json()) == ("waiting", "disk")
    assert ticket(scene, waiting)[0][1] == "disk"
    assert reads == [sorted([short, room])], reads
    scene.desk.online(scene.short, ROOMY, load=(55, 30))
    scene.desk.offline(scene.room)
    reads.clear()
    assert client.post(PATH, json=sized(granted, 3, 1)).json() == {"state": "grant"}
    assert len(reads) == 1, reads
    _once(reads)


def test_a_subagent_reads_its_device_first_and_the_others_only_for_the_record(
    scene: Moves, reads: list[list[str]]
) -> None:
    """A pinned start judges its own device alone: a grant reads only the caller's reservations. Without a grant the
    record of room elsewhere reads the workgroup's candidates - the other devices' reservations, never the caller's a
    second time."""
    task, session = scene.task(state="working")
    first, second = child(scene, task, session), child(scene, task, session)
    short, room = str(scene.short.id), str(scene.room.id)
    scene.desk.online(scene.short, ROOMY)
    scene.desk.online(scene.room, ROOMY)
    client = scene.fleet.client(scene.short)
    reads.clear()
    assert client.post(PATH, json=sized(first, 1, 1)).json() == {"state": "grant"}
    assert reads == [[short]], reads
    assert client.post(PATH, json=sized(first, 1, 1, action="close")).json() == {"state": "closed"}
    scene.desk.online(scene.short, MINI_FULL)
    reads.clear()
    assert waits(client.post(PATH, json=sized(second, 2, 2)).json()) == ("waiting", "disk")
    assert scene.desk.rows("SELECT reason, room_elsewhere FROM hub.work_start WHERE session_id=%s", second) == [
        ("disk", True)
    ]
    assert reads == [[short], [room]], reads
    _once(reads)


def test_a_placed_run_reads_the_reservations_of_its_targets_once(scene: Moves, reads: list[list[str]]) -> None:
    """The admission of a `test.run` (kind `run`, ADR-1776) reads its targets' reservations with the candidates and
    ranks them on the same read after the placement lock - before, a second statement in the refresh."""
    placed(scene, scene.short, scene.room)
    scene.desk.online(scene.short, ROOMY)
    scene.desk.online(scene.room, ROOMY)
    _, session = scene.task(state="working")
    op = operation(scene, session)
    reads.clear()
    assert poll(scene, session, op).json()["state"] == "placed"
    assert len(reads) == 1, reads
    _once(reads)


@pytest.mark.parametrize("extra", [{}, {"unready": "image"}], ids=["plain", "unready"])
def test_a_work_vm_placed_anywhere_reads_the_reservations_once(
    scene: Moves, reads: list[list[str]], extra: dict[str, str]
) -> None:
    """A work start placed on any eligible device (`agent_hub.workplace.store.admit`, the switch `work_vm_anywhere`
    on in this suite and the feature `work.placed`) judges its targets' disk with every reservation, its own
    workgroup's included, on the same read as its candidates and their refresh - before, three statements. A start
    whose own device cannot take it (`unready`) reads nothing more."""
    announced(scene, scene.short, scene.room)
    scene.desk.online(scene.short, ROOMY)
    scene.desk.online(scene.room, ROOMY)
    _, session = scene.task(state="working")
    reads.clear()
    body = {**sized(session, 1, 1), **extra}
    assert scene.fleet.client(scene.short).post(PATH, json=body).json()["state"] == "placed"
    assert len(reads) == 1, reads
    _once(reads)


ONE_START = {
    **ROOM,
    disk.CONTAINER_FREE: diskroom.reserve_mib() + 20 * GIB,
    disk.CONTAINER_GROWTH: 0,
    disk.RECLAIM: 0,
    disk.MAX: 188 * GIB,
}
"""Measured disk above the reserve for one work VM of one core (15 GiB on M6), not for two. The measured figures
(DISK-MEASURED.md) are what the reservations are judged against and what lets a device hold several grants
(`starts.several`, ML-15): with the class figures of WORK-DISK.md alone the hub reserves nothing, and the second start
waited `busy` behind the device's one grant instead of `disk` - the failure of this test on develop 7fdb2387."""


def test_two_starts_judged_at_once_on_a_disk_for_one_give_one_grant(scene: Moves, reads: list[list[str]]) -> None:
    """Two main sessions of the same device poll at the same moment while its disk holds one work VM: the placement
    lock serializes their judgements, the second reads the reservations after the first committed its grant, so it
    waits with the reason `disk` - the disk counted as taken; the device may hold several grants, so no one-grant rule
    hides it - as before the reservations were read once per call. Each judgement made one statement of them."""
    sessions = [scene.task(state="working")[1] for _ in range(2)]
    scene.desk.offline(scene.room)
    _settled(scene, *sessions)
    scene.desk.online(scene.short, ONE_START)
    # the device measured before the grants: each grant made now counts as reserved (`diskroom.RESERVED_SQL`)
    scene.desk.execute(
        "UPDATE hub.device SET updated_at = %s WHERE id = %s", scene.now() - timedelta(seconds=30), scene.short.id
    )
    barrier = Barrier(2)

    def start(index: int) -> str:
        client = scene.fleet.client(scene.short)
        barrier.wait(timeout=5)
        return str(judged(lambda: client.post(PATH, json=sized(sessions[index], index + 1, 1)).json())["state"])

    reads.clear()
    with ThreadPoolExecutor(max_workers=2) as workers:
        answers = list(workers.map(start, range(2)))
    assert sorted(answers) == ["grant", "waiting"], answers
    loser = sessions[answers.index("waiting")]
    assert ticket(scene, loser)[0][:2] == (None, "disk")
    assert scene.desk.rows("SELECT count(*) FROM hub.work_start WHERE target IS NOT NULL") == [(1,)]
    assert len(reads) == 2, reads
    assert all(str(scene.short.id) in read for read in reads), reads
