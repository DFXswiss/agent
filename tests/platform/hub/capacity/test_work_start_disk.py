"""The disk of a central work start (contracts/changes/WORK-DISK.md, `agent_hub.capacity.disk`, `starts`).

The scene of production on 2026-12-18: a Mac mini of the class sold (M6) whose VM volume of 228 GiB less the host
reserve of 40 GiB, the running agent VMs, the ready agent pool and the existing work VMs leaves 8 GiB to promise, so
not even a work VM of one core (15 GiB) fits, and a VM of 8 cores (120 GiB) is larger than the 100 GiB volume of a new
mini can ever give one VM; next to it devices with room (the operator's M5 Studios report no disk figures). Before the
change the hub granted such a start on its own device by the RAM alone, the runner refused it for the disk, and the
ticket went round grant and refusal until the runner's deadline - holding the device's one grant and its turn meanwhile.
"""

from __future__ import annotations

import json
from datetime import timedelta
from typing import Any
from uuid import UUID

import pytest

from agent_hub.capacity import disk, held, room, starts
from agent_hub.crypto.encoding import format_time
from agent_hub.scheduler import diskroom, occupancy
from agent_hub.scheduler.core import Capacity
from tests.platform.hub.capacity.test_moves import ROOM, Moves
from tests.platform.hub.capacity.test_work_start import PATH, request, waits
from tests.platform.hub.device.support import Fleet, org_device_scene
from tests.platform.hub.orgs.support import Actor, World, new_id
from tests.platform.hub.tasks.support import Desk

GIB = 1024
MINI_FULL = {
    **ROOM,
    disk.ROOM: 8 * GIB,  # 228 - 40 reserve - 60 agent VMs - 60 ready agent pool - 60 work VMs
    disk.RECLAIM: 0,
    disk.MAX: 188 * GIB,
}
"""The M6 of production: RAM free, 8 GiB of disk left to promise."""
NEW_MINI = {**ROOM, disk.ROOM: 60 * GIB, disk.RECLAIM: 0, disk.MAX: 60 * GIB}
"""A new mini whose work volume of 100 GiB gives one VM at most 60 GiB: a VM of 8 cores never fits."""
ROOMY = {**ROOM, disk.ROOM: 150 * GIB, disk.RECLAIM: 0, disk.MAX: 188 * GIB}
"""A device of the class sold with disk to spare."""


@pytest.fixture
def scene(world: World, fleet: Fleet) -> Moves:
    desk = Desk(org_device_scene(world))
    desk.online(desk.scene.device, ROOM)
    desk.online(desk.scene.other_device, ROOM)
    moves = Moves(desk, fleet)
    m6(moves, moves.short, moves.room)
    return moves


def m6(scene: Moves, *devices: Actor) -> None:
    scene.desk.execute("UPDATE hub.device SET vm_class = 'M6' WHERE id = ANY(%s::uuid[])", [d.id for d in devices])


def sized(
    session: str, ticket: int, cpus: int, action: str = "poll", kind: str = "work", *, scope: str | None = "task"
) -> dict[str, Any]:
    """A request of the session's start; a work start names `scope` as a runner of `KEPT_DISK_VERSION` does (None: it
    names none, as an older runner or one that holds the device state of another hub version, which is never placed,
    `agent_hub.capacity.starts.dispatch`)."""
    named = {"scope": scope} if kind == "work" and scope is not None else {}
    return {**request(session, ticket, action), "cpus": cpus, "kind": kind, **named}


def ticket(scene: Moves, session: str) -> list[tuple[Any, ...]]:
    return scene.desk.rows(
        "SELECT target, reason, disk_mib, closed_at IS NOT NULL FROM hub.work_start WHERE session_id=%s ORDER BY seq",
        session,
    )


def child(scene: Moves, task: str, parent: str) -> str:
    """A working subagent of the task on the short device (depth 1): its work VMs start only there."""
    session = new_id()
    scene.desk.execute(
        "INSERT INTO hub.session (id, task_id, org_id, wg_id, owner_id, device_id, parent_session_id, depth, state,"
        " created_at) VALUES (%s, %s, %s, %s, %s, %s, %s, 1, 'working', %s)",
        session,
        task,
        scene.desk.org,
        scene.desk.wg,
        scene.desk.scene.writer.id,
        scene.short.id,
        parent,
        scene.now(),
    )
    return session


@pytest.mark.parametrize(
    ("figures", "need", "expected"),
    [
        ({}, 30 * GIB, disk.FITS),  # a runner before the figures: its own check decides, as before
        ({disk.ROOM: 8 * GIB, disk.MAX: 188 * GIB}, 15 * GIB, disk.LATER),
        ({disk.ROOM: 8 * GIB, disk.RECLAIM: 15 * GIB, disk.MAX: 188 * GIB}, 15 * GIB, disk.FITS),
        ({disk.ROOM: 8 * GIB, disk.RECLAIM: 6 * GIB, disk.MAX: 188 * GIB}, 15 * GIB, disk.LATER),
        ({disk.ROOM: 60 * GIB, disk.MAX: 60 * GIB}, 120 * GIB, disk.NEVER),
        ({disk.MAX: 60 * GIB}, 120 * GIB, disk.NEVER),  # the bound alone already says never
        ({disk.MAX: 60 * GIB}, 60 * GIB, disk.FITS),
        ({disk.ROOM: 60 * GIB, disk.MAX: 60 * GIB}, 60 * GIB, disk.FITS),
        ({disk.ROOM: 68 * GIB, disk.POOL: 60 * GIB, disk.MAX: 188 * GIB}, 120 * GIB, disk.YIELD),
        ({disk.ROOM: 68 * GIB, disk.POOL: 60 * GIB, disk.MAX: 188 * GIB}, 60 * GIB, disk.FITS),  # no yield needed
        ({disk.ROOM: 8 * GIB, disk.POOL: 60 * GIB, disk.MAX: 188 * GIB}, 120 * GIB, disk.LATER),
        ({disk.ROOM: 68 * GIB, disk.POOL: 32 * GIB, disk.MAX: 100 * GIB}, 120 * GIB, disk.NEVER),
        # Review 1 of 6b97463: a clone of a 50 GiB base holds 50 GiB, also for 1 core (15 GiB by the class row)
        ({disk.ROOM: 20 * GIB, disk.BASE: 50 * GIB, disk.MAX: 188 * GIB}, 15 * GIB, disk.LATER),
        ({disk.ROOM: 20 * GIB, disk.BASE: 50 * GIB, disk.MAX: 40 * GIB}, 15 * GIB, disk.NEVER),
        ({disk.ROOM: 20 * GIB, disk.RECLAIM: 30 * GIB, disk.BASE: 50 * GIB, disk.MAX: 188 * GIB}, 15 * GIB, disk.FITS),
    ],
)
def test_judge(figures: dict[str, int], need: int, expected: str) -> None:
    assert disk.judge(Capacity.of({**ROOM, **figures}), need) == expected


@pytest.mark.parametrize(
    ("figures", "cpus", "weighed"),
    [
        ({disk.CONTAINER_GROWTH: 0}, 12, 16),  # what a start is charged, whatever its size
        ({disk.CONTAINER_GROWTH: 0}, 1, 15),
        ({disk.CONTAINER_GROWTH: 0, disk.BASE: 50 * GIB}, 1, 16),  # its clone is the 50 GiB of the base
        ({disk.ROOM: 0}, 12, 180),  # a runner before the measured figures: the whole disk of the clone
        ({disk.ROOM: 0, disk.BASE: 50 * GIB}, 1, 50),
    ],
)
def test_the_weighed_disk_is_the_least_room_a_start_fits(figures: dict[str, int], cpus: int, weighed: int) -> None:
    """`disk.weighed_mib` names the figure `disk.judge` compares: with exactly that room the start fits, with one MiB
    less it waits. The refusal and the wait before it name it. Red before: a refusal named 15 GiB with a clone base of
    50 GiB, and 16 GiB where the whole disk was weighed; the wait named 16 GiB there as well."""
    need = disk.need_mib(cpus, "M6")

    def with_room(mib: int) -> Capacity:
        room_key, reserve = (disk.ROOM, 0) if disk.ROOM in figures else (disk.CONTAINER_FREE, diskroom.reserve_mib())
        return Capacity.of({**ROOM, **figures, room_key: reserve + mib})

    short = with_room(weighed * GIB - 1)
    assert disk.weighed_mib(short, need) == weighed * GIB
    assert disk.judge(with_room(weighed * GIB), need) == disk.FITS
    assert disk.judge(short, need) == disk.LATER
    refused = starts.waited(None, need, cpus, starts.BACKSTOP, starts.DISK, source=short)
    assert f" s for {weighed} GiB of disk" in refused["message"]
    assert ("sk for fewer cores" in refused["message"]) is (weighed == 180)  # only there a smaller size needs less
    waiting = held.held_back("disk", short, cpus=cpus, memory_mib=2048, disk_mib=need)
    assert waiting["disk"] == {"need_mib": weighed * GIB, "free_mib": weighed * GIB - 1}
    assert held.TEXTS["disk"] in waiting["message"]


