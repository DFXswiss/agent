"""A work VM starts on any eligible device with room (ML-18 of docs/platform/runner-host-inventory.md, second part;
`agent_hub.workplace.store`, `agent_hub.capacity.starts.dispatch`; ADR-1774 V1, V3 and V4, ADR-2020 D-2020-13/14).

The scene: the session's device `A` (the scene's `short`) and a second device `B` (`room`) of the workgroup, both
certified platform devices of the class sold that announced `work.placed`; the test hub runs with the switch
`work_vm_anywhere` on. A work start of kind `work` - a main session's or a subagent's - goes to the first
eligible device with room by the occupancy order, `A` one candidate among the others, by the same path; no session or
task moves for it. A caller without the feature, and every caller while the switch is off, keeps today's answers; the
switch gates only new placements, so the placements made while it was on are settled after it went off.

The owner's acceptance figure (`FIGURE_SQL` of `test_work_start_room_elsewhere.py`): after the release the tickets of
kind `work` that waited more than 60 s or got no grant while another device had room are zero.
"""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import replace
from types import SimpleNamespace
from typing import Any, cast
from uuid import UUID

import pytest

from agent_hub.capacity import disk, rebalance, starts
from agent_hub.features import WORK_VM_ANYWHERE, WORK_VM_ONE_CORE_ALL, Switches
from agent_hub.vm_size import memory_mib
from agent_hub.workplace import store as work
from tests.platform import feature_switches
from tests.platform.hub.capacity.test_moves import ROOM, Moves
from tests.platform.hub.capacity.test_work_start import PATH
from tests.platform.hub.capacity.test_work_start_disk import NEW_MINI, child, sized
from tests.platform.hub.capacity.test_work_start_disk import ROOMY as DISK_ROOMY
from tests.platform.hub.capacity.test_work_start_room_elsewhere import FIGURE_SQL
from tests.platform.hub.device.support import Fleet, org_device_scene
from tests.platform.hub.orgs.support import Actor, World
from tests.platform.hub.tasks.support import Desk

REPORT = "/v1/device/work-placements/report"
CANCEL = "/v1/device/work-placements/cancel"
STATE = "/v1/device/state"
GIB = 1024
FULL = {**ROOM, disk.ROOM: 0, disk.RECLAIM: 0, disk.MAX: 60 * GIB}
"""The session's device of #4234 (the scene of #1776): two work VMs of 50 GiB took its quota; no work VM fits now."""
ROOMY = {**ROOM, disk.ROOM: 150 * GIB, disk.RECLAIM: 0, disk.MAX: 188 * GIB}


@pytest.fixture
def switches(request: pytest.FixtureRequest) -> Switches | None:
    """Every feature on but the one-core rule of every work VM (the suite's conftest), `work_vm_anywhere` on; a test
    parametrized with `switches` True runs with it off."""
    off = getattr(request, "param", False)
    return feature_switches.without(WORK_VM_ONE_CORE_ALL, *([WORK_VM_ANYWHERE] if off else []))


@pytest.fixture
def scene(world: World, fleet: Fleet) -> Moves:
    desk = Desk(org_device_scene(world))
    desk.online(desk.scene.device, ROOMY)
    desk.online(desk.scene.other_device, ROOMY)
    moves = Moves(desk, fleet)
    announced(moves, moves.short, moves.room)
    return moves


def announced(scene: Moves, *devices: Actor, vm_class: str = "M6") -> None:
    """The devices are certified platform devices of `vm_class` that announced `work.placed`."""
    scene.desk.execute(
        "UPDATE hub.device SET kind = 'platform', owner_org = NULL, vm_class = %s,"
        " features = array_append(array_remove(features, 'work.placed'), 'work.placed') WHERE id = ANY(%s::uuid[])",
        vm_class,
        [device.id for device in devices],
    )


def busy(scene: Moves, device: Actor, count: int = 2) -> None:
    """`count` working sessions of other tasks on `device` (as #1776's scene): the other device of the scene is away
    while they start, so the scheduler places them there, then comes back with room."""
    away = [d for d in (scene.short, scene.room) if d.id != device.id]
    for other in away:
        scene.desk.offline(other)
    for _ in range(count):
        _task, session = scene.desk.started()
        scene.desk.walk(session, "vm_assigning", "prompt_delivering", "working", device=device)
    for other in away:
        scene.desk.online(other, ROOMY)


