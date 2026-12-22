"""The disk of a central work start (contracts/changes/WORK-DISK.md, `agent_hub.capacity.disk`, `starts`).

The scene of production on 2026-12-18: a Mac mini of the class sold (M6) whose VM volume of 228 GiB less the host
reserve of 40 GiB, the running agent VMs, the ready agent pool and the existing work VMs leaves 8 GiB to promise, so
not even a work VM of one core (15 GiB) fits, and a VM of 8 cores (120 GiB) is larger than the 100 GiB volume of a new
mini can ever give one VM; next to it devices with room (the operator's M5 Studios report no disk figures). Before the
change the hub granted such a start on its own device by the RAM alone, the runner refused it for the disk, and the
ticket went round grant and refusal until the runner's deadline - holding the device's one grant and its turn meanwhile.
"""

from __future__ import annotations

from datetime import timedelta
from typing import Any
from uuid import UUID

import pytest

from agent_hub.capacity import disk, room, starts
from agent_hub.scheduler import diskroom
from agent_hub.scheduler.core import Capacity
from tests.platform.hub.capacity.test_moves import ROOM, Moves
from tests.platform.hub.capacity.test_work_start import PATH, request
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
    session: str, ticket: int, cpus: int, *, action: str = "poll", kind: str = "work", purpose: str | None = None
) -> dict[str, Any]:
    named = {} if purpose is None else {"purpose": purpose}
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


def test_need_follows_the_class_table() -> None:
    assert [disk.need_mib(cpus, "M6") for cpus in (1, 2, 8)] == [15 * GIB, 30 * GIB, 120 * GIB]


def test_a_start_whose_disk_does_not_fit_now_gets_no_grant_and_names_the_disk(scene: Moves) -> None:
    """The production case: the M6 has RAM but 8 GiB of disk; the hub grants nothing it would only refuse."""
    _, session = scene.task(state="working")
    scene.desk.offline(scene.room)
    scene.desk.online(scene.short, MINI_FULL)
    client = scene.fleet.client(scene.short)
    assert client.post(PATH, json=sized(session, 1, 1)).json() == {"state": "waiting"}
    assert ticket(scene, session) == [(None, "disk", 15 * GIB, False)]
    scene.desk.hub.clock.advance(4)
    assert client.post(PATH, json=sized(session, 1, 1)).json() == {"state": "waiting"}  # no grant-refuse round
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


def test_a_target_without_disk_is_never_chosen(scene: Moves) -> None:
    """A target of a move must hold the disk now: a device with RAM but no disk is no target."""
    _, session = scene.task(state="working")
    scene.desk.online(scene.short, MINI_FULL, load=(55, 30))
    scene.desk.online(scene.room, MINI_FULL, load=(5, 10))
    client = scene.fleet.client(scene.short)
    assert client.post(PATH, json=sized(session, 1, 1)).json() == {"state": "waiting"}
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
        "message": "A work VM of 8 cores needs 120 GiB of disk, which no device this session may use can ever hold;"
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
    assert client.post(PATH, json=sized(sub, 1, 1)).json() == {"state": "waiting"}
    assert ticket(scene, sub) == [(None, "disk", 15 * GIB, False)]


def ci_session(scene: Moves) -> str:
    """A working main session whose task has a pull-request link of the workgroup: its CI checks may start."""
    task, session = scene.task(state="working")
    scene.desk.execute(
        "INSERT INTO hub.pr_link (wg_id,epoch,tag,task_id,session_id,created_at) VALUES (%s,1,'test',%s,%s,%s)",
        scene.desk.wg,
        task,
        session,
        scene.now(),
    )
    return session