@pytest.mark.parametrize(
    ("base", "cpus", "clone", "fewer"),
    [(0, 12, 180, True), (100, 12, 180, True), (100, 2, 100, False), (180, 12, 180, False), (100, 1, 100, False)],
)
def test_a_size_the_device_can_never_hold_is_named_whole(base: int, cpus: int, clone: int, fewer: bool) -> None:
    """Review 1 of #4129: a device with 200 GiB free gives one VM at most 60 GiB, and a start that waited for another
    device was refused "for 16 GiB of disk" for want of room, without the advice that helps. It names the whole disk of
    the clone and that bound, and advises fewer cores where a smaller size needs less than this one."""
    free = {disk.CONTAINER_FREE: diskroom.reserve_mib() + 200 * GIB, disk.BASE: base * GIB, disk.MAX: 60 * GIB}
    source, need = Capacity.of({**ROOM, **free}), disk.need_mib(cpus, "M6")
    assert disk.judge(source, need) == disk.NEVER
    refused = starts.waited(
        60 * GIB, need, cpus, starts.BACKSTOP, starts.DISK, source=source, bound="the device of its session"
    )["message"]
    assert f" s for {clone} GiB of disk on the device of its session" in refused
    assert "and that device gives one VM at most 60 GiB. " in refused
    assert ("sk for fewer cores" in refused) is fewer
    waiting = held.held_back("disk", source, cpus=cpus, memory_mib=2048, disk_mib=need)
    assert waiting["disk"] == {"need_mib": clone * GIB, "free_mib": 200 * GIB}
    assert held.NEVER_HERE in waiting["message"]


def test_a_refusal_never_cuts_a_disk_figure() -> None:
    """Review 2 of #4154: a device that gives one VM 60.5 GiB was named with 60 GiB, and a clone base likewise."""
    most, base = 60 * GIB + 512, 70 * GIB + 256
    source = Capacity.of({**ROOM, disk.CONTAINER_FREE: 0, disk.BASE: base, disk.MAX: most})
    bound = "the device of its session"
    waited = starts.waited(most, 15 * GIB, 1, starts.BACKSTOP, starts.DISK, source=source, bound=bound)["message"]
    assert f" s for {base} MiB of disk on {bound}" in waited
    assert f"that device gives one VM at most {most} MiB. " in waited
    never = starts.impossible(most, 120 * GIB, 8)["message"]
    assert "needs 120 GiB of disk" in never
    assert f"at most {most} MiB. " in never


def test_a_legacy_device_whose_clone_base_is_the_size_advises_no_smaller_one() -> None:
    """Review 1 of #4129: every size needs the 30 GiB of the clone base there, so fewer cores do not help."""
    source = Capacity.of({**ROOM, disk.ROOM: 0, disk.BASE: 30 * GIB})
    refused = starts.waited(None, 30 * GIB, 2, starts.BACKSTOP, starts.DISK, source=source)
    assert " s for 30 GiB of disk" in refused["message"]
    assert "fewer cores" not in refused["message"]


def test_need_follows_the_class_table() -> None:
    assert [disk.need_mib(cpus, "M6") for cpus in (1, 2, 8)] == [15 * GIB, 30 * GIB, 120 * GIB]


def test_a_start_whose_disk_does_not_fit_now_gets_no_grant_and_names_the_disk(scene: Moves) -> None:
    """The production case: the M6 has RAM but 8 GiB of disk; the hub grants nothing it would only refuse."""
    _, session = scene.task(state="working")
    scene.desk.offline(scene.room)
    scene.desk.online(scene.short, MINI_FULL)
    client = scene.fleet.client(scene.short)
    assert waits(client.post(PATH, json=sized(session, 1, 1)).json()) == ("waiting", "disk")
    assert ticket(scene, session) == [(None, "disk", 15 * GIB, False)]
    scene.desk.hub.clock.advance(4)
    assert waits(client.post(PATH, json=sized(session, 1, 1)).json()) == ("waiting", "disk")  # no grant-refuse round
    scene.desk.hub.clock.advance(4)
    scene.desk.online(scene.short, {**MINI_FULL, disk.ROOM: 20 * GIB})  # VMs ended: the disk came free
    assert client.post(PATH, json=sized(session, 1, 1)).json() == {"state": "grant"}
    assert ticket(scene, session) == [(UUID(scene.short.id), None, 15 * GIB, False)]


def test_the_ready_pool_disk_counts_as_room(scene: Moves) -> None:
    """The ready work VM pool entries hold no work: their disk is given back at the start, so it counts."""
    _, session = scene.task(state="working")
    scene.desk.offline(scene.room)
    scene.desk.online(scene.short, {**MINI_FULL, disk.RECLAIM: 25 * GIB})
    client = scene.fleet.client(scene.short)
    assert client.post(PATH, json=sized(session, 1, 2)).json() == {"state": "grant"}


def test_a_start_short_of_disk_moves_to_a_device_with_disk(scene: Moves) -> None:
    """Before: the caller came first in the order (its load the lowest), so no move was weighed and the start went
    round grant and refusal on it. Now a device whose disk does not fit is passed and the next one is a target."""
    _, session = scene.task(state="working")
    scene.desk.online(scene.short, MINI_FULL, load=(5, 10))
    scene.desk.online(scene.room, ROOMY, load=(55, 30))
    client = scene.fleet.client(scene.short)
    assert client.post(PATH, json=sized(session, 1, 1)).json() == {"state": "moving"}
    assert scene.mark(session).target == scene.room.id
    assert ticket(scene, session)[0][:2] == (None, "moving")


MARKS = 12
"""Open release marks booking the target of a move: each books the need stored at its request (`release_need_mib`,
`MARK_MIB`), together more than the target's free RAM (`ROOM`: 40,000 MiB)."""
MARK_MIB = 4096


def test_a_target_booked_by_many_moves_is_weighed_in_one_batch(scene: Moves, monkeypatch: pytest.MonkeyPatch) -> None:
    """#2651: the move weighed each target with `room.booked_mib`, which read the need of every task moving there on its
    own - one round of statements per booked move on the request path (ADR-1191). Now the targets are read together
    (`room.booked_many`): one batch, the needs of all `MARKS` moving tasks in it, and the answer of before - the target
    booked beyond its RAM takes no move, the start waits for the disk of its own device and the record of room
    elsewhere reads that target's bookings from the move."""
    booking = [scene.task(state="idle")[1] for _ in range(MARKS)]
    _, session = scene.task(state="working")
    scene.desk.execute(
        "UPDATE hub.session SET release_target = %s, release_requested_at = %s, release_closed_at = NULL,"
        " release_cut = false, release_need_mib = %s WHERE id = ANY(%s::uuid[])",
        scene.room.id,
        scene.now() - timedelta(hours=1),
        MARK_MIB,
        booking,
    )
    with scene.desk.hub.pool.connection() as connection:  # the scene books the target beyond its free RAM
        assert room.booked_many(connection, [scene.room.id], scene.now())[scene.room.id] >= MARKS * MARK_MIB
    scene.desk.online(scene.short, MINI_FULL, load=(5, 10))
    scene.desk.online(scene.room, ROOMY, load=(55, 30))
    batches: list[list[str]] = []
    needs: list[str] = []
    booked_many, need_mib = room.booked_many, room.need_mib

    def many(*args: Any, **options: Any) -> dict[str, int]:
        batches.append([str(device) for device in args[1]])
        return booked_many(*args, **options)

    def one(*args: Any, **options: Any) -> int:
        needs.append(str(args[1]))
        return need_mib(*args, **options)

    monkeypatch.setattr(room, "booked_many", many)
    monkeypatch.setattr(room, "need_mib", one)
    client = scene.fleet.client(scene.short)
    assert waits(client.post(PATH, json=sized(session, 1, 1)).json()) == ("waiting", "disk")
    assert scene.mark(session).requested_at is None
    assert batches == [[scene.room.id]]  # the move's one batch; the record reads it from there
    assert len(needs) <= 1, needs  # at most the plan's own need of the judged task, never one per booked move
    assert ticket(scene, session)[0][:2] == (None, "disk")


def test_a_target_without_disk_is_never_chosen(scene: Moves) -> None:
    """A target of a move must hold the disk now: a device with RAM but no disk is no target."""
    _, session = scene.task(state="working")
    scene.desk.online(scene.short, MINI_FULL, load=(55, 30))
    scene.desk.online(scene.room, MINI_FULL, load=(5, 10))
    client = scene.fleet.client(scene.short)
    assert waits(client.post(PATH, json=sized(session, 1, 1)).json()) == ("waiting", "disk")
    assert scene.mark(session).requested_at is None


def test_a_size_the_device_can_never_hold_moves_to_a_spare_device(scene: Moves) -> None:
    """8 cores (120 GiB) on a new mini of 60 GiB at most; an idle M5 Studio reports no disk figure: it may take it."""
    _, session = scene.task(state="working")
    scene.desk.online(scene.short, NEW_MINI, load=(5, 10))
    scene.desk.execute("UPDATE hub.device SET vm_class = 'M5' WHERE id = %s", scene.room.id)
    scene.desk.online(scene.room, ROOM, load=(55, 30))
    client = scene.fleet.client(scene.short)
    assert client.post(PATH, json=sized(session, 1, 8)).json() == {"state": "moving"}
    assert scene.mark(session).target == scene.room.id


