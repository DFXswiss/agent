"""Why a waiting work start waits, as the hub names it (ML-16, `agent_hub.capacity.held`,
contracts/changes/ML-16-WORK-START-HELD-BACK.md).

The scene of defect c of docs/platform/runner-host-inventory.md: a ticket waited with the reason `disk`, while the
device logged `held_back=none` and the session read only "Waiting for central VM assignment". The answer `waiting` of
a judgement now names the reason and the figures of disk, memory and cores of the caller's device.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import jsonschema
import pytest

from agent_hub.capacity import disk, held
from agent_hub.scheduler.core import Capacity
from agent_hub.vm_size import memory_mib
from tests.platform.hub.capacity.test_moves import ROOM, Moves
from tests.platform.hub.capacity.test_work_start import PATH
from tests.platform.hub.capacity.test_work_start_disk import GIB, MINI_FULL, m6, sized, ticket
from tests.platform.hub.device.support import Fleet, org_device_scene
from tests.platform.hub.orgs.support import World
from tests.platform.hub.tasks.support import Desk

REPO_ROOT = Path(__file__).resolve().parents[4]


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


def _contract() -> jsonschema.Draft202012Validator:
    path = REPO_ROOT / "contracts" / "api" / "device-work-start.response.json"
    return jsonschema.Draft202012Validator(json.loads(path.read_text(encoding="utf-8")))


def _held(answer: dict[str, Any]) -> dict[str, Any]:
    assert answer["state"] == "waiting"
    assert not list(_contract().iter_errors(answer)), answer
    found: dict[str, Any] = answer["held_back"]
    return found


def test_a_disk_wait_names_the_disk_with_its_figures(scene: Moves) -> None:
    """The production case: RAM and cores to spare, 8 GiB of disk for a VM of 15 GiB."""
    _, session = scene.task(state="working")
    scene.desk.offline(scene.room)
    scene.desk.online(scene.short, {**MINI_FULL, "cpus": 8})
    found = _held(scene.fleet.client(scene.short).post(PATH, json=sized(session, 1, 1)).json())
    assert ticket(scene, session) == [(None, "disk", 15 * GIB, False)]
    assert found["reason"] == "disk"
    assert found["short"] == ["disk"]
    assert found["disk"] == {"need_mib": 15 * GIB, "free_mib": 8 * GIB}
    assert found["memory"] == {"need_mib": memory_mib(1, "M6"), "free_mib": 40000}
    assert found["cores"] == {"need": 1, "device": 8}
    assert "the disk of this device does not hold the VM now" in found["message"]
    assert "8.0 GiB of disk free for 15.0 GiB needed" in found["message"]


def test_a_wait_on_a_device_short_of_memory_names_the_memory(scene: Moves) -> None:
    """Another start holds the device's grant (`busy`); its free RAM is below the start's need."""
    first, second = (scene.task(state="working")[1] for _ in range(2))
    scene.desk.offline(scene.room)
    scene.desk.online(scene.short, {**ROOM, "memory_free_mib": 1024, "cpus": 8})
    client = scene.fleet.client(scene.short)
    assert client.post(PATH, json=sized(first, 1, 1)).json() == {"state": "grant"}
    found = _held(client.post(PATH, json=sized(second, 2, 1)).json())
    assert found["reason"] == "busy"
    assert found["short"] == ["memory"]
    assert found["memory"] == {"need_mib": memory_mib(1, "M6"), "free_mib": 1024}
    assert found["disk"] == {"need_mib": 15 * GIB, "free_mib": None}  # the device reports no disk figures
    assert "1.0 GiB of memory free" in found["message"]


def test_a_wait_on_a_device_with_fewer_cores_names_the_cores(scene: Moves) -> None:
    """The device reports one core while the start asks for two (an offered size of its class)."""
    first, second = (scene.task(state="working")[1] for _ in range(2))
    scene.desk.offline(scene.room)
    scene.desk.online(scene.short, {**ROOM, "cpus": 1})
    client = scene.fleet.client(scene.short)
    assert client.post(PATH, json=sized(first, 1, 1)).json() == {"state": "grant"}
    found = _held(client.post(PATH, json=sized(second, 2, 2)).json())
    assert found["reason"] == "busy"
    assert found["short"] == ["cores"]
    assert found["cores"] == {"need": 2, "device": 1}
    assert "1 cores for 2 asked" in found["message"]


def test_a_poll_before_its_retry_time_answers_as_before(scene: Moves) -> None:
    """Only a judgement names the reason: a poll it answers without one carries no field, and the runner keeps the
    last one it got."""
    _, session = scene.task(state="working")
    scene.desk.offline(scene.room)
    scene.desk.online(scene.short, MINI_FULL)
    client = scene.fleet.client(scene.short)
    assert "held_back" in client.post(PATH, json=sized(session, 1, 1)).json()
    assert client.post(PATH, json=sized(session, 1, 1)).json() == {"state": "waiting"}


def test_a_grant_carries_no_reason(scene: Moves) -> None:
    _, session = scene.task(state="working")
    scene.desk.offline(scene.room)
    assert scene.fleet.client(scene.short).post(PATH, json=sized(session, 1, 1)).json() == {"state": "grant"}


def test_the_figures_follow_the_judgement_of_the_disk() -> None:
    """The free disk is the room `disk.judge` weighs: the measured volumes less the hub's reservations plus what a
    start takes back by itself, or an older runner's room; none for incomplete or missing figures."""
    measured = {
        **ROOM,
        disk.CONTAINER_FREE: 50 * GIB,
        disk.CONTAINER_GROWTH: 10 * GIB,
        disk.RECLAIM: 2 * GIB,
    }
    reserved = disk.Reserved(work_mib=5 * GIB)
    room = 50 * GIB - 10 * GIB - disk.HEADROOM_MIB - reserved.container_mib + 2 * GIB
    assert held.disk_free_mib(Capacity.of(measured), reserved) == max(room, 0)
    assert held.disk_free_mib(Capacity.of({**ROOM, disk.ROOM: 8 * GIB, disk.RECLAIM: GIB}), disk.NONE) == 9 * GIB
    assert held.disk_free_mib(Capacity.of(ROOM), disk.NONE) is None
    incomplete = {**ROOM, disk.CONTAINER_FREE: 50 * GIB}
    assert held.disk_free_mib(Capacity.of(incomplete), disk.NONE) is None