def test_a_ci_check_its_controller_can_never_hold_ends_at_once(scene: Moves) -> None:
    session = ci_session(scene)
    # a device whose most for one VM is below the disk of a CI VM (the class's `run_disk_gib`, 15 GiB)
    scene.desk.online(scene.room, {**NEW_MINI, disk.ROOM: 10 * GIB, disk.MAX: 10 * GIB})
    controller = scene.fleet.client(scene.room)
    answer = controller.post(PATH, json=sized(session, 1, 8, kind="ci", purpose="ci")).json()
    assert (answer["state"], answer["need_mib"], answer["max_mib"]) == ("impossible", 15 * GIB, 10 * GIB)
    # ADR-1085 addendum of 2026-12-22: on the new mini (60 GiB at most) a CI check of 8 cores fits, since its disk is
    # the cap, not the 120 GiB of its cores
    scene.desk.online(scene.room, NEW_MINI)
    assert controller.post(PATH, json=sized(session, 2, 8, kind="ci", purpose="ci")).json() == {"state": "grant"}


def test_a_ci_check_of_an_older_runner_without_purpose_needs_the_disk_of_its_cores(scene: Moves) -> None:
    """An older runner names no `purpose` and still clones a CI VM at the disk of its cores (120 GiB for 8 cores);
    the hub is deployed first, so it must reserve that disk, never the capped `run_disk_gib` (15 GiB): on the new mini
    (60 GiB at most for one VM) such a check can never fit, where the same check of a current runner gets its grant."""
    session = ci_session(scene)
    scene.desk.online(scene.room, NEW_MINI)
    controller = scene.fleet.client(scene.room)
    answer = controller.post(PATH, json=sized(session, 1, 8, kind="ci")).json()
    assert (answer["state"], answer["need_mib"], answer["max_mib"]) == ("impossible", 120 * GIB, 60 * GIB)
    assert ticket(scene, session) == [(None, "disk", 120 * GIB, True)]


def test_a_test_run_needs_the_disk_of_its_cores_and_a_ci_check_of_the_same_cores_the_cap(scene: Moves) -> None:
    """The cap is the exception of the VM of a CI check only (ADR-1085 addendum of 2026-12-22): a test run's work start
    names `purpose` `test_run` and needs the 120 GiB of its 8 cores, which no new mini (60 GiB at most) can ever hold,
    while a CI check of the same 8 cores needs the class's `run_disk_gib` (15 GiB) and gets its grant there."""
    _, session = scene.task(state="working")
    scene.desk.online(scene.short, NEW_MINI)
    scene.desk.online(scene.room, NEW_MINI)
    answer = scene.fleet.client(scene.short).post(PATH, json=sized(session, 1, 8, purpose="test_run")).json()
    assert (answer["state"], answer["need_mib"], answer["max_mib"]) == ("impossible", 120 * GIB, 60 * GIB)
    check = ci_session(scene)
    assert scene.fleet.client(scene.room).post(PATH, json=sized(check, 1, 8, kind="ci", purpose="ci")).json() == {
        "state": "grant"
    }


def test_an_early_poll_and_the_held_backstop_of_a_ci_check_keep_its_capped_disk(scene: Moves) -> None:
    """Review 2 of b29b502: a poll before the retry time is answered without the placement lock (`_unjudged`); it
    writes the ticket's disk again and a held ticket's backstop names it, so both size a `ci` check of 8 cores by the
    class's `run_disk_gib` (15 GiB) as the judged path does, never by the 120 GiB of its cores."""
    session = ci_session(scene)
    scene.desk.online(scene.room, MINI_FULL)  # 8 GiB to promise: the 15 GiB of the check fit later
    controller = scene.fleet.client(scene.room)
    check = sized(session, 1, 8, kind="ci", purpose="ci")
    assert controller.post(PATH, json=check).json() == {"state": "waiting"}
    assert ticket(scene, session) == [(None, "disk", 15 * GIB, False)]
    scene.desk.hub.clock.advance(1)  # before its retry time: the unjudged path answers
    assert controller.post(PATH, json=check).json() == {"state": "waiting"}
    assert ticket(scene, session) == [(None, "disk", 15 * GIB, False)]
    # its task's release stays open: the ticket is held, and the backstop ends it on the unjudged path as well
    scene.desk.execute(  # the whole release mark, as `session_release_mark` (migration 0103_task_move_marks) asks
        "UPDATE hub.session SET release_requested_at = %s, release_target = %s, release_cut = false,"
        " release_need_mib = 4096 WHERE id = %s",
        scene.now(),
        scene.short.id,
        session,
    )
    scene.desk.hub.clock.advance(BACKSTOP_S)
    answer = controller.post(PATH, json=check).json()
    assert (answer["state"], answer["reason"], answer["need_mib"], answer["max_mib"]) == (
        "impossible",
        "wait",
        15 * GIB,
        188 * GIB,
    )
    assert "the move of its task" in answer["message"]
    assert ticket(scene, session) == [(None, "moving", 15 * GIB, True)]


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
    assert client.post(PATH, json=sized(session, 1, 8)).json() == {"state": "waiting"}
    assert ticket(scene, session) == [(None, "disk", 120 * GIB, False)]
    scene.desk.hub.clock.advance(4)
    scene.desk.offline(scene.room)
    assert client.post(PATH, json=sized(session, 1, 8)).json() == {"state": "waiting"}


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
    assert client.post(PATH, json=sized(session, 1, 8)).json() == {"state": "waiting"}
    assert ticket(scene, session)[0][1] == "disk"