def test_a_subagent_whose_device_can_never_hold_the_size_ends_at_once(scene: Moves) -> None:
    """A subagent's work VM starts on its session's device: when that device can never hold the disk, the start ends
    with a bounded, actionable answer, its ticket is closed and no poll waits for it, whatever other devices have."""
    task, session = scene.task(state="working")
    sub = child(scene, task, session)
    scene.desk.online(scene.short, NEW_MINI)
    scene.desk.online(scene.room, ROOMY)
    client = scene.fleet.client(scene.short)
    answer = client.post(PATH, json=sized(sub, 1, 8)).json()
    assert answer == {
        "state": "impossible",
        "reason": "disk",
        "need_mib": 120 * GIB,
        "max_mib": 60 * GIB,
        "message": "A VM of 8 cores needs 120 GiB of disk, which no device this session may use can ever hold;"
        " its device gives one VM at most 60 GiB. Ask for fewer cores.",
    }
    assert ticket(scene, sub) == [(None, "disk", 120 * GIB, True)]
    assert client.post(PATH, json=sized(sub, 1, 8)).json() == {"state": "closed"}
    assert scene.mark(session).requested_at is None  # never a move of the task for it


def test_a_subagent_that_fits_later_waits_with_the_disk_as_reason(scene: Moves) -> None:
    task, session = scene.task(state="working")
    sub = child(scene, task, session)
    scene.desk.online(scene.short, MINI_FULL)
    client = scene.fleet.client(scene.short)
    assert waits(client.post(PATH, json=sized(sub, 1, 1)).json()) == ("waiting", "disk")
    assert ticket(scene, sub) == [(None, "disk", 15 * GIB, False)]


def test_a_ci_check_its_controller_can_never_hold_ends_at_once(scene: Moves) -> None:
    task, session = scene.task(state="working")
    scene.desk.execute(
        "INSERT INTO hub.pr_link (wg_id,epoch,tag,task_id,session_id,created_at) VALUES (%s,1,'test',%s,%s,%s)",
        scene.desk.wg,
        task,
        session,
        scene.now(),
    )
    scene.desk.online(scene.room, NEW_MINI)
    controller = scene.fleet.client(scene.room)
    answer = controller.post(PATH, json=sized(session, 1, 8, kind="ci")).json()
    assert (answer["state"], answer["max_mib"]) == ("impossible", 60 * GIB)
    assert controller.post(PATH, json=sized(session, 2, 2, kind="ci")).json() == {"state": "grant"}


def test_a_main_session_no_device_can_ever_hold_ends_at_once(scene: Moves) -> None:
    _, session = scene.task(state="working")
    scene.desk.online(scene.short, NEW_MINI)
    scene.desk.online(scene.room, NEW_MINI)
    client = scene.fleet.client(scene.short)
    assert client.post(PATH, json=sized(session, 1, 8)).json()["state"] == "impossible"


def test_a_main_session_waits_while_another_device_could_hold_it_later(scene: Moves) -> None:
    """Never on its own device, but another candidate (offline now, or without room now) could hold it one day: the
    start waits with the reason `disk` and is judged again at its next poll."""
    _, session = scene.task(state="working")
    scene.desk.online(scene.short, NEW_MINI)
    scene.desk.online(scene.room, MINI_FULL)
    client = scene.fleet.client(scene.short)
    assert waits(client.post(PATH, json=sized(session, 1, 8)).json()) == ("waiting", "disk")
    assert ticket(scene, session) == [(None, "disk", 120 * GIB, False)]
    scene.desk.hub.clock.advance(4)
    scene.desk.offline(scene.room)
    assert waits(client.post(PATH, json=sized(session, 1, 8)).json()) == ("waiting", "disk")


def test_a_device_that_never_takes_part_in_moves_ends_a_start_it_can_never_hold(scene: Moves) -> None:
    """Without `capacity.move` on the caller no release of its session is ever asked: waiting would not help."""
    _, session = scene.task(state="working")
    scene.desk.execute(
        "UPDATE hub.device SET features = array_remove(features, 'capacity.move') WHERE id = %s", scene.short.id
    )
    scene.desk.online(scene.short, NEW_MINI)
    scene.desk.online(scene.room, ROOMY)
    client = scene.fleet.client(scene.short)
    assert client.post(PATH, json=sized(session, 1, 8)).json()["state"] == "impossible"


def test_a_session_in_its_cooldown_waits_instead_of_ending(scene: Moves) -> None:
    """A session moved a moment ago may move again after its cooldown: its start waits, it is not impossible."""
    task, session = scene.task(state="working")
    scene.desk.execute("UPDATE hub.task SET moved_at = %s WHERE id = %s", scene.now(), task)
    scene.desk.online(scene.short, NEW_MINI)
    client = scene.fleet.client(scene.short)
    assert waits(client.post(PATH, json=sized(session, 1, 8)).json()) == ("waiting", "disk")
    assert ticket(scene, session)[0][1] == "disk"


def test_a_start_too_large_for_the_device_never_holds_back_a_smaller_one(scene: Moves) -> None:
    """Head of line: an older due ticket whose disk does not fit does not take the device's turn from a younger one
    that fits; before, the younger one waited behind it on every poll."""
    big, small = (scene.task(state="working")[1] for _ in range(2))
    scene.desk.offline(scene.room)
    scene.desk.online(scene.short, {**MINI_FULL, disk.ROOM: 40 * GIB})
    client = scene.fleet.client(scene.short)
    assert waits(client.post(PATH, json=sized(big, 1, 8)).json()) == ("waiting", "disk")
    scene.desk.hub.clock.advance(3)  # the big ticket is due and has not polled since
    assert client.post(PATH, json=sized(small, 2, 2)).json() == {"state": "grant"}
    assert ticket(scene, big) == [(None, "disk", 120 * GIB, False)]


def test_a_disk_wait_never_takes_the_one_grant_of_the_device(scene: Moves) -> None:
    """While a start waits for the disk it holds no grant, so an unrelated start that fits takes the device at once."""
    first, second = (scene.task(state="working")[1] for _ in range(2))
    scene.desk.offline(scene.room)
    scene.desk.online(scene.short, {**MINI_FULL, disk.ROOM: 20 * GIB})
    client = scene.fleet.client(scene.short)
    assert waits(client.post(PATH, json=sized(first, 1, 2)).json()) == ("waiting", "disk")
    assert client.post(PATH, json=sized(second, 2, 1)).json() == {"state": "grant"}
    assert scene.desk.rows("SELECT count(*) FROM hub.work_start WHERE target IS NOT NULL") == [(1,)]


def test_the_reasons_turn_busy_and_refused(scene: Moves) -> None:
    first, second = (scene.task(state="working")[1] for _ in range(2))
    scene.desk.offline(scene.room)
    client = scene.fleet.client(scene.short)
    assert client.post(PATH, json=sized(first, 1, 2)).json() == {"state": "grant"}
    assert waits(client.post(PATH, json=sized(second, 2, 2)).json()) == ("waiting", "busy")
    assert ticket(scene, second)[0][1] == "busy"
    assert waits(client.post(PATH, json=sized(first, 1, 2, action="refuse")).json()) == ("waiting", "refused")
    assert ticket(scene, first)[0][1] == "refused"
    scene.desk.hub.clock.advance(3)  # both are due: the older one keeps the device's turn
    assert waits(client.post(PATH, json=sized(second, 2, 2)).json()) == ("waiting", "turn")
    assert ticket(scene, second)[0][1] == "turn"


DFX26001 = {**ROOM, disk.ROOM: 68 * GIB, disk.RECLAIM: 0, disk.MAX: 188 * GIB}
"""The M6 of the review of 3c13644: no quota, 188 GiB to promise less the pinned agent VM (60) and the ready agent
pool (60): 68 GiB, even without a work VM. A VM of 8 cores (120 GiB) fits its volume, never its room while both stay."""
BACKSTOP_S = int(starts.BACKSTOP.total_seconds())


def test_a_start_that_waits_for_disk_ends_at_the_backstop(scene: Moves) -> None:
    """dfx26001: the 8-core start is `LATER` there (it fits the volume), and no other device takes it: it waits with
    the reason `disk`, never takes a grant meanwhile, and ends after the backstop with an actionable answer."""
    _, session = scene.task(state="working")
    scene.desk.offline(scene.room)
    scene.desk.online(scene.short, DFX26001)
    client = scene.fleet.client(scene.short)
    for _ in range(3):
        assert waits(client.post(PATH, json=sized(session, 1, 8)).json()) == ("waiting", "disk")
        scene.desk.hub.clock.advance(4)
    scene.desk.hub.clock.advance(BACKSTOP_S)
    scene.desk.online(scene.short, DFX26001)
    answer = client.post(PATH, json=sized(session, 1, 8)).json()
    assert (answer["state"], answer["reason"], answer["need_mib"], answer["max_mib"]) == (
        "impossible",
        "wait",
        120 * GIB,
        188 * GIB,
    )
    assert answer["message"].startswith(f"A VM of 8 cores waited {BACKSTOP_S + 12} s for 120 GiB of disk")
    assert ticket(scene, session) == [(None, "disk", 120 * GIB, True)]
    assert client.post(PATH, json=sized(session, 1, 8)).json() == {"state": "closed"}
    assert scene.desk.rows("SELECT count(*) FROM hub.work_start WHERE target IS NOT NULL") == [(0,)]