def placements(scene: Moves, session: str) -> list[tuple[Any, ...]]:
    return scene.desk.rows(
        "SELECT target::text, state, reason FROM hub.work_placement WHERE session_id = %s ORDER BY created_at, id",
        session,
    )


def poll(scene: Moves, session: str, ticket: int = 1, *, device: Actor | None = None, action: str = "poll") -> Any:
    return scene.fleet.client(device or scene.short).post(PATH, json=sized(session, ticket, 1, action=action)).json()


def report(scene: Moves, device: Actor, placement: str, event: str, reason: str | None = None) -> Any:
    body = {"placement_id": placement, "event": event, "reason": reason}
    return scene.fleet.client(device).post(REPORT, json=body)


def figure(scene: Moves, since: Any) -> int:
    return int(scene.desk.rows(FIGURE_SQL, since)[0][0])


def test_a_full_caller_gets_its_work_vm_on_the_device_with_room(scene: Moves) -> None:
    """The production case of ML-18: the session's device cannot hold the disk, `B` can: `placed` on `B` at once, the
    ticket's grant names `B`, one row of `hub.work_placement`, and the session stays where it is."""
    started = scene.now()
    _, session = scene.task(state="working")
    scene.desk.online(scene.short, FULL)
    answer = poll(scene, session)
    assert (answer["state"], answer["device_id"], answer["placement_state"]) == ("placed", scene.room.id, "placed")
    assert sorted(answer) == ["device_id", "placement_id", "placement_state", "reason", "state"]
    assert placements(scene, session) == [(scene.room.id, "placed", None)]
    assert scene.desk.rows("SELECT target::text FROM hub.work_start WHERE session_id = %s", session) == [
        (scene.room.id,)
    ]
    assert scene.mark(session).requested_at is None  # no release, no move of the task
    assert scene.desk.rows("SELECT device_id::text FROM hub.session WHERE id = %s", session) == [(scene.short.id,)]
    assert figure(scene, started) == 0


def test_a_caller_with_room_is_not_preferred_over_a_less_occupied_device(scene: Moves) -> None:
    """ADR-1452's order alone decides: `A` has room but carries more work, so `B` takes the work VM (no `stay()`)."""
    _, session = scene.task(state="working")
    busy(scene, scene.short)
    assert poll(scene, session)["device_id"] == scene.room.id


def test_reversed_the_caller_takes_its_own_work_vm_by_the_same_path(scene: Moves) -> None:
    """`B` carries the work: `A` takes the work VM - as a placement with its target, never as a local grant."""
    _, session = scene.task(state="working")
    busy(scene, scene.room, 3)
    answer = poll(scene, session)
    assert (answer["state"], answer["device_id"]) == ("placed", scene.short.id)
    assert placements(scene, session) == [(scene.short.id, "placed", None)]


def test_a_subagent_is_placed_like_any_other(scene: Moves) -> None:
    """`pinned` holds only the kind `ci` on this path: a subagent's work VM goes to the device with room."""
    started = scene.now()
    task, session = scene.task(state="working")
    sub = child(scene, task, session)
    scene.desk.online(scene.short, FULL)
    assert poll(scene, sub)["device_id"] == scene.room.id
    assert figure(scene, started) == 0


def test_a_ci_check_stays_on_its_controller(scene: Moves) -> None:
    """The kind `ci` is untouched until ML-20: no placement, today's answer on the controller."""
    task, session = scene.task(state="working")
    scene.desk.execute(
        "INSERT INTO hub.pr_link (wg_id,epoch,tag,task_id,session_id,created_at) VALUES (%s,1,'test',%s,%s,%s)",
        scene.desk.wg,
        task,
        session,
        scene.now(),
    )
    controller = scene.fleet.client(scene.room)
    assert controller.post(PATH, json=sized(session, 1, 1, kind="ci")).json()["state"] in ("grant", "waiting")
    assert placements(scene, session) == []


def test_a_caller_without_the_feature_keeps_todays_answers(scene: Moves) -> None:
    """A runner that did not announce `work.placed` gets the answers it knows; the hub places nothing for it."""
    _, session = scene.task(state="working")
    scene.desk.execute(
        "UPDATE hub.device SET features = array_remove(features, 'work.placed') WHERE id = %s", scene.short.id
    )
    assert poll(scene, session)["state"] in ("grant", "waiting", "moving")
    assert placements(scene, session) == []