def test_a_start_too_large_for_the_device_never_holds_back_a_smaller_one(scene: Moves) -> None:
    """Head of line: an older due ticket whose disk does not fit does not take the device's turn from a younger one
    that fits; before, the younger one waited behind it on every poll."""
    big, small = (scene.task(state="working")[1] for _ in range(2))
    scene.desk.offline(scene.room)
    scene.desk.online(scene.short, {**MINI_FULL, disk.ROOM: 40 * GIB})
    client = scene.fleet.client(scene.short)
    assert client.post(PATH, json=sized(big, 1, 8)).json() == {"state": "waiting"}
    scene.desk.hub.clock.advance(3)  # the big ticket is due and has not polled since
    assert client.post(PATH, json=sized(small, 2, 2)).json() == {"state": "grant"}
    assert ticket(scene, big) == [(None, "disk", 120 * GIB, False)]


def test_a_disk_wait_never_takes_the_one_grant_of_the_device(scene: Moves) -> None:
    """While a start waits for the disk it holds no grant, so an unrelated start that fits takes the device at once."""
    first, second = (scene.task(state="working")[1] for _ in range(2))
    scene.desk.offline(scene.room)
    scene.desk.online(scene.short, {**MINI_FULL, disk.ROOM: 20 * GIB})
    client = scene.fleet.client(scene.short)
    assert client.post(PATH, json=sized(first, 1, 2)).json() == {"state": "waiting"}
    assert client.post(PATH, json=sized(second, 2, 1)).json() == {"state": "grant"}
    assert scene.desk.rows("SELECT count(*) FROM hub.work_start WHERE target IS NOT NULL") == [(1,)]


def test_the_reasons_turn_busy_and_refused(scene: Moves) -> None:
    first, second = (scene.task(state="working")[1] for _ in range(2))
    scene.desk.offline(scene.room)
    client = scene.fleet.client(scene.short)
    assert client.post(PATH, json=sized(first, 1, 2)).json() == {"state": "grant"}
    assert client.post(PATH, json=sized(second, 2, 2)).json() == {"state": "waiting"}
    assert ticket(scene, second)[0][1] == "busy"
    assert client.post(PATH, json=sized(first, 1, 2, action="refuse")).json() == {"state": "waiting"}
    assert ticket(scene, first)[0][1] == "refused"
    scene.desk.hub.clock.advance(3)  # both are due: the older one keeps the device's turn
    assert client.post(PATH, json=sized(second, 2, 2)).json() == {"state": "waiting"}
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
        assert client.post(PATH, json=sized(session, 1, 8)).json() == {"state": "waiting"}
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
    assert answer["message"].startswith(f"A work VM of 8 cores waited {BACKSTOP_S + 12} s for 120 GiB of disk")
    assert ticket(scene, session) == [(None, "disk", 120 * GIB, True)]
    assert client.post(PATH, json=sized(session, 1, 8)).json() == {"state": "closed"}
    assert scene.desk.rows("SELECT count(*) FROM hub.work_start WHERE target IS NOT NULL") == [(0,)]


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
    assert client.post(PATH, json=sized(session, 1, 1)).json() == {"state": "waiting"}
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


