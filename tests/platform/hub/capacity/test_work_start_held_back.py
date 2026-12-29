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
from agent_hub.crypto.encoding import format_time
from agent_hub.scheduler.core import Capacity
from agent_hub.vm_size import memory_mib
from tests.platform.hub.capacity.test_moves import ROOM, Moves
from tests.platform.hub.capacity.test_work_start import PATH
from tests.platform.hub.capacity.test_work_start_disk import GIB, MINI_FULL, ROOMY, child, m6, sized, ticket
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


def test_the_ticket_keeps_the_figures_of_its_last_judgement(scene: Moves) -> None:
    """`hub.work_start.held`: the figures of the answer with the reason they belong to and the time, those of the next
    judgement after it, and still those once the start got a grant."""
    _, session = scene.task(state="working")
    scene.desk.offline(scene.room)
    client = scene.fleet.client(scene.short)
    kept = "SELECT held FROM hub.work_start"
    for free in (8, 4):
        scene.desk.online(scene.short, {**MINI_FULL, disk.ROOM: free * GIB, "cpus": 8})
        found = _held(client.post(PATH, json=sized(session, 1, 1)).json())
        judged = {name: found[name] for name in ("reason", *held.RESOURCES)}
        assert judged["disk"]["free_mib"] == free * GIB
        [(row,)] = scene.desk.rows(kept)
        assert row == {"at": format_time(scene.now()), **judged}
        scene.desk.hub.clock.advance(4)
    scene.desk.online(scene.short, ROOMY)
    assert client.post(PATH, json=sized(session, 1, 1)).json() == {"state": "grant"}
    assert scene.desk.rows(kept) == [(row,)]


def test_a_wait_says_when_another_device_had_room(scene: Moves) -> None:
    """Red before: a start bound to its session's full device named only that device, although the same judgement had
    found room on the other one (production 2026-12-28). Without room there the sentence says nothing of it."""
    task, session = scene.task(state="working")
    sub = child(scene, task, session)
    scene.desk.online(scene.short, {**MINI_FULL, "cpus": 8})
    scene.desk.online(scene.room, ROOMY)
    client = scene.fleet.client(scene.short)
    found = _held(client.post(PATH, json=sized(sub, 1, 1)).json())
    assert found["reason"] == "disk"
    assert found["message"].endswith(f"8 cores for 1 asked.{held.ELSEWHERE}")
    scene.desk.offline(scene.room)
    scene.desk.hub.clock.advance(4)
    scene.desk.online(scene.short, {**MINI_FULL, "cpus": 8})
    alone = _held(client.post(PATH, json=sized(sub, 1, 1)).json())
    assert alone["message"].endswith("8 cores for 1 asked.")


@pytest.mark.parametrize("reason", sorted(held.TEXTS))
def test_the_sentence_with_room_elsewhere_fits_the_contract_uncut(reason: str) -> None:
    capacity = Capacity.of({**ROOM, disk.ROOM: 1000 * GIB, disk.MAX: 1000 * GIB})
    found = held.held_back(reason, capacity, cpus=16, memory_mib=65536, disk_mib=2000 * GIB, elsewhere=True)
    assert not list(_contract().iter_errors({"state": "waiting", "held_back": found})), found
    assert found["message"].endswith(f" cores for 16 asked.{held.ELSEWHERE}")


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
    """The free disk is the room `disk.judge` weighs: the measured free space less the reserve and the hub's
    promises, or an older runner's room with what a start takes back; none for incomplete or missing figures."""
    measured = {
        **ROOM,
        disk.CONTAINER_FREE: 50 * GIB,
        disk.CONTAINER_GROWTH: 10 * GIB,
        disk.RECLAIM: 2 * GIB,
    }
    reserved = disk.Reserved(work_mib=5 * GIB)
    assert held.disk_free_mib(Capacity.of(measured), reserved) == (50 - 20 - 5) * GIB
    assert held.disk_free_mib(Capacity.of({**ROOM, disk.ROOM: 8 * GIB, disk.RECLAIM: GIB}), disk.NONE) == 9 * GIB
    assert held.disk_free_mib(Capacity.of(ROOM), disk.NONE) is None
    incomplete = {**ROOM, disk.CONTAINER_GROWTH: 0}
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


