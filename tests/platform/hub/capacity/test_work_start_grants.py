"""Several work start grants per device (ML-15 of docs/platform/runner-host-inventory.md, defect b; the module
docstring of `agent_hub.capacity.starts`, "Several grants per device").

Production on 2026-12-22: the hub granted one work start per device at a time, and each grant stayed open for the 10 to
15 s its VM booted, so a device with room for several work VMs started them one after another while their tickets
waited. A device that reports its measured disk and its free RAM now takes a start beside its open grants as long as
its room holds it - its disk with every grant counted, its RAM with everything booked there - and never more: the
placement lock serializes the judgements, so two starts judged at once never take the same room. A device without
those figures keeps one grant at a time.
"""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from threading import Barrier
from typing import Any

import pytest

from agent_hub import vm_size
from agent_hub.capacity import disk, starts
from agent_hub.scheduler.core import Capacity
from tests.platform.hub.capacity.test_moves import ROOM, Moves
from tests.platform.hub.capacity.test_work_start import PATH
from tests.platform.hub.capacity.test_work_start_disk import GIB, ROOMY, _settled, m6, sized, ticket
from tests.platform.hub.device.support import Fleet, org_device_scene
from tests.platform.hub.orgs.support import World
from tests.platform.hub.tasks.support import Desk

NEED_MIB = vm_size.memory_mib(1, "M6")
NEED_DISK = disk.need_mib(1, "M6")
"""The RAM and the disk of a work VM of one core of the class sold (M6)."""
TWO = {
    **ROOM,
    disk.CONTAINER_FREE: 2 * NEED_DISK + 5 * GIB,
    disk.CONTAINER_GROWTH: 0,
    disk.RECLAIM: 0,
    disk.MAX: 188 * GIB,
}
"""Measured disk for two work VMs of one core, and the RAM of `ROOM` for many: room for both starts."""
ONE_DISK = {**TWO, disk.CONTAINER_FREE: NEED_DISK + 5 * GIB}
"""Measured disk for one of them only."""
ONE_RAM = {**TWO, "vm_memory_budget_mib": 4 * NEED_MIB, "memory_free_mib": NEED_MIB + NEED_MIB // 2}
"""The disk for both, the free RAM for one of them only (the capacity warning off: a tenth of the budget is free)."""


@pytest.fixture
def scene(world: World, fleet: Fleet) -> Moves:
    """The session's device `short` and the other device `room`, both of the class sold (M6)."""
    desk = Desk(org_device_scene(world))
    desk.online(desk.scene.device, ROOM)
    desk.online(desk.scene.other_device, ROOM)
    moves = Moves(desk, fleet)
    m6(moves, moves.short, moves.room)
    return moves


def _measured(scene: Moves, figures: dict[str, int], *sessions: str) -> None:
    """Only the sessions' device online, reporting `figures` measured 30 s ago, so every grant made now counts against
    its disk (`diskroom.RESERVED_SQL`); the sessions named their session VMs long before, so nothing else is reserved."""
    scene.desk.offline(scene.room)
    _settled(scene, *sessions)
    scene.desk.online(scene.short, figures)
    scene.desk.execute(
        "UPDATE hub.device SET updated_at = %s WHERE id = %s", scene.now() - timedelta(seconds=30), scene.short.id
    )


def _at_once(scene: Moves, sessions: list[str]) -> list[str]:
    """Each session polls a new ticket of one core at the same moment, each from its own client; their answers in the
    order of `sessions`."""
    barrier = Barrier(len(sessions))

    def start(index: int) -> str:
        client = scene.fleet.client(scene.short)
        barrier.wait(timeout=5)
        return str(client.post(PATH, json=sized(sessions[index], index + 1, 1)).json()["state"])

    with ThreadPoolExecutor(max_workers=len(sessions)) as workers:
        return list(workers.map(start, range(len(sessions))))


def _open_grants(scene: Moves) -> list[tuple[Any, ...]]:
    """The RAM and the disk of every open grant on the sessions' device."""
    return scene.desk.rows(
        "SELECT memory_mib, disk_mib FROM hub.work_start WHERE target = %s AND closed_at IS NULL", scene.short.id
    )


def test_two_starts_at_once_on_a_device_with_room_for_both_get_both_grants(scene: Moves) -> None:
    """Defect b: both starts are granted at once, and together they stay within the device's room."""
    sessions = [scene.task(state="working")[1] for _ in range(2)]
    _measured(scene, TWO, *sessions)
    assert starts.several(Capacity.of(TWO))
    assert _at_once(scene, sessions) == ["grant", "grant"]
    granted = _open_grants(scene)
    assert len(granted) == 2
    assert sum(mib for _memory, mib in granted) <= TWO[disk.CONTAINER_FREE]
    assert sum(mib for mib, _disk in granted) <= Capacity.of(TWO).host_free_mib


def test_two_starts_at_once_on_a_disk_for_one_give_one_grant(scene: Moves) -> None:
    """The second judgement counts the first grant's disk: it waits for the disk, the device never takes both."""
    sessions = [scene.task(state="working")[1] for _ in range(2)]
    _measured(scene, ONE_DISK, *sessions)
    answers = _at_once(scene, sessions)
    assert sorted(answers) == ["grant", "waiting"], answers
    assert ticket(scene, sessions[answers.index("waiting")])[0][:2] == (None, "disk")
    assert len(_open_grants(scene)) == 1


def test_two_starts_at_once_on_ram_for_one_give_one_grant_and_the_next_after_its_close(scene: Moves) -> None:
    """The second judgement counts the first grant's RAM among the device's bookings: it waits with the reason `busy`,
    and is granted at its next judgement once the first grant closed."""
    sessions = [scene.task(state="working")[1] for _ in range(2)]
    _measured(scene, ONE_RAM, *sessions)
    answers = _at_once(scene, sessions)
    assert sorted(answers) == ["grant", "waiting"], answers
    winner, loser = answers.index("grant"), answers.index("waiting")
    assert ticket(scene, sessions[loser])[0][:2] == (None, "busy")
    assert len(_open_grants(scene)) == 1
    client = scene.fleet.client(scene.short)
    closed = client.post(PATH, json=sized(sessions[winner], winner + 1, 1, action="close")).json()
    assert closed == {"state": "closed"}
    scene.desk.hub.clock.advance(int(starts.RETRY.total_seconds()) + 1)
    assert client.post(PATH, json=sized(sessions[loser], loser + 1, 1)).json() == {"state": "grant"}


def test_a_device_without_its_measured_disk_holds_one_grant_at_a_time(scene: Moves) -> None:
    """The class figures of WORK-DISK.md hold no reservation of the hub, so it could not count a second grant against
    the disk: such a device takes one start at a time, as before."""
    first, second = (scene.task(state="working")[1] for _ in range(2))
    scene.desk.offline(scene.room)
    scene.desk.online(scene.short, ROOMY)
    assert not starts.several(Capacity.of(ROOMY))
    client = scene.fleet.client(scene.short)
    assert client.post(PATH, json=sized(first, 1, 1)).json() == {"state": "grant"}
    assert client.post(PATH, json=sized(second, 2, 1)).json() == {"state": "waiting"}
    assert ticket(scene, second)[0][:2] == (None, "busy")