def test_a_subagent_on_a_mini_its_parent_fills_ends_at_the_backstop(scene: Moves) -> None:
    """A subagent's 4-core start (60 GiB) on a new mini (quota 100: 60 GiB at most per VM) while its parent's work VM
    holds 20 GiB: it fits the device one day, so it waits - bounded, never stuck."""
    task, session = scene.task(state="working")
    sub = child(scene, task, session)
    scene.desk.online(scene.short, {**NEW_MINI, disk.ROOM: 40 * GIB})
    client = scene.fleet.client(scene.short)
    assert client.post(PATH, json=sized(sub, 1, 4)).json() == {"state": "waiting"}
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
    assert client.post(PATH, json=sized(second, 2, 2)).json() == {"state": "waiting"}
    for _ in range(BACKSTOP_S // 20 + 1):  # the grant's runner polls within its lease, the other one waits on
        scene.desk.hub.clock.advance(20)
        scene.desk.online(scene.short, ROOM)
        assert client.post(PATH, json=sized(first, 1, 2)).json() == {"state": "grant"}
        assert client.post(PATH, json=sized(second, 2, 2)).json() == {"state": "waiting"}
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
    assert client.post(PATH, json=sized(session, 1, 8)).json() == {"state": "waiting"}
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
    assert client.post(PATH, json=sized(sub, 3, 4)).json() == {"state": "waiting"}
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
    assert client.post(PATH, json=sized(second, 2, 2)).json() == {"state": "waiting"}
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
    reads: list[str] = []

    def full(_db: Any, device_id: str, _now: Any, **_kw: Any) -> int:
        reads.append(device_id)
        return 10_000_000  # every target is booked full

    monkeypatch.setattr(room, "booked_mib", full)
    client = scene.fleet.client(scene.short)
    assert client.post(PATH, json=sized(session, 1, 1)).json() == {"state": "grant"}
    assert len(reads) == starts.WEIGHED
    assert scene.mark(session).requested_at is None


LEGACY_BASE = {
    **ROOM,
    disk.CONTAINER_FREE: 70 * GIB,
    disk.CONTAINER_GROWTH: 0,
    disk.RECLAIM: 0,
    disk.POOL: 0,
    disk.BASE: 50 * GIB,
    disk.MAX: 188 * GIB,
}
"""The release review of #1895: 70 GiB of measured container room, nothing growing, reclaimed, pooled or reserved,
and a work image whose clone base is 50 GiB - larger than the 15 GiB of one core in the class table."""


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


def test_a_grant_reserves_the_clone_base_its_vm_really_takes(scene: Moves) -> None:
    """Release review of #1895: the hub admitted a 1-core start on the 50 GiB clone base but stored 15 GiB, so after
    the grant 55 GiB looked free and a second 50 GiB clone was granted on the same figures. The grant now stores the
    disk the clone takes (`disk.clone_mib`), also after its ticket closed, until a measurement holds it."""
    first, second = (scene.task(state="working")[1] for _ in range(2))
    scene.desk.offline(scene.room)
    _settled(scene, first, second)
    _measured(scene, LEGACY_BASE)
    assert _reserved(scene) == diskroom.NONE
    client = scene.fleet.client(scene.short)
    assert client.post(PATH, json=sized(first, 1, 1)).json() == {"state": "grant"}
    assert ticket(scene, first) == [(UUID(scene.short.id), None, 50 * GIB, False)]
    assert _reserved(scene) == diskroom.Reserved(work_mib=50 * GIB)
    # the renewal keeps the stored grant; the close keeps its grant time, so it still counts before a new measurement
    scene.desk.hub.clock.advance(5)
    assert client.post(PATH, json=sized(first, 1, 1)).json() == {"state": "grant"}
    assert client.post(PATH, json=sized(first, 1, 1, action="close")).json() == {"state": "closed"}
    assert ticket(scene, first) == [(None, None, 50 * GIB, True)]
    assert _reserved(scene) == diskroom.Reserved(work_mib=50 * GIB)
    # an equivalent local start on the same figures: 70 - 50 = 20 GiB < 50 GiB, it waits for the disk
    assert client.post(PATH, json=sized(second, 2, 1)).json() == {"state": "waiting"}
    assert ticket(scene, second) == [(None, "disk", 15 * GIB, False)]
    # a fresh measurement holds the clone's 50 GiB as growth (and more free space came meanwhile): the grant is no
    # longer reserved on top, so 120 - 50 = 70 GiB fit the next clone - counted twice, only 20 would be left
    scene.desk.hub.clock.advance(int(diskroom.SKEW.total_seconds()) + 5)
    _measured(scene, {**LEGACY_BASE, disk.CONTAINER_FREE: 120 * GIB, disk.CONTAINER_GROWTH: 50 * GIB})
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
    assert _reserved(scene) == diskroom.Reserved(work_mib=stored * GIB)


def test_a_legacy_work_volume_is_charged_the_clone_base_too(scene: Moves) -> None:
    """A work VM lands on the legacy work volume and in the container: both rooms lose the clone's 50 GiB."""
    first, second = (scene.task(state="working")[1] for _ in range(2))
    scene.desk.offline(scene.room)
    _settled(scene, first, second)
    _measured(scene, {**LEGACY_BASE, disk.CONTAINER_FREE: 200 * GIB, disk.WORK_FREE: 70 * GIB, disk.WORK_GROWTH: 0})
    client = scene.fleet.client(scene.short)
    assert client.post(PATH, json=sized(first, 1, 1)).json() == {"state": "grant"}
    assert client.post(PATH, json=sized(first, 1, 1, action="close")).json() == {"state": "closed"}
    # the container has 150 GiB left, the work volume 20: the work volume binds
    assert client.post(PATH, json=sized(second, 2, 1)).json() == {"state": "waiting"}
    assert ticket(scene, second)[0][1] == "disk"


def test_monitoring_counts_each_live_wait_once(scene: Moves) -> None:
    """The device monitoring counts the tickets that wait now, per caller, with the oldest age and the reasons: no
    granted, closed or lapsed ticket, and no ticket of another device."""
    waiting_a, waiting_b, granted, closed, lapsed = (scene.task(state="working")[1] for _ in range(5))
    scene.desk.offline(scene.room)
    client = scene.fleet.client(scene.short)
    assert client.post(PATH, json=sized(lapsed, 9, 2)).json() == {"state": "grant"}
    assert client.post(PATH, json=sized(lapsed, 9, 2, action="refuse")).json() == {"state": "waiting"}
    scene.desk.hub.clock.advance(31)  # its runner stopped polling: the lease lapsed
    assert client.post(PATH, json=sized(granted, 1, 2)).json() == {"state": "grant"}
    assert client.post(PATH, json=sized(waiting_a, 2, 2)).json() == {"state": "waiting"}
    scene.desk.hub.clock.advance(10)
    assert client.post(PATH, json=sized(closed, 3, 2)).json() == {"state": "waiting"}
    assert client.post(PATH, json=sized(closed, 3, 2, action="close")).json() == {"state": "closed"}
    assert client.post(PATH, json=sized(waiting_b, 4, 2)).json() == {"state": "waiting"}
    now = scene.desk.hub.clock()
    with scene.desk.hub.pool.connection() as connection:
        found = starts.waiting(connection, [scene.short.id, scene.room.id], now)
        assert starts.waiting(connection, [], now) == {}
    assert list(found) == [scene.short.id]
    entry = found[scene.short.id]
    assert (entry["waiting"], entry["oldest_seconds"], entry["reasons"]) == (2, 10, {"busy": 2})