@pytest.mark.parametrize(
    ("reason", "cpus", "charged", "fewer"),
    [
        (starts.DISK, 12, "16 GiB of disk", False),
        (starts.DISK, 1, "15 GiB of disk", False),
        (starts.MOVING, 12, "the move of its task", True),
        (starts.INELIGIBLE, 12, "a device that may take a placed test run", True),
        (starts.MOVING, 1, "the move of its task", False),
    ],
)
def test_a_refusal_names_the_disk_its_start_was_weighed_on(reason: str, cpus: int, charged: str, fewer: bool) -> None:
    """Production 2026-12-28: a test VM of 12 cores was refused after 317 s "for 180 GiB of disk" with the advice to ask
    for fewer cores, and 8 cores then "for 120 GiB". The judgement had weighed the 16 GiB a start is charged
    (`disk.judge_measured`), so fewer cores could not help."""
    need = disk.need_mib(cpus, "M6")
    answer = starts.waited(None, need, cpus, starts.BACKSTOP, reason, bound="the device of its session")
    assert answer["need_mib"] == need  # the size itself, unchanged
    assert f"waited {BACKSTOP_S} s for {charged}" in answer["message"]
    assert ("sk for fewer cores" in answer["message"]) is fewer
    assert answer["message"].endswith("nd work VMs you no longer need, or ask again later.")