def test_a_disk_wait_whose_free_disk_holds_the_need_says_the_figures_are_measured_again() -> None:
    """Review 2 of #2233: `disk.judge` waits without a measured shortfall while the figures changed between the reads
    of the figures and of the reservations (`Reserved.measured`, a heartbeat in between); the sentence read "20.0 GiB
    of disk free for 15.0 GiB needed" with "does not hold the VM now". A shortfall keeps the sentence of before."""
    capacity = Capacity.of({**ROOM, disk.ROOM: 20 * GIB})
    stale = disk.Reserved(image_figures=(("stamp", 1),))  # judged against other figures than these
    assert disk.judge(capacity, 15 * GIB, reserved=stale) == disk.LATER
    found = held.held_back("disk", capacity, cpus=1, memory_mib=2048, disk_mib=15 * GIB, reserved=stale)
    assert found["short"] == ["disk"]
    assert found["disk"] == {"need_mib": 15 * GIB, "free_mib": 20 * GIB}
    assert f": {held.AGAIN}. " in found["message"]
    assert held.TEXTS["disk"] not in found["message"]
    full = Capacity.of({**ROOM, disk.ROOM: 8 * GIB})
    short = held.held_back("disk", full, cpus=1, memory_mib=2048, disk_mib=15 * GIB)
    assert f": {held.TEXTS['disk']}. " in short["message"]
    assert held.AGAIN not in short["message"]


def test_an_unknown_reason_is_named_as_it_is() -> None:
    found = held.held_back("later_reason", Capacity.of(ROOM), cpus=1, memory_mib=2048, disk_mib=15 * GIB)
    assert found["reason"] == "later_reason"
    assert found["short"] == []
    assert "the reason later_reason" in found["message"]
    assert len(found["message"]) <= held.MESSAGE_MAX