@pytest.mark.parametrize("switches", [True], indirect=True)
def test_with_the_switch_off_nothing_is_placed(scene: Moves) -> None:
    """`work_vm_anywhere` off (staging and production): the same full caller with the feature waits as today, and the
    ticket records the room it cannot reach - the figure the switch makes fall."""
    started = scene.now()
    task, session = scene.task(state="working")
    sub = child(scene, task, session)
    scene.desk.online(scene.short, FULL)
    assert poll(scene, sub) == {"state": "waiting"}
    assert placements(scene, sub) == []
    assert figure(scene, started) == 1
    # nothing placed while off: the desired state of a device that announced `work.placed` lists none, and both routes
    # know no placement that was never made
    assert scene.fleet.client(scene.room).get(STATE).json()["work_placements"] == []
    absent = "0193002d-0000-7000-8000-0000000000d1"
    assert report(scene, scene.room, absent, "alive").status_code == 404
    cancelled = scene.fleet.client(scene.short).post(CANCEL, json={"placement_id": absent, "reason": "released"})
    assert cancelled.status_code == 404


def test_the_admission_costs_no_statement_while_the_switch_is_off() -> None:
    """Whether a work start is placed is read from the switch in memory and issues no statement while it is off
    (ADR-1191: the admission of every work start reads nothing more for an inert switch)."""

    class Refusing:
        def execute(self, *_args: Any, **_kwargs: Any) -> Any:
            raise AssertionError("a statement while the switch is off")

    assert not work.anywhere(cast(Any, Refusing()), feature_switches.without(WORK_VM_ANYWHERE), UUID(int=1))


@contextmanager
def switched_off(scene: Moves) -> Iterator[None]:
    """The hub of the scene with `work_vm_anywhere` switched off from here on (as an environment's file going off)."""
    state = scene.desk.hub.app.state
    original = state.hub
    off = feature_switches.without(WORK_VM_ONE_CORE_ALL, WORK_VM_ANYWHERE)
    state.hub = replace(original, config=replace(original.config, features=off))
    try:
        yield
    finally:
        state.hub = original


def test_switching_off_settles_the_live_placements(scene: Moves) -> None:
    """The switch goes off while two placements on `B` live: a running VM of the main session and an unstarted one of
    a subagent, whose ticket's grant still names `B` with `B`'s size. The switch gates only new placements:

    - the subagent's next poll is never answered as `A`'s own grant: its placement ends `cancelled` (`withdrawn`), the
      ticket is judged anew in `A`'s class (no target, `A`'s RAM) and waits as today, and `B`'s report of it answers
      `cancelled`;
    - the running VM is served on: `B` keeps it in `work_placements` and reports it alive, the source's poll of the
      closed ticket answers the placement, and the source's release cancels it;
    - nothing new is placed while it is off."""
    task, session = scene.task(state="working")
    sub = child(scene, task, session)
    scene.desk.online(scene.short, FULL)
    running = poll(scene, session)["placement_id"]
    assert report(scene, scene.room, running, "accepted").json() == {"state": "accepted"}
    assert report(scene, scene.room, running, "started").json() == {"state": "running"}
    unstarted = poll(scene, sub, 2)
    assert (unstarted["state"], unstarted["device_id"]) == ("placed", scene.room.id)
    ticket = "SELECT target::text, memory_mib FROM hub.work_start WHERE session_id = %s"
    assert scene.desk.rows(ticket, sub) == [(scene.room.id, memory_mib(1, "M6"))]
    with switched_off(scene):
        target = scene.fleet.client(scene.room)
        assert [item["placement_id"] for item in target.get(STATE).json()["work_placements"]] == [
            running,
            unstarted["placement_id"],
        ]
        assert poll(scene, sub, 2) == {"state": "waiting"}
        assert placements(scene, sub) == [(scene.room.id, "cancelled", work.WITHDRAWN)]
        assert scene.desk.rows(ticket, sub) == [(None, memory_mib(1, "M6"))]
        assert report(scene, scene.room, unstarted["placement_id"], "accepted").json() == {"state": "cancelled"}
        assert poll(scene, sub, 2) == {"state": "waiting"}  # judged anew, nothing placed while off
        assert placements(scene, sub) == [(scene.room.id, "cancelled", work.WITHDRAWN)]
        # the running VM: listed, reported, answered and released as while the switch was on
        assert [item["placement_id"] for item in target.get(STATE).json()["work_placements"]] == [running]
        assert report(scene, scene.room, running, "alive").json() == {"state": "running"}
        answer = poll(scene, session)
        assert (answer["state"], answer["placement_id"], answer["placement_state"]) == ("placed", running, "running")
        release = {"placement_id": running, "reason": "released"}
        assert scene.fleet.client(scene.short).post(CANCEL, json=release).json() == {"state": "cancelled"}
        assert target.get(STATE).json()["work_placements"] == []