def test_the_backstop_counts_from_when_the_wait_for_disk_began(scene: Moves) -> None:
    """Production 2026-12-28: a test VM ended 320 s after its request "for lack of disk", although it had waited for
    memory. A start that waited longer than the backstop behind another grant and then finds the disk short waits the
    whole backstop for the disk, and the message names that time. Red before: the first poll that found the disk short
    answered `impossible`."""
    first, second = (scene.task(state="working")[1] for _ in range(2))
    scene.desk.offline(scene.room)
    client = scene.fleet.client(scene.short)
    assert client.post(PATH, json=sized(first, 1, 2)).json() == {"state": "grant"}
    for _ in range(BACKSTOP_S // 20 + 1):
        scene.desk.online(scene.short, ROOM)
        assert client.post(PATH, json=sized(first, 1, 2)).json() == {"state": "grant"}
        assert waits(client.post(PATH, json=sized(second, 2, 2)).json()) == ("waiting", "busy")
        scene.desk.hub.clock.advance(20)

    def poll() -> dict[str, Any]:
        scene.desk.online(scene.short, MINI_FULL)
        answer: dict[str, Any] = client.post(PATH, json=sized(second, 2, 2)).json()
        return answer

    assert waits(poll()) == ("waiting", "disk")  # the last judgement, which waited for something else, was 20 s before
    scene.desk.hub.clock.advance(BACKSTOP_S - 1)
    assert waits(poll()) == ("waiting", "disk")
    scene.desk.hub.clock.advance(3)
    answer = poll()
    assert (answer["state"], answer["reason"]) == ("impossible", "wait")
    assert answer["message"].startswith(f"A VM of 2 cores waited {BACKSTOP_S + 2} s for 30 GiB of disk")


@pytest.mark.parametrize("gap", [BACKSTOP_S - 1, BACKSTOP_S, 10 * BACKSTOP_S])
def test_a_gap_between_two_judgements_is_no_wait_for_disk(scene: Moves, gap: int) -> None:
    """Review 2 of #3871: a start that waited for its turn and is judged again only after a gap (a hub or runner that
    was away) finds the disk short for the first time. It waits the whole backstop from that judgement, 299 s and not
    300, while judgements that name the disk one after another never move its beginning. Red before for a gap of the
    backstop or more: that first judgement answered `impossible`."""
    first, second = (scene.task(state="working")[1] for _ in range(2))
    scene.desk.offline(scene.room)
    client = scene.fleet.client(scene.short)
    assert client.post(PATH, json=sized(first, 1, 2)).json() == {"state": "grant"}
    assert waits(client.post(PATH, json=sized(second, 2, 2)).json()) == ("waiting", "busy")

    def poll(after: int) -> dict[str, Any]:
        scene.desk.hub.clock.advance(after)
        scene.desk.online(scene.short, MINI_FULL)
        answer: dict[str, Any] = client.post(PATH, json=sized(second, 2, 2)).json()
        return answer

    assert waits(poll(gap)) == ("waiting", "disk")
    assert waits(poll(BACKSTOP_S - 100)) == ("waiting", "disk")
    assert waits(poll(99)) == ("waiting", "disk")
    scene.desk.execute("UPDATE hub.work_start SET retry_at = %s WHERE session_id = %s", scene.now(), second)
    answer = poll(1)  # judged again one second later
    assert (answer["state"], answer["reason"]) == ("impossible", "wait")
    assert answer["message"].startswith(f"A VM of 2 cores waited {BACKSTOP_S} s for 30 GiB of disk")


def test_a_grant_lets_the_backstop_count_anew(scene: Moves) -> None:
    """A grant found the disk, so the wait before it is over: one the device refused for its disk waits anew."""
    _, session = scene.task(state="working")
    scene.desk.offline(scene.room)
    client = scene.fleet.client(scene.short)

    def poll(figures: dict[str, int], action: str = "poll") -> dict[str, Any]:
        scene.desk.online(scene.short, figures)
        answer: dict[str, Any] = client.post(PATH, json=sized(session, 1, 2, action=action)).json()
        return answer

    assert waits(poll(MINI_FULL)) == ("waiting", "disk")
    scene.desk.hub.clock.advance(BACKSTOP_S - 1)
    assert poll(ROOMY) == {"state": "grant"}
    scene.desk.hub.clock.advance(5)
    assert waits(poll(MINI_FULL, "refuse"))[0] == "waiting"
    scene.desk.hub.clock.advance(4)
    assert waits(poll(MINI_FULL)) == ("waiting", "disk")
    scene.desk.hub.clock.advance(BACKSTOP_S)
    assert poll(MINI_FULL)["state"] == "impossible"


def rollout(scene: Moves, *devices: Actor, closed: bool = True) -> None:
    """A release request closes the devices for new sessions, or opens them again (`agent_hub.release.rollout`)."""
    scene.desk.execute(
        "UPDATE hub.device SET placement_paused_at = %s, placement_paused_release = %s, placement_pause_reason = %s"
        " WHERE id = ANY(%s::uuid[])",
        *((scene.now(), "a" * 64, "Production release") if closed else (None, None, None)),
        [device.id for device in devices],
    )


def test_a_start_that_waits_during_a_rollout_is_not_ended_and_counts_from_its_end(scene: Moves) -> None:
    """PR 3021: during a rollout every test run that waited five minutes for the disk ended `workvm_unavailable`,
    although no device could take a session that would have made room. Red before: the poll past the backstop answered
    `impossible`."""
    _, session = scene.task(state="working")
    scene.desk.online(scene.short, DFX26001)
    rollout(scene, scene.short, scene.room)
    client = scene.fleet.client(scene.short)

    def poll() -> dict[str, Any]:
        scene.desk.online(scene.short, DFX26001)
        answer: dict[str, Any] = client.post(PATH, json=sized(session, 1, 8)).json()
        return answer

    for _ in range(3):
        answer = poll()
        assert (waits(answer), answer["rollout"]) == (("waiting", "disk"), True)
        scene.desk.hub.clock.advance(BACKSTOP_S + 1)
    scene.desk.offline(scene.room)
    rollout(scene, scene.short, scene.room, closed=False)
    scene.desk.hub.clock.advance(-2)  # just below the backstop since the last judgement of the rollout
    answer = poll()
    assert waits(answer) == ("waiting", "disk")
    assert "rollout" not in answer
    scene.desk.hub.clock.advance(4)
    answer = poll()
    assert (answer["state"], answer["reason"]) == ("impossible", "wait")


def test_a_pause_that_stays_never_keeps_a_start_waiting_for_ever(scene: Moves) -> None:
    """A rollout that ended early without opening the device, and the pause of a person, keep nothing waiting."""
    _, session = scene.task(state="working")
    scene.desk.offline(scene.room)
    scene.desk.online(scene.short, DFX26001)
    rollout(scene, scene.short)
    scene.desk.hub.clock.advance(int(starts.ROLLOUT_MAX.total_seconds()) + 1)
    scene.desk.online(scene.short, DFX26001)
    client = scene.fleet.client(scene.short)
    answer = client.post(PATH, json=sized(session, 1, 8)).json()
    assert waits(answer) == ("waiting", "disk")
    assert "rollout" not in answer
    scene.desk.hub.clock.advance(BACKSTOP_S)
    scene.desk.online(scene.short, DFX26001)
    assert client.post(PATH, json=sized(session, 1, 8)).json()["state"] == "impossible"


def test_a_release_answered_busy_is_not_asked_again_at_once_and_the_backstop_ends_the_wait(scene: Moves) -> None:
    """Production: the release to a Studio with room was answered `busy` again and again for ten minutes. After a
    `busy` the start asks no new release for `BUSY_HOLD`, waits with the reason `disk`, and the backstop ends it."""
    _, session = scene.task(state="working")
    scene.desk.online(scene.short, MINI_FULL, load=(5, 10))
    scene.desk.online(scene.room, ROOMY, load=(55, 30))
    client = scene.fleet.client(scene.short)
    assert client.post(PATH, json=sized(session, 1, 1)).json() == {"state": "moving"}
    requested = scene.mark(session).requested_at
    scene.answer(session, "busy")
    scene.desk.hub.clock.advance(4)
    assert waits(client.post(PATH, json=sized(session, 1, 1)).json()) == ("waiting", "disk")
    assert scene.mark(session).requested_at == requested  # no new release asked of the busy device
    assert ticket(scene, session)[0][:2] == (None, "disk")
    scene.desk.hub.clock.advance(BACKSTOP_S)
    scene.desk.online(scene.short, MINI_FULL, load=(5, 10))
    scene.desk.online(scene.room, ROOMY, load=(55, 30))
    answer = client.post(PATH, json=sized(session, 1, 1)).json()
    assert (answer["state"], answer["reason"]) == ("impossible", "wait")


def test_a_held_move_ends_at_the_backstop(scene: Moves) -> None:
    """While the task's release stays open (no answer of the device) the ticket answers `moving`, but not for ever."""
    _, session = scene.task(state="working")
    scene.desk.online(scene.short, MINI_FULL, load=(5, 10))
    scene.desk.online(scene.room, ROOMY, load=(55, 30))
    client = scene.fleet.client(scene.short)
    assert client.post(PATH, json=sized(session, 1, 1)).json() == {"state": "moving"}
    scene.desk.hub.clock.advance(4)
    assert client.post(PATH, json=sized(session, 1, 1)).json() == {"state": "moving"}
    scene.desk.hub.clock.advance(BACKSTOP_S)
    answer = client.post(PATH, json=sized(session, 1, 1)).json()
    assert (answer["state"], answer["reason"]) == ("impossible", "wait")
    assert "the move of its task" in answer["message"]
    assert ticket(scene, session)[0][1:] == ("moving", 1 * 15 * GIB, True)


def test_a_held_move_keeps_the_figures_of_the_judgement_that_asked_for_it(scene: Moves) -> None:
    """The polls of a held move judge nothing: the figures of the judgement that asked for the move stay with its reason
    and its time, at the next poll and at the backstop that ends the start."""
    _, session = scene.task(state="working")
    scene.desk.online(scene.short, MINI_FULL, load=(5, 10))
    scene.desk.online(scene.room, ROOMY, load=(55, 30))
    client = scene.fleet.client(scene.short)
    asked = format_time(scene.now())
    for wait, state in ((4, "moving"), (4, "moving"), (BACKSTOP_S, "moving"), (0, "impossible")):
        assert client.post(PATH, json=sized(session, 1, 1)).json()["state"] == state
        [(reason, kept)] = scene.desk.rows("SELECT reason, held FROM hub.work_start")
        assert (reason, kept["reason"], kept["at"]) == ("moving", "moving", asked)
        assert kept["disk"] == {"need_mib": 15 * GIB, "free_mib": 8 * GIB}
        scene.desk.hub.clock.advance(wait)


@pytest.mark.parametrize(("wait", "state"), [(4, "moving"), (BACKSTOP_S + 1, "impossible")])
def test_a_held_move_drops_the_figures_of_another_reason(scene: Moves, wait: int, state: str) -> None:
    """A start waits for the disk, then a release of its task is open: `moving` is no reason those figures belong to."""
    _, session = scene.task(state="working")
    scene.desk.offline(scene.room)
    scene.desk.online(scene.short, MINI_FULL)
    client = scene.fleet.client(scene.short)
    assert client.post(PATH, json=sized(session, 1, 1)).json()["state"] == "waiting"
    [(reason, kept)] = scene.desk.rows("SELECT reason, held FROM hub.work_start")
    assert (reason, kept["reason"]) == ("disk", "disk")
    scene.desk.execute(
        "UPDATE hub.session SET release_target = %s, release_requested_at = %s, release_closed_at = NULL,"
        " release_cut = false, release_need_mib = 4096 WHERE id = %s",
        scene.room.id,
        scene.now(),
        session,
    )
    scene.desk.hub.clock.advance(wait)
    assert client.post(PATH, json=sized(session, 1, 1)).json()["state"] == state
    assert scene.desk.rows("SELECT reason, held FROM hub.work_start") == [("moving", None)]


def test_a_move_during_a_rollout_is_not_ended_and_says_so(scene: Moves) -> None:
    """Every `moving` answer names the rollout like a wait: asked for, held by a poll and held under the lock."""
    _, session = scene.task(state="working")
    scene.desk.online(scene.short, MINI_FULL, load=(5, 10))
    scene.desk.online(scene.room, ROOMY, load=(55, 30))
    rollout(scene, scene.short)
    client = scene.fleet.client(scene.short)
    moving = {"state": "moving", "rollout": True}
    assert client.post(PATH, json=sized(session, 1, 1)).json() == moving
    for action in ("poll", "refuse"):
        scene.desk.hub.clock.advance(BACKSTOP_S + 1)
        assert client.post(PATH, json=sized(session, 1, 1, action=action)).json() == moving
    rollout(scene, scene.short, closed=False)
    scene.desk.hub.clock.advance(BACKSTOP_S - 1)
    assert client.post(PATH, json=sized(session, 1, 1)).json() == {"state": "moving"}
    scene.desk.hub.clock.advance(2)
    answer = client.post(PATH, json=sized(session, 1, 1)).json()
    assert (answer["state"], answer["reason"]) == ("impossible", "wait")


def test_a_subagent_on_a_mini_its_parent_fills_ends_at_the_backstop(scene: Moves) -> None:
    """A subagent's 4-core start (60 GiB) on a new mini (quota 100: 60 GiB at most per VM) while its parent's work VM
    holds 20 GiB: it fits the device one day, so it waits - bounded, never stuck."""
    task, session = scene.task(state="working")
    sub = child(scene, task, session)
    scene.desk.online(scene.short, {**NEW_MINI, disk.ROOM: 40 * GIB})
    client = scene.fleet.client(scene.short)
    assert waits(client.post(PATH, json=sized(sub, 1, 4)).json()) == ("waiting", "disk")
    scene.desk.hub.clock.advance(BACKSTOP_S)
    scene.desk.online(scene.short, {**NEW_MINI, disk.ROOM: 40 * GIB})
    answer = client.post(PATH, json=sized(sub, 1, 4)).json()
    assert (answer["state"], answer["reason"], answer["max_mib"]) == ("impossible", "wait", 60 * GIB)


def test_the_queue_of_a_device_with_room_keeps_the_runner_deadline(scene: Moves) -> None:
    """The backstop bounds waits for disk and moves only: a start behind another live grant waits as before."""
    first, second = (scene.task(state="working")[1] for _ in range(2))
    scene.desk.offline(scene.room)
    client = scene.fleet.client(scene.short)
    assert client.post(PATH, json=sized(first, 1, 2)).json() == {"state": "grant"}
    assert waits(client.post(PATH, json=sized(second, 2, 2)).json()) == ("waiting", "busy")
    for _ in range(BACKSTOP_S // 20 + 1):  # the grant's runner polls within its lease, the other one waits on
        scene.desk.hub.clock.advance(20)
        scene.desk.online(scene.short, ROOM)
        assert client.post(PATH, json=sized(first, 1, 2)).json() == {"state": "grant"}
        assert waits(client.post(PATH, json=sized(second, 2, 2)).json()) == ("waiting", "busy")
    assert ticket(scene, second)[0][1:] == ("busy", 30 * GIB, False)


M6_WITH_POOL = {**ROOM, disk.ROOM: 68 * GIB, disk.RECLAIM: 0, disk.POOL: 60 * GIB, disk.MAX: 188 * GIB}
"""The M6 of the owner's order as the runner reports it: 228 GiB less 40 reserve less the pinned agent VM (60) and
the ready agent pool VM (60) leaves 68 GiB; the pool VM's 60 GiB come back on the hub's order (no quota)."""
MINI_QUOTA = {**ROOM, disk.ROOM: 68 * GIB, disk.RECLAIM: 0, disk.POOL: 32 * GIB, disk.MAX: 100 * GIB}
"""The same device with a work VM quota of 100 GiB: the quota bounds what the pool adds (68 + 60 = 128, but at most
100) and the most one VM ever gets (100)."""


def test_a_120_gib_run_takes_the_disk_of_the_unused_agent_pool(scene: Moves) -> None:
    """The owner's case: 8 cores (120 GiB) on the M6 of 228 - 40 - 60 - 60. Room 68 alone does not fit, room and the
    ready agent pool VM's 60 do, and the other device has no disk for it: the reserve alone blocks the start, so the hub
    grants on the device with the order to give that disk back."""
    _, session = scene.task(state="working")
    scene.desk.online(scene.short, M6_WITH_POOL, load=(5, 10))
    scene.desk.online(scene.room, MINI_FULL, load=(5, 10))
    client = scene.fleet.client(scene.short)
    assert client.post(PATH, json=sized(session, 1, 8)).json() == {"state": "grant_yield"}
    assert ticket(scene, session) == [(UUID(scene.short.id), None, 120 * GIB, False)]
    assert scene.mark(session).requested_at is None
    # Review 1 of 9a22120: the renewal of the grant (the first answer lost, a long check) repeats the order
    scene.desk.hub.clock.advance(10)
    assert client.post(PATH, json=sized(session, 1, 8)).json() == {"state": "grant_yield"}
    assert scene.desk.rows("SELECT yield_pool FROM hub.work_start WHERE session_id=%s", session) == [(True,)]
    # a plain grant of the next ticket carries no order
    assert client.post(PATH, json=sized(session, 1, 8, action="close")).json() == {"state": "closed"}
    scene.desk.hub.clock.advance(4)
    scene.desk.online(scene.short, {**M6_WITH_POOL, disk.ROOM: 150 * GIB}, load=(5, 10))
    scene.desk.online(scene.room, MINI_FULL, load=(5, 10))
    assert client.post(PATH, json=sized(session, 2, 8)).json() == {"state": "grant"}
    assert client.post(PATH, json=sized(session, 2, 8)).json() == {"state": "grant"}


def test_headroom_elsewhere_comes_before_the_warm_reserve(scene: Moves) -> None:
    """With a device that has the disk free, the start goes there (the move of ADR-631); the pool stays."""
    _, session = scene.task(state="working")
    scene.desk.online(scene.short, M6_WITH_POOL, load=(5, 10))
    scene.desk.online(scene.room, ROOMY, load=(55, 30))
    client = scene.fleet.client(scene.short)
    assert client.post(PATH, json=sized(session, 1, 8)).json() == {"state": "moving"}
    assert scene.mark(session).target == scene.room.id


def test_a_subagent_takes_the_pool_disk_on_its_parents_device(scene: Moves) -> None:
    """Parent affinity: the subagent's work VM starts on its session's device, with the pool's disk."""
    task, session = scene.task(state="working")
    sub = child(scene, task, session)
    scene.desk.online(scene.short, M6_WITH_POOL)
    client = scene.fleet.client(scene.short)
    assert client.post(PATH, json=sized(sub, 1, 8)).json() == {"state": "grant_yield"}


def test_the_pool_alone_is_not_enough_while_work_vms_hold_the_rest(scene: Moves) -> None:
    """With the work VMs' 60 GiB as well only 8 GiB are left: 8 + 60 < 120, so no pool VM goes for nothing; the start
    waits for the disk (and ends at the backstop)."""
    _, session = scene.task(state="working")
    scene.desk.offline(scene.room)
    scene.desk.online(scene.short, {**M6_WITH_POOL, disk.ROOM: 8 * GIB})
    client = scene.fleet.client(scene.short)
    assert waits(client.post(PATH, json=sized(session, 1, 8)).json()) == ("waiting", "disk")
    assert ticket(scene, session)[0][1] == "disk"


def test_a_quota_of_100_never_holds_120_and_bounds_the_pool(scene: Moves) -> None:
    """Quota 100: a 120 GiB VM never fits (ends at once for a subagent); a 4-core VM (60 GiB) fits the room as it is,
    without the pool; once the quota is used up the pool's disk no longer helps (the runner reports what it adds
    within the quota, here nothing), so the start waits instead of evicting the pool."""
    task, session = scene.task(state="working")
    sub = child(scene, task, session)
    scene.desk.online(scene.short, MINI_QUOTA)
    client = scene.fleet.client(scene.short)
    answer = client.post(PATH, json=sized(sub, 1, 8)).json()
    assert (answer["state"], answer["reason"], answer["max_mib"]) == ("impossible", "disk", 100 * GIB)
    assert client.post(PATH, json=sized(sub, 2, 4)).json() == {"state": "grant"}
    assert client.post(PATH, json=sized(sub, 2, 4, action="close")).json() == {"state": "closed"}
    scene.desk.hub.clock.advance(4)
    scene.desk.online(scene.short, {**MINI_QUOTA, disk.ROOM: 40 * GIB, disk.POOL: 0})  # the parent holds 60 of it
    assert waits(client.post(PATH, json=sized(sub, 3, 4)).json()) == ("waiting", "disk")
    assert ticket(scene, sub)[-1][1] == "disk"


def test_an_unknown_ticket_refused_or_closed_is_closed_and_an_early_poll_waits(scene: Moves) -> None:
    """Review 2 of 99e1c6a: a `refuse` or `close` of a ticket the hub never saw answers `closed` and writes nothing; a
    poll before the ticket's retry time answers `waiting` without a judgement."""
    first, second = (scene.task(state="working")[1] for _ in range(2))
    scene.desk.offline(scene.room)
    client = scene.fleet.client(scene.short)
    assert client.post(PATH, json=sized(first, 7, 2, action="refuse")).json() == {"state": "closed"}
    assert ticket(scene, first) == []
    assert client.post(PATH, json=sized(first, 1, 2)).json() == {"state": "grant"}
    assert waits(client.post(PATH, json=sized(second, 2, 2)).json()) == ("waiting", "busy")
    assert ticket(scene, second)[0][1] == "busy"
    assert client.post(PATH, json=sized(first, 1, 2, action="close")).json() == {"state": "closed"}
    # its retry time lies 3 s ahead: the device's grant is free now, but the early poll is not judged
    assert client.post(PATH, json=sized(second, 2, 2)).json() == {"state": "waiting"}
    assert ticket(scene, second)[0][:2] == (None, "busy")


def test_a_target_that_cannot_take_a_move_is_passed_for_the_next(scene: Moves) -> None:
    """Review 2 of 99e1c6a: a target the scheduler ranks first but that never announced `capacity.move` has no place in
    the move's plan (`room.for_moves`): the search passes it and moves to the next target with the disk."""
    third = scene.device(ROOMY)
    _, session = scene.task(state="working", away=(third,))
    m6(scene, third)
    scene.desk.execute(
        "UPDATE hub.device SET features = array_remove(features, 'capacity.move') WHERE id = %s", third.id
    )
    scene.desk.online(scene.short, MINI_FULL, load=(60, 40))
    scene.desk.online(third, ROOMY, load=(1, 2))
    scene.desk.online(scene.room, ROOMY, load=(30, 20))
    client = scene.fleet.client(scene.short)
    assert client.post(PATH, json=sized(session, 1, 1)).json() == {"state": "moving"}
    assert scene.mark(session).target == scene.room.id


def test_targets_booked_full_are_weighed_up_to_the_bound(scene: Moves, monkeypatch: pytest.MonkeyPatch) -> None:
    """Review 2 of 99e1c6a: targets with room before their bookings but none after are weighed with their bookings at
    most `starts.WEIGHED` times; then the search ends and the start stays on its device, whose disk fits."""
    targets = [scene.device(ROOMY) for _ in range(starts.WEIGHED + 1)]
    _, session = scene.task(state="working", away=tuple(targets))
    m6(scene, *targets)
    scene.desk.online(scene.short, ROOMY, load=(90, 80))
    for device in targets:
        scene.desk.online(device, ROOMY, load=(1, 2))
    scene.desk.offline(scene.room)
    reads: list[list[str]] = []

    def full(_db: Any, device_ids: Any, _now: Any, **_kw: Any) -> dict[str, int]:
        reads.append([str(device) for device in device_ids])
        return dict.fromkeys(reads[-1], 10_000_000)  # every target is booked full

    monkeypatch.setattr(room, "booked_many", full)
    client = scene.fleet.client(scene.short)
    assert client.post(PATH, json=sized(session, 1, 1)).json() == {"state": "grant"}
    # the bookings of exactly the bound of targets, in one batch (ADR-1191: a fixed number of statements)
    assert [len(batch) for batch in reads] == [starts.WEIGHED]
    assert scene.mark(session).requested_at is None


RESERVE = diskroom.reserve_mib()
"""What stays free of a volume whose size is not reported (ADR-2928)."""
LEGACY_BASE = {
    **ROOM,
    disk.CONTAINER_FREE: RESERVE + 20 * GIB,
    disk.CONTAINER_GROWTH: 0,
    disk.RECLAIM: 0,
    disk.POOL: 0,
    disk.BASE: 50 * GIB,
    disk.MAX: 188 * GIB,
}
"""The release review of #1895: a work image whose clone base is 50 GiB - larger than the 15 GiB of one
core in the class table -, on a device with 20 GiB of measured container room: one start (`START_MIB`), not two."""


def _settled(scene: Moves, *sessions: str) -> None:
    """Each session named a session VM long before the measurement: nothing of theirs is reserved."""
    for session in sessions:
        vm = scene.desk.vm(scene.short, "running")
        scene.desk.execute("UPDATE hub.vm SET created_at = %s WHERE id = %s", scene.now() - timedelta(hours=1), vm)
        scene.desk.execute("UPDATE hub.session SET vm_id = %s WHERE id = %s", vm, session)


def _measured(scene: Moves, figures: dict[str, int]) -> None:
    """A heartbeat that measured `figures` now (`disk_measured_s`) and was received now."""
    now = scene.now()
    scene.desk.online(scene.short, {**figures, diskroom.MEASURED_AT: int(now.timestamp())})
    scene.desk.execute("UPDATE hub.device SET updated_at = %s WHERE id = %s", now, scene.short.id)


def _reserved(scene: Moves) -> diskroom.Reserved:
    with scene.desk.hub.pool.connection() as connection:
        return diskroom.reservations(connection, [str(scene.short.id)], scene.now())[str(scene.short.id)]


UNBASED = {key: value for key, value in LEGACY_BASE.items() if key != disk.BASE}
"""`LEGACY_BASE` without the clone base: a start of one core takes the 15 GiB of the class table."""
IMAGE_BUILD = (
    "INSERT INTO hub.vm_image_build (id, kind, source_commit, task_id, cpus, timeout_seconds, max_bytes, state,"
    " device_id, executor_id, placements, created_at, placed_at, ordinal, disk_mib, started_at)"
    " VALUES (%s, 'golden', %s, %s, 4, 3600, 17179869184, 'started', %s, %s, 1, %s, %s, 1, %s, %s)"
)
"""A build of a VM image started on a device with the disk its placement admitted there (ADR-2020 D-2020-8, ML-05,
`agent_hub.images.store.place_pass`)."""
HEARTBEAT = "UPDATE hub.device SET capacity = capacity || %s::jsonb, updated_at = %s WHERE id = %s"
"""A heartbeat with a changed capacity as the hub stores it (`agent_hub.stream.presence.heartbeat`)."""


def measured_free(scene: Moves, free_mib: int) -> None:
    """A heartbeat of the caller `short` that measured `free_mib` above the reserve in the container now."""
    _measured(scene, {**UNBASED, disk.CONTAINER_FREE: RESERVE + free_mib})


def image_race(scene: Moves, monkeypatch: pytest.MonkeyPatch, session: str) -> list[bool]:
    """The scene of a heartbeat between the reads of the caller's figures and of its reservations, with the switch
    `central_images` on (`occupancy.counting_images`): `session` named its session VM long ago, the caller `short`
    measured 20 GiB free above the reserve, and a build of a VM image started on it now holds 10 GiB of them in the
    hub's reservations, so a work VM of one core (15 GiB) fits by no figure. A minute and more later the device's next
    heartbeat - another connection, really committed - measures the build VM's disk: 10 GiB free, the build's promise
    held by the measurement. It commits right before the first read of the reservations that follows (`armed` is empty
    once it did), so the figures read before still name the 20 GiB from before the build VM took them, beside
    reservations without its promise: 20 GiB less nothing would fit.

    Before it is armed, the device's presence and load measurement are renewed at the advanced clock while its stored
    capacity - the old disk measurement and its time - and the time the hub received it stay as they were: the caller
    is otherwise eligible at the first poll (online, a fresh load, `scheduler.core.LOAD_FRESH_SECONDS`), so its wait
    there can only come from the same-figures guard (`Reserved.measured`)."""
    monkeypatch.setitem(occupancy._bound, "central_images", True)
    _settled(scene, session)
    measured_free(scene, 20 * GIB)
    now = scene.now()
    figures = {**UNBASED, disk.CONTAINER_FREE: RESERVE + 20 * GIB, diskroom.MEASURED_AT: int(now.timestamp())}
    scene.desk.execute(IMAGE_BUILD, new_id(), "a" * 40, new_id(), scene.short.id, new_id(), now, now, 10 * GIB, now)
    assert _reserved(scene).work_mib == 10 * GIB
    stored = "SELECT capacity, updated_at FROM hub.device WHERE id = %s"
    before = scene.desk.rows(stored, scene.short.id)
    scene.desk.hub.clock.advance(int(diskroom.SKEW.total_seconds()) + 2)
    scene.desk.online(scene.short, figures)  # presence and load at the new clock, the disk measurement unchanged
    assert scene.desk.rows(stored, scene.short.id) == before
    fresh = scene.desk.load(scene.short)
    assert fresh is not None
    assert fresh[1] == scene.now()
    seen = "SELECT last_heartbeat_at, disconnected_at FROM hub.device_presence WHERE device_id = %s"
    assert scene.desk.rows(seen, scene.short.id) == [(scene.now(), None)]
    assert _reserved(scene).image_mib == 10 * GIB  # without the race the promise still holds: 20 - 10 GiB < 15 GiB
    real, armed = diskroom.reservations, [True]

    def raced(connection: Any, devices: Any, now: Any, **values: Any) -> Any:
        if armed:  # the device's next heartbeat, measured after the build VM's start
            armed.clear()
            at = scene.now()
            moved = json.dumps({disk.CONTAINER_FREE: RESERVE + 10 * GIB, diskroom.MEASURED_AT: int(at.timestamp())})
            scene.desk.execute(HEARTBEAT, moved, at, scene.short.id)
        return real(connection, devices, now, **values)

    monkeypatch.setattr(diskroom, "reservations", raced)
    return armed


def test_a_heartbeat_between_the_reads_of_the_figures_and_of_the_reservations_grants_nothing(
    scene: Moves, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A work start judges its caller's figures (`starts.dispatch` read them) against the reservations it reads after
    them (`diskroom.Reads`), in the scene of `image_race`: the heartbeat between the two reads leaves the start
    without a grant in that call - the reservations were judged against other figures (`Reserved.measured` in
    `disk.judge`) - and it waits for the disk. The next poll judges the new measurement, 10 GiB free, and still waits;
    once 15 GiB are measured free it is granted."""
    _, session = scene.task(state="working")
    scene.desk.offline(scene.room)
    armed = image_race(scene, monkeypatch, session)
    client = scene.fleet.client(scene.short)
    assert waits(client.post(PATH, json=sized(session, 1, 1)).json()) == ("waiting", "disk")
    assert not armed
    assert ticket(scene, session) == [(None, "disk", 15 * GIB, False)]
    scene.desk.hub.clock.advance(4)
    assert waits(client.post(PATH, json=sized(session, 1, 1)).json()) == ("waiting", "disk")
    scene.desk.hub.clock.advance(4)
    measured_free(scene, 15 * GIB)
    assert client.post(PATH, json=sized(session, 1, 1)).json() == {"state": "grant"}
    assert ticket(scene, session) == [(UUID(scene.short.id), None, 15 * GIB, False)]


@pytest.mark.parametrize("promised", [True, False], ids=["image_promise", "no_promise"])
@pytest.mark.parametrize("legacy", [None, 150 * GIB], ids=["no_disk_figure", "legacy_room"])
def test_a_heartbeat_without_measured_figures_after_an_image_placement_grants_nothing(
    scene: Moves, monkeypatch: pytest.MonkeyPatch, legacy: int | None, *, promised: bool
) -> None:
    """With the switch `central_images` on, a build of a VM image placed on measured figures holds 10 GiB of the
    caller's disk; the device's next heartbeat carries no measured disk figure - none, or only the legacy room - and
    both reads see the same figures. The promise cannot be accounted for, so the work start gets no grant
    (`Reserved.measured` with `Reserved.image_mib`, `disk.judge`: `LATER`, the reason `disk`), where the legacy
    judgement would admit without the promise; a measured heartbeat admits it again, the promise subtracted. A device
    without an image promise and without measured figures is granted as before."""
    monkeypatch.setitem(occupancy._bound, "central_images", True)
    _, session = scene.task(state="working")
    scene.desk.offline(scene.room)
    _settled(scene, session)
    measured_free(scene, 40 * GIB)
    if promised:
        now = scene.now()
        build = (new_id(), "b" * 40, new_id(), scene.short.id, new_id(), now, now, 10 * GIB, now)
        scene.desk.execute(IMAGE_BUILD, *build)
    scene.desk.hub.clock.advance(5)
    scene.desk.online(scene.short, dict(ROOM) if legacy is None else {**ROOM, disk.ROOM: legacy})
    scene.desk.execute("UPDATE hub.device SET updated_at = %s WHERE id = %s", scene.now(), scene.short.id)
    assert _reserved(scene).image_mib == (10 * GIB if promised else 0)
    client = scene.fleet.client(scene.short)
    answer = client.post(PATH, json=sized(session, 1, 1)).json()
    if not promised:
        assert answer == {"state": "grant"}
        return  # as before: the legacy room, or the runner's own check, decides
    assert waits(answer) == ("waiting", "disk")
    assert ticket(scene, session) == [(None, "disk", 15 * GIB, False)]
    scene.desk.hub.clock.advance(4)
    measured_free(scene, 40 * GIB)  # 40 GiB less the promise of 10 GiB hold the 15 GiB of one core
    assert client.post(PATH, json=sized(session, 1, 1)).json() == {"state": "grant"}
    assert ticket(scene, session) == [(UUID(scene.short.id), None, 15 * GIB, False)]


@pytest.mark.parametrize(
    "figures",
    [
        dict(ROOM),
        {**ROOM, disk.ROOM: 150 * GIB},
        {**ROOM, disk.CONTAINER_GROWTH: 0},
        {**ROOM, disk.WORK_FREE: 40 * GIB, disk.WORK_GROWTH: 0},
    ],
    ids=["no_disk_figure", "legacy_room", "growth_alone", "work_volume_alone"],
)
def test_a_measurement_time_without_complete_figures_keeps_a_started_builds_promise(
    scene: Moves, monkeypatch: pytest.MonkeyPatch, figures: dict[str, int]
) -> None:
    """Review 2 of #2231 at 0c4c085: a started image build's promise was released by any capacity whose measurement
    time (`disk_measured_s`) lies after the start, also one without measured disk figures. A heartbeat measured beyond
    `SKEW` after the start that carries no measured figure (none, or only the legacy room) or none of the
    container's free space cannot hold the build VM's disk, so `IMAGE_RESERVED_SQL` keeps the promise whole
    (`Reserved.image_mib`) and the work start waits for the disk, where the legacy judgement would admit with the
    promise dropped. The next complete measurement after the start releases it, and the start is granted."""
    monkeypatch.setitem(occupancy._bound, "central_images", True)
    _, session = scene.task(state="working")
    scene.desk.offline(scene.room)
    _settled(scene, session)
    measured_free(scene, 40 * GIB)
    now = scene.now()
    scene.desk.execute(IMAGE_BUILD, new_id(), "c" * 40, new_id(), scene.short.id, new_id(), now, now, 10 * GIB, now)
    scene.desk.hub.clock.advance(int(diskroom.SKEW.total_seconds()) + 2)
    _measured(scene, figures)  # measured beyond `SKEW` after the start, received now
    assert _reserved(scene).image_mib == 10 * GIB
    client = scene.fleet.client(scene.short)
    assert waits(client.post(PATH, json=sized(session, 1, 1)).json()) == ("waiting", "disk")
    assert ticket(scene, session) == [(None, "disk", 15 * GIB, False)]
    scene.desk.hub.clock.advance(4)
    measured_free(scene, 40 * GIB)  # complete: it holds the build VM's disk
    assert _reserved(scene).image_mib == 0
    assert client.post(PATH, json=sized(session, 1, 1)).json() == {"state": "grant"}
    assert ticket(scene, session) == [(UUID(scene.short.id), None, 15 * GIB, False)]


def test_a_grant_reserves_the_clone_base_its_vm_really_takes(scene: Moves) -> None:
    """Release review of #1895: the grant of a 1-core start on a 50 GiB clone base stores the disk the clone has
    (`disk.clone_mib`), not the 15 GiB of its class row, and is charged with what such a VM takes at its start
    (`start_mib`), also after its ticket closed, until a measurement holds it."""
    first, second = (scene.task(state="working")[1] for _ in range(2))
    scene.desk.offline(scene.room)
    _settled(scene, first, second)
    _measured(scene, LEGACY_BASE)
    assert _reserved(scene) == diskroom.NONE
    client = scene.fleet.client(scene.short)
    assert client.post(PATH, json=sized(first, 1, 1)).json() == {"state": "grant"}
    assert ticket(scene, first) == [(UUID(scene.short.id), None, 50 * GIB, False)]
    memory = diskroom.footprint_mib(2048)
    assert _reserved(scene) == diskroom.Reserved(work_mib=diskroom.START_MIB, work_memory_mib=memory)
    # the renewal keeps the stored grant; the close keeps its grant time, so it still counts before a new measurement
    scene.desk.hub.clock.advance(5)
    assert client.post(PATH, json=sized(first, 1, 1)).json() == {"state": "grant"}
    assert client.post(PATH, json=sized(first, 1, 1, action="close")).json() == {"state": "closed"}
    assert ticket(scene, first) == [(None, None, 50 * GIB, True)]
    memory = diskroom.footprint_mib(2048)
    assert _reserved(scene) == diskroom.Reserved(work_mib=diskroom.START_MIB, work_memory_mib=memory)
    # an equivalent local start on the same figures: 20 - 16 = 4 GiB of room, it waits for the disk
    assert waits(client.post(PATH, json=sized(second, 2, 1)).json()) == ("waiting", "disk")
    assert ticket(scene, second) == [(None, "disk", 15 * GIB, False)]
    # a fresh measurement holds what the clone took: the grant is no longer reserved on top, so 16 GiB of room fit the
    # next clone - counted twice, nothing would be left - and what the clone could still grow to decides nothing
    scene.desk.hub.clock.advance(int(diskroom.SKEW.total_seconds()) + 5)
    _measured(scene, {**LEGACY_BASE, disk.CONTAINER_FREE: RESERVE + 16 * GIB, disk.CONTAINER_GROWTH: 50 * GIB})
    assert _reserved(scene) == diskroom.NONE
    assert client.post(PATH, json=sized(second, 2, 1)).json() == {"state": "grant"}
    assert ticket(scene, second) == [(UUID(scene.short.id), None, 50 * GIB, False)]


@pytest.mark.parametrize(("base", "stored"), [(None, 15), (10, 15), (15, 15), (20, 20)])
def test_a_grant_stores_the_class_disk_unless_the_base_is_larger(scene: Moves, base: int | None, stored: int) -> None:
    """Without a base, or with one no larger than the class row, the grant stores the class disk as before."""
    _, session = scene.task(state="working")
    scene.desk.offline(scene.room)
    _settled(scene, session)
    figures = {key: value for key, value in LEGACY_BASE.items() if key != disk.BASE}
    _measured(scene, figures if base is None else {**figures, disk.BASE: base * GIB})
    client = scene.fleet.client(scene.short)
    assert client.post(PATH, json=sized(session, 1, 1)).json() == {"state": "grant"}
    assert ticket(scene, session) == [(UUID(scene.short.id), None, stored * GIB, False)]
    charged = diskroom.start_mib(stored * GIB)
    assert _reserved(scene) == diskroom.Reserved(work_mib=charged, work_memory_mib=diskroom.footprint_mib(2048))


def test_a_legacy_work_volume_is_charged_the_clone_base_too(scene: Moves) -> None:
    """A work VM lands on the legacy work volume and in the container: both rooms lose the clone's start."""
    first, second = (scene.task(state="working")[1] for _ in range(2))
    scene.desk.offline(scene.room)
    _settled(scene, first, second)
    _measured(
        scene, {**LEGACY_BASE, disk.CONTAINER_FREE: 200 * GIB, disk.WORK_FREE: RESERVE + 20 * GIB, disk.WORK_GROWTH: 0}
    )
    client = scene.fleet.client(scene.short)
    assert client.post(PATH, json=sized(first, 1, 1)).json() == {"state": "grant"}
    assert client.post(PATH, json=sized(first, 1, 1, action="close")).json() == {"state": "closed"}
    # the container has room left, the work volume 4 GiB: the work volume binds
    assert waits(client.post(PATH, json=sized(second, 2, 1)).json()) == ("waiting", "disk")
    assert ticket(scene, second)[0][1] == "disk"


def test_monitoring_counts_each_live_wait_once(scene: Moves) -> None:
    """The device monitoring counts the tickets that wait now, per caller, with the oldest age and the reasons: no
    granted, closed or lapsed ticket, and no ticket of another device."""
    waiting_a, waiting_b, granted, closed, lapsed = (scene.task(state="working")[1] for _ in range(5))
    scene.desk.offline(scene.room)
    client = scene.fleet.client(scene.short)
    assert client.post(PATH, json=sized(lapsed, 9, 2)).json() == {"state": "grant"}
    assert waits(client.post(PATH, json=sized(lapsed, 9, 2, action="refuse")).json()) == ("waiting", "refused")
    scene.desk.hub.clock.advance(31)  # its runner stopped polling: the lease lapsed
    assert client.post(PATH, json=sized(granted, 1, 2)).json() == {"state": "grant"}
    assert waits(client.post(PATH, json=sized(waiting_a, 2, 2)).json()) == ("waiting", "busy")
    scene.desk.hub.clock.advance(10)
    assert waits(client.post(PATH, json=sized(closed, 3, 2)).json()) == ("waiting", "busy")
    assert client.post(PATH, json=sized(closed, 3, 2, action="close")).json() == {"state": "closed"}
    assert waits(client.post(PATH, json=sized(waiting_b, 4, 2)).json()) == ("waiting", "busy")
    now = scene.desk.hub.clock()
    with scene.desk.hub.pool.connection() as connection:
        found = starts.waiting(connection, [scene.short.id, scene.room.id], now)
        assert starts.waiting(connection, [], now) == {}
    assert list(found) == [scene.short.id]
    entry = found[scene.short.id]
    assert (entry["waiting"], entry["oldest_seconds"], entry["reasons"]) == (2, 10, {"busy": 2})