def test_a_disk_wait_the_device_can_never_hold_is_no_new_measurement() -> None:
    """Review 2 of #2651: the caller can never hold the disk (`disk.NEVER`, the need above its `MAX`) and the start
    waits for another device that could; its free figure may still hold the need, and the sentence said that the
    figures were being measured again, which no measurement ends. It says why it waits instead (`NEVER_HERE`), and a
    stale judgement below `MAX` keeps `AGAIN`."""
    never = Capacity.of({**ROOM, disk.ROOM: 40 * GIB, disk.MAX: 10 * GIB})
    assert disk.judge(never, 15 * GIB) == disk.NEVER
    found = held.held_back("disk", never, cpus=1, memory_mib=2048, disk_mib=15 * GIB)
    assert found["short"] == ["disk"]
    assert found["disk"] == {"need_mib": 15 * GIB, "free_mib": 40 * GIB}
    assert f": {held.NEVER_HERE}. " in found["message"]
    assert held.AGAIN not in found["message"]
    roomy = Capacity.of({**ROOM, disk.ROOM: 40 * GIB, disk.MAX: 60 * GIB})
    stale = disk.Reserved(image_figures=(("stamp", 1),))
    again = held.held_back("disk", roomy, cpus=1, memory_mib=2048, disk_mib=15 * GIB, reserved=stale)
    assert f": {held.AGAIN}. " in again["message"]
    assert held.NEVER_HERE not in again["message"]


def test_a_placed_start_names_the_reason_of_every_device_and_no_figure_it_did_not_read() -> None:
    """Review 2 of #2233: a work VM placed on any device (`anywhere`) waits for a reason judged over every eligible
    device (`ANYWHERE`), never for the caller's measurement; where the judgement read none of the caller's figures
    (its `turn`) each of them is null and the sentence names the need alone."""
    capacity = Capacity.of({**ROOM, disk.ROOM: 20 * GIB})
    found = held.held_back("disk", capacity, cpus=1, memory_mib=2048, disk_mib=15 * GIB, anywhere=True)
    assert f": {held.ANYWHERE['disk']}. This device has 20.0 GiB of disk free" in found["message"]
    assert held.AGAIN not in found["message"]
    unread = held.held_back("turn", None, cpus=2, memory_mib=4096, disk_mib=15 * GIB, anywhere=True)
    assert unread["short"] == []
    assert unread["disk"]["free_mib"] is None
    assert unread["memory"] == {"need_mib": 4096, "free_mib": None}
    assert unread["cores"] == {"need": 2, "device": None}
    assert unread["message"].startswith(f"Waiting for central VM assignment: {held.TEXTS['turn']}. The VM needs ")
    assert unread["message"].endswith(" of disk, 4.0 GiB of memory and 2 cores.")
    assert not list(_contract().iter_errors({"state": "waiting", "held_back": unread}))


PLACED_WHY = {
    "turn": "an older start of this device goes first",
    "busy": (
        "each device of the workgroup that may take it and holds its disk now is offline, on an old runner, unpaid,"
        " without a fresh load score, failing its starts or held back by its open grants, its CPU or its memory"
    ),
    "disk": "no device of the workgroup that may take it has reported room for its disk now",
    "refused": (
        "only a device that a short while ago refused its placement or let its placement lease expire before the VM"
        " started could take it"
    ),
    "ineligible": "no device of the workgroup takes part in placed work VMs of this size, or this device takes no part",
}
"""Every reason a placed start waits with (`agent_hub.workplace.store.admit` ends `closed` and `impossible` instead)
and its sentence, as Review 2 of #3573 asked it true: `busy` names the order of a decision beside the grants, CPU and
memory, `disk` the reported room, `refused` a placement lease that expired before the start beside a refusal (Review 2
of #3602: a lost running VM leaves its ticket closed), `ineligible` a caller that takes no part."""


@pytest.mark.parametrize("reason", sorted(PLACED_WHY))
def test_each_reason_of_a_placed_wait_has_its_true_sentence_in_the_shape_of_the_contract(reason: str) -> None:
    """Review 2 of #3573: the sentences of a placed wait misstated why a device was left out. The whole sentence of
    each reason, with the caller's figures, fits the contract and `MESSAGE_MAX` uncut."""
    capacity = Capacity.of({**ROOM, disk.ROOM: 8 * GIB, "cpus": 8})
    found = held.held_back(reason, capacity, cpus=2, memory_mib=4096, disk_mib=15 * GIB, anywhere=True)
    assert not list(_contract().iter_errors({"state": "waiting", "held_back": found})), found
    assert found["message"] == (
        f"Waiting for central VM assignment: {PLACED_WHY[reason]}. This device has 8.0 GiB of disk free for 15.0 GiB"
        " needed, 39.1 GiB of memory free for 4.0 GiB needed, and 8 cores for 2 asked."
    )


def test_an_unknown_reason_is_named_as_it_is() -> None:
    found = held.held_back("later_reason", Capacity.of(ROOM), cpus=1, memory_mib=2048, disk_mib=15 * GIB)
    assert found["reason"] == "later_reason"
    assert found["short"] == []
    assert "the reason later_reason" in found["message"]
    assert len(found["message"]) <= held.MESSAGE_MAX