def test_a_foreign_grant_is_never_the_callers_own() -> None:
    """`_foreign`: a grant on another device, a live placement or another class's size of a work ticket makes it judged
    anew; the caller's own grant of its own size does not, and a kind other than `work` is never placed."""
    device, other = UUID(int=1), UUID(int=2)

    def foreign(kind: str, target: UUID | None, memory: int, live_placement: bool = False) -> bool:
        req = cast(Any, SimpleNamespace(kind=kind))
        return starts._foreign(req, device, target=target, memory=memory, need=4096, live_placement=live_placement)

    assert not foreign("work", device, 4096)
    assert not foreign("work", None, 4096)
    assert foreign("work", other, 4096)
    assert foreign("work", None, 4096, live_placement=True)
    assert foreign("work", device, 8192)
    assert not foreign("ci", device, 8192)


def test_no_target_without_the_feature(scene: Moves) -> None:
    """`B` did not announce `work.placed`: it is no target, so the full caller's start waits with a reason."""
    _, session = scene.task(state="working")
    scene.desk.execute(
        "UPDATE hub.device SET features = array_remove(features, 'work.placed') WHERE id = %s", scene.room.id
    )
    scene.desk.online(scene.short, FULL)
    assert poll(scene, session) == {"state": "waiting"}
    assert scene.desk.rows("SELECT reason, room_elsewhere FROM hub.work_start WHERE session_id = %s", session) == [
        ("disk", False)
    ]


def test_impossible_only_when_no_device_can_ever_hold_the_disk(scene: Moves) -> None:
    """Eight cores on two new minis that can never hold them: the start ends at once; with `B` roomy it is placed."""
    _, session = scene.task(state="working")
    scene.desk.online(scene.short, NEW_MINI)
    scene.desk.online(scene.room, NEW_MINI)
    client = scene.fleet.client(scene.short)
    assert client.post(PATH, json=sized(session, 1, 8)).json()["state"] == starts.IMPOSSIBLE
    scene.desk.online(scene.room, DISK_ROOMY)
    assert client.post(PATH, json=sized(session, 2, 8)).json()["state"] == "placed"


def test_no_work_start_asks_a_move(scene: Moves, monkeypatch: pytest.MonkeyPatch) -> None:
    """The scene in which today's hub asks the task's release (`test_a_move_records_true`): the work VM is placed
    instead, and `rebalance.consider` is never called."""

    def refused(*_args: Any, **_kwargs: Any) -> bool:
        raise AssertionError("a work start asked a move")

    monkeypatch.setattr(rebalance, "consider", refused)
    _, session = scene.task(state="working")
    scene.desk.online(scene.short, FULL, load=(5, 10))
    scene.desk.online(scene.room, ROOMY, load=(55, 30))
    assert poll(scene, session)["state"] == "placed"


def test_the_life_of_a_placement(scene: Moves) -> None:
    """`B` lists the placement in `work_placements`, accepts it (the ticket's grant goes back), reports the VM booted
    (the ticket closes, the source's poll answers `running`), keeps its lease, and the source's release cancels it:
    `B`'s next report answers `cancelled` and its desired state no longer lists it."""
    _, session = scene.task(state="working")
    scene.desk.online(scene.short, FULL)
    placement = poll(scene, session)["placement_id"]
    target = scene.fleet.client(scene.room)
    orders = target.get(STATE).json()["work_placements"]
    assert [(item["placement_id"], item["source"], item["state"]) for item in orders] == [
        (placement, scene.short.id, "placed")
    ]
    assert scene.fleet.client(scene.short).get(STATE).json()["work_placements"] == []  # the source holds none
    assert report(scene, scene.room, placement, "accepted").json() == {"state": "accepted"}
    assert scene.desk.rows("SELECT target FROM hub.work_start WHERE session_id = %s", session) == [(None,)]
    assert poll(scene, session)["placement_state"] == "accepted"
    assert report(scene, scene.room, placement, "started").json() == {"state": "running"}
    assert scene.desk.rows("SELECT closed_at IS NOT NULL FROM hub.work_start WHERE session_id = %s", session) == [
        (True,)
    ]
    answer = poll(scene, session)
    assert (answer["state"], answer["placement_id"], answer["placement_state"]) == ("placed", placement, "running")
    assert report(scene, scene.room, placement, "alive").json() == {"state": "running"}
    assert report(scene, scene.short, placement, "alive").status_code == 404  # only the target reports
    release = {"placement_id": placement, "reason": "released"}
    assert scene.fleet.client(scene.room).post(CANCEL, json=release).status_code == 404  # only the source cancels
    cancelled = scene.fleet.client(scene.short).post(CANCEL, json=release)
    assert cancelled.json() == {"state": "cancelled"}
    assert report(scene, scene.room, placement, "alive").json() == {"state": "cancelled"}
    assert target.get(STATE).json()["work_placements"] == []


def test_a_refusal_hands_the_start_to_the_next_device(scene: Moves) -> None:
    """`B` refuses (its physical check): the grant goes back, `B` is held back for the ticket, and the next poll places
    the start on `C`; `A`, full, never gets it."""
    third = scene.device(ROOMY)
    task, session = scene.task(state="working", away=(third,))
    announced(scene, third)
    scene.desk.online(scene.short, FULL)
    scene.desk.online(third, ROOMY, load=(60, 60))
    first = poll(scene, session)
    assert first["device_id"] == scene.room.id
    assert report(scene, scene.room, first["placement_id"], "refused", "no_room").json() == {"state": "refused"}
    second = poll(scene, session)
    assert second["device_id"] == third.id
    assert [row[:2] for row in placements(scene, session)] == [(scene.room.id, "refused"), (third.id, "placed")]
    assert task


def test_a_silent_target_loses_its_placement_and_the_start_is_placed_again(scene: Moves) -> None:
    """`B` never reports: after its lease the placement ends `lost` and the source's next poll places the start again
    (here on `B` once more, the only device with room after the hold)."""
    _, session = scene.task(state="working")
    scene.desk.online(scene.short, FULL)
    first = poll(scene, session)["placement_id"]
    scene.desk.hub.clock.advance(int(work.ATTEMPT_LEASE.total_seconds()) + 1)
    scene.desk.online(scene.short, FULL)
    scene.desk.online(scene.room, ROOMY)
    assert poll(scene, session) == {"state": "waiting"}  # `B` is held back for the ticket after its loss
    assert placements(scene, session)[0][1:3] == ("lost", work.REASON_LOST)
    scene.desk.hub.clock.advance(int(work.REFUSAL_HOLD.total_seconds()) + 1)
    scene.desk.online(scene.short, FULL)
    scene.desk.online(scene.room, ROOMY)
    again = poll(scene, session)
    assert again["state"] == "placed"
    assert again["placement_id"] != first


def test_a_close_before_the_start_ends_the_placement(scene: Moves) -> None:
    """The source gives the start up before the VM booted: its close ends the placement, and `B` deletes the VM."""
    _, session = scene.task(state="working")
    scene.desk.online(scene.short, FULL)
    placement = poll(scene, session)["placement_id"]
    assert poll(scene, session, action="close") == {"state": "closed"}
    assert placements(scene, session)[0][1:3] == ("cancelled", "released")
    assert report(scene, scene.room, placement, "accepted").json() == {"state": "cancelled"}


def test_the_figure_falls_to_zero_after_the_release(scene: Moves) -> None:
    """The acceptance figure of ML-18 over every scene that waited for the binding before: a main session and a subagent
    on a full device and a main session on a busy one, each with room on `B` - none waits, none counts."""
    started = scene.now()
    task, session = scene.task(state="working")
    sub = child(scene, task, session)
    scene.desk.online(scene.short, FULL)
    first = poll(scene, session)
    assert first["state"] == "placed"
    # `B` holds one open grant at a time: once it accepted the first VM its grant goes back for the next start
    assert report(scene, scene.room, first["placement_id"], "accepted").json() == {"state": "accepted"}
    assert poll(scene, sub, 2)["state"] == "placed"
    assert figure(scene, started) == 0
