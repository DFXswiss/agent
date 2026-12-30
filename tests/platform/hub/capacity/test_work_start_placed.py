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

import json
from collections.abc import Callable, Iterator
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from dataclasses import replace
from datetime import timedelta
from pathlib import Path
from types import SimpleNamespace
from typing import Any, cast
from uuid import UUID

import jsonschema
import psycopg
import pytest

from agent_hub.capacity import disk, held, rebalance, starts
from agent_hub.capacity import later as later_store
from agent_hub.crypto.encoding import format_time
from agent_hub.device.runner_version import KEPT_DISK_VERSION
from agent_hub.errors import HubError
from agent_hub.features import PLACED_TEST_RUNS, WORK_VM_ANYWHERE, WORK_VM_ONE_CORE_ALL, Switches
from agent_hub.http import timing
from agent_hub.runplace import store as runplace
from agent_hub.scheduler import diskroom, occupancy
from agent_hub.sessions import work_cap
from agent_hub.sessions.taskstate import TaskRow
from agent_hub.vm_size import memory_mib
from agent_hub.workplace import store as work
from tests.platform import feature_switches
from tests.platform.hub.capacity.test_moves import ROOM, Moves
from tests.platform.hub.capacity.test_run_placement import operation
from tests.platform.hub.capacity.test_work_start import PATH, waits
from tests.platform.hub.capacity.test_work_start_disk import (
    NEW_MINI,
    UNBASED,
    child,
    image_race,
    measured_free,
    rollout,
    sized,
)
from tests.platform.hub.capacity.test_work_start_disk import ROOMY as DISK_ROOMY
from tests.platform.hub.capacity.test_work_start_placed_timing import _first_rows, _probes, _waiting
from tests.platform.hub.capacity.test_work_start_room_elsewhere import FIGURE_SQL, started_run
from tests.platform.hub.device.support import Fleet, org_device_scene
from tests.platform.hub.orgs.support import Actor, World, new_id
from tests.platform.hub.sessions.test_routing_indexes import _nodes, _own_indexes, _reads
from tests.platform.hub.tasks.support import Desk

REPO_ROOT = Path(__file__).resolve().parents[4]
REPORT = "/v1/device/work-placements/report"
CANCEL = "/v1/device/work-placements/cancel"
STATE = "/v1/device/state"
ANSWERED_S = 20
"""Ends a test whose request waits for a lock the test holds: no bound of the request's time."""
GIB = 1024
FULL = {**ROOM, disk.ROOM: 0, disk.RECLAIM: 0, disk.MAX: 60 * GIB}
"""The session's device of #4234 (the scene of #1776): two work VMs of 50 GiB took its quota; no work VM fits now."""
ROOMY = {**ROOM, disk.ROOM: 150 * GIB, disk.RECLAIM: 0, disk.MAX: 188 * GIB}
CAPPED = "capped"
"""The parameter of `switches` for the state #4319 brings to `stg` and `prd`: `work_vm_anywhere` and both switches of
the one-core rule on."""
HELD_TESTS = "held_tests"
"""The parameter of `switches` for `work_vm_anywhere` on and `placed_test_runs` off (their environments:
`src/agent_hub/features.json`): the runners start their test VMs with the kind `work` and the scope `run`."""
BEFORE_REPAIR = KEPT_DISK_VERSION - 1
"""A runner of before #4329, whose target refused every placed VM above one core as a session's ordinary one: below
`KEPT_DISK_VERSION`, so the hub places nothing on it or for it."""


@pytest.fixture
def switches(request: pytest.FixtureRequest) -> Switches | None:
    """Every feature on but the one-core rule of every work VM (the suite's conftest), `work_vm_anywhere` on; a test
    parametrized with `switches` True runs with it off, one parametrized with `CAPPED` with every feature on, one with
    `HELD_TESTS` with every feature but `placed_test_runs`."""
    off = getattr(request, "param", False)
    if off == CAPPED:
        return feature_switches.without()
    if off == HELD_TESTS:
        return feature_switches.without(PLACED_TEST_RUNS)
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
    """The devices are certified platform devices of `vm_class` that announced `work.placed` and keep the disks of
    placed VMs."""
    scene.desk.execute(
        "UPDATE hub.device SET kind = 'platform', owner_org = NULL, vm_class = %s, runner_version = %s,"
        " features = array_append(array_remove(features, 'work.placed'), 'work.placed') WHERE id = ANY(%s::uuid[])",
        vm_class,
        KEPT_DISK_VERSION,
        [device.id for device in devices],
    )


def runs(scene: Moves, device: Actor, version: int | None) -> None:
    """The device's runner is of `version` from now on (None: it names none)."""
    scene.desk.execute("UPDATE hub.device SET runner_version = %s WHERE id = %s", version, device.id)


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


def poll(
    scene: Moves,
    session: str,
    ticket: int = 1,
    *,
    device: Actor | None = None,
    action: str = "poll",
    cpus: int = 1,
    scope: str | None = "task",
) -> Any:
    """One request of the session's work start; `scope` what the source names its VM for (None: none named)."""
    body = sized(session, ticket, cpus, action=action, scope=scope)
    return scene.fleet.client(device or scene.short).post(PATH, json=body).json()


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


def test_a_heartbeat_between_the_reads_of_the_figures_and_of_the_reservations_places_nothing(
    scene: Moves, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A placed work VM (`agent_hub.workplace.store.admit`) judges the candidates' figures, which `load.candidates`
    reads first, against the reservations it reads after them, in the scene of `image_race` on `A`: the heartbeat
    between the two reads places nothing in that call - no device holds the disk by figures of the same measurement
    (`Reserved.measured` in `disk.judge`) - and the ticket waits for the disk (`disk`: `A` is online with a fresh load,
    so no other check held it back, which would answer `busy`); once 15 GiB are measured free the work VM is placed on
    `A`. `B` measured 1 GiB free before it went offline: an offline device stays a candidate of the judgement (online
    false), and one whose disk fits makes the answer `busy` (`fits_somewhere` in `admit`), so `B`'s disk fits by no
    figure."""
    _, session = scene.task(state="working")
    small = {**UNBASED, disk.CONTAINER_FREE: GIB, diskroom.MEASURED_AT: int(scene.now().timestamp())}
    scene.desk.online(scene.room, small)
    scene.desk.offline(scene.room)
    armed = image_race(scene, monkeypatch, session)
    assert waits(poll(scene, session)) == ("waiting", starts.DISK)
    assert not armed
    assert placements(scene, session) == []
    assert ticket_of(scene, session)[3] == starts.DISK
    scene.desk.hub.clock.advance(4)
    measured_free(scene, 15 * GIB)
    answer = poll(scene, session)
    assert (answer["state"], answer["device_id"]) == ("placed", scene.short.id)
    assert placements(scene, session) == [(scene.short.id, "placed", None)]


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
    """`work_vm_anywhere` off: the same full caller with the feature waits as today, and the
    ticket records the room it cannot reach - the figure the switch makes fall."""
    started = scene.now()
    task, session = scene.task(state="working")
    sub = child(scene, task, session)
    scene.desk.online(scene.short, FULL)
    assert waits(poll(scene, sub)) == ("waiting", "disk")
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
      closed ticket answers the placement, and the source's release cancels it (the job that ends it otherwise:
      `test_work_start_placed_switched_off.py`);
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
    assert waits(poll(scene, session)) == ("waiting", starts.DISK)
    assert scene.desk.rows("SELECT reason, room_elsewhere FROM hub.work_start WHERE session_id = %s", session) == [
        ("disk", False)
    ]


@pytest.mark.parametrize("version", [KEPT_DISK_VERSION - 1, None])
def test_an_old_runner_gets_no_placed_work_vm(scene: Moves, version: int | None) -> None:
    """`B` runs a runner that may delete a kept disk, or one of an unknown version: with room it is no target, and the
    full caller's start waits with the reason of the devices that are left. From `KEPT_DISK_VERSION` on it is placed
    there."""
    _, session = scene.task(state="working")
    runs(scene, scene.room, version)
    scene.desk.online(scene.short, FULL)
    assert waits(poll(scene, session)) == ("waiting", starts.DISK)
    assert placements(scene, session) == []
    runs(scene, scene.room, KEPT_DISK_VERSION)
    scene.desk.hub.clock.advance(int(starts.RETRY.total_seconds()) + 1)
    scene.desk.online(scene.short, FULL)
    scene.desk.online(scene.room, ROOMY)
    answer = poll(scene, session)
    assert (answer["state"], answer["device_id"]) == ("placed", scene.room.id)


@pytest.mark.parametrize("version", [KEPT_DISK_VERSION - 1, None])
def test_a_session_on_an_old_runner_starts_its_work_vm_there(scene: Moves, version: int | None) -> None:
    """`A` runs the old runner and no other device is online: its start is granted on `A` as with the switch off, and
    nothing is placed (a runner that takes part gets `placed` on `A` instead)."""
    _, session = scene.task(state="working")
    runs(scene, scene.short, version)
    scene.desk.offline(scene.room)
    assert poll(scene, session) == {"state": "grant"}
    assert placements(scene, session) == []


def test_a_session_on_an_old_runner_moves_to_a_less_occupied_device(scene: Moves) -> None:
    """`A` runs the old runner and carries more work than `B`: the hub asks the session to move to `B`, as with the
    switch off, and places nothing."""
    _, session = scene.task(state="working")
    runs(scene, scene.short, KEPT_DISK_VERSION - 1)
    busy(scene, scene.short, 1)
    assert poll(scene, session) == {"state": "moving"}
    assert scene.mark(session).target == scene.room.id
    assert placements(scene, session) == []


def cores(scene: Moves, session: str) -> list[tuple[Any, ...]]:
    return scene.desk.rows(
        "SELECT target::text, cpus FROM hub.work_placement WHERE session_id = %s ORDER BY created_at, id", session
    )


@pytest.mark.parametrize("switches", [CAPPED], indirect=True)
def test_a_larger_test_vm_is_placed_and_an_ordinary_larger_work_vm_nowhere(scene: Moves) -> None:
    """The state of `stg` and `prd` with #4319 (13-work-vm.md sections 12.0b and 12.2d): an ordinary work start above
    one core is refused with the rule and placed nowhere; the test VM of a running `test.run` of the same size, named
    so by its source (`scope` `run`), is placed with its cores, which its target takes since #4329."""
    _, session = scene.task(state="working")
    scene.desk.online(scene.short, FULL)
    assert poll(scene, session, cpus=4) == work_cap.start_refused(4, 1)
    assert placements(scene, session) == []
    operation(scene, session)
    answer = poll(scene, session, 2, cpus=4, scope="run")
    assert (answer["state"], answer["device_id"]) == ("placed", scene.room.id)
    assert cores(scene, session) == [(scene.room.id, 4)]


@pytest.mark.parametrize("switches", [HELD_TESTS], indirect=True)
@pytest.mark.parametrize("cpus", [1, 4])
def test_a_test_vm_stays_on_its_own_device_while_placed_test_runs_are_off(scene: Moves, cpus: int) -> None:
    """The failures of 2026-12-30 (`work_vm_anywhere` on, `placed_test_runs` off): the VM of a subagent's `test.run` is
    granted on its session's device and never placed, although `B` is less occupied. The work VM of the same session is
    placed as before."""
    task, session = scene.task(state="working")
    sub = child(scene, task, session)
    operation(scene, sub)
    busy(scene, scene.short, 1)
    assert poll(scene, sub, cpus=cpus, scope="run") == {"state": "grant"}
    assert placements(scene, sub) == []
    answer = poll(scene, sub, 2)
    assert (answer["state"], answer["device_id"]) == ("placed", scene.room.id)


@pytest.mark.parametrize("switches", [HELD_TESTS], indirect=True)
def test_the_test_vm_of_a_main_session_is_never_placed_while_placed_test_runs_are_off(scene: Moves) -> None:
    """A main session's `test.run`, whose device is the more occupied one: its VM is judged for its own device, where
    the task may still move with its session as with the switch `work_vm_anywhere` off (`starts._move`)."""
    _, session = scene.task(state="working")
    operation(scene, session)
    busy(scene, scene.short, 1)
    assert poll(scene, session, scope="run")["state"] in ("grant", "moving")
    assert placements(scene, session) == []


@pytest.mark.parametrize("switches", [HELD_TESTS], indirect=True)
def test_a_test_vm_its_own_device_cannot_start_ends_with_the_devices_reason(scene: Moves) -> None:
    """Its own device names `unready` and no other device may take the test VM: the ticket ends as with the switch
    `work_vm_anywhere` off, so the runner names its own reason, and nothing is placed."""
    _, session = scene.task(state="working")
    operation(scene, session)
    body = {**sized(session, 1, 1, scope="run"), "unready": "image"}
    assert scene.fleet.client(scene.short).post(PATH, json=body).json() == {"state": "closed"}
    assert placements(scene, session) == []


def test_a_test_vm_placed_before_the_repair_comes_back_to_its_own_device(scene: Moves) -> None:
    """The hub placed the test VM on `B`, whose VM has not started yet, when the release with the repair comes: the
    next poll withdraws that placement and judges the start on its own device; no VM runs twice."""
    _, session = scene.task(state="working")
    operation(scene, session)
    scene.desk.online(scene.short, FULL)
    placed = poll(scene, session, scope="run")
    assert (placed["state"], placed["device_id"]) == ("placed", scene.room.id)
    state = scene.desk.hub.app.state
    original = state.hub
    features = feature_switches.without(WORK_VM_ONE_CORE_ALL, PLACED_TEST_RUNS)
    state.hub = replace(original, config=replace(original.config, features=features))
    try:
        assert poll(scene, session, scope="run")["state"] == "waiting"  # `A` holds no work VM now
        assert placements(scene, session) == [(scene.room.id, "cancelled", work.WITHDRAWN)]
        assert report(scene, scene.room, placed["placement_id"], "accepted").json() == {"state": "cancelled"}
    finally:
        state.hub = original


@pytest.mark.parametrize("switches", [CAPPED], indirect=True)
@pytest.mark.parametrize("scope", ["task", "session", "browser"])
def test_an_ordinary_larger_work_vm_stays_refused_while_a_test_run_runs(scene: Moves, scope: str) -> None:
    """The defect of #4329: a running `test.run` of the session lifted the rule for every start of the session, so an
    ordinary work VM above one core was placed. Its source names what the VM is for: only the test VM (`run`) is
    spared, an ordinary scope is refused with the rule and placed nowhere."""
    _, session = scene.task(state="working")
    scene.desk.online(scene.short, FULL)
    operation(scene, session)
    assert poll(scene, session, cpus=4, scope=scope) == work_cap.start_refused(4, 1)
    assert placements(scene, session) == []


@pytest.mark.parametrize("switches", [CAPPED], indirect=True)
def test_a_test_vm_without_a_scope_is_judged_as_before_and_never_placed(scene: Moves) -> None:
    """A runner of `KEPT_DISK_VERSION` that still holds the device state of an older hub names no scope (a rollback or
    a new upgrade of the hub). Its test VM above the cap is judged by the running `test.run` alone, as an older
    runner's, and granted on its own device - never placed, neither on `B` with room nor on `A` itself; without the
    `test.run` the same start is refused with the rule."""
    _, session = scene.task(state="working")
    assert poll(scene, session, cpus=4, scope=None) == work_cap.start_refused(4, 1)
    operation(scene, session)
    busy(scene, scene.short, 1)  # `B` is the less occupied device: a placement would go there
    assert poll(scene, session, 2, cpus=4, scope=None)["state"] in ("grant", "waiting", "moving")
    assert placements(scene, session) == []


def test_an_unscoped_poll_of_a_placed_ticket_withdraws_the_unstarted_placement(scene: Moves) -> None:
    """A start placed while its source named its scope and polled without it afterwards (its runner read the device
    state of another hub version meanwhile) is settled as the poll of a caller without `work.placed`: its unstarted
    placement ends `withdrawn`, the ticket is judged anew on the caller's own device, and nothing new is placed."""
    task, session = scene.task(state="working")
    sub = child(scene, task, session)
    scene.desk.online(scene.short, FULL)
    answer = poll(scene, sub)
    assert (answer["state"], answer["device_id"]) == ("placed", scene.room.id)
    assert poll(scene, sub, scope=None) == {"state": "waiting"}
    assert placements(scene, sub) == [(scene.room.id, "cancelled", work.WITHDRAWN)]
    assert report(scene, scene.room, answer["placement_id"], "accepted").json() == {"state": "cancelled"}
    assert poll(scene, sub, scope=None)["state"] == "waiting"  # judged anew on `A`, nothing placed
    assert placements(scene, sub) == [(scene.room.id, "cancelled", work.WITHDRAWN)]


@pytest.mark.parametrize("switches", [CAPPED], indirect=True)
def test_a_test_vm_without_its_test_run_is_refused(scene: Moves) -> None:
    """The word of the source alone lifts nothing: `run` without a running `test.run` of the session is refused."""
    _, session = scene.task(state="working")
    scene.desk.online(scene.short, FULL)
    assert poll(scene, session, cpus=2, scope="run") == work_cap.start_refused(2, 1)
    assert placements(scene, session) == []


@pytest.mark.parametrize("switches", [CAPPED], indirect=True)
@pytest.mark.parametrize("cpus", [2, 4])
def test_the_placement_keeps_the_scope_for_its_target(scene: Moves, cpus: int) -> None:
    """A placed test VM keeps the word of its source, and the target's order names it (`work_placements`, `scope`)."""
    _, session = scene.task(state="working")
    scene.desk.online(scene.short, FULL)
    operation(scene, session)
    answer = poll(scene, session, cpus=cpus, scope="run")
    assert (answer["state"], answer["device_id"]) == ("placed", scene.room.id)
    assert scene.desk.rows("SELECT scope, cpus FROM hub.work_placement WHERE session_id = %s", session) == [
        ("run", cpus)
    ]
    orders = scene.fleet.client(scene.room).get(STATE).json()["work_placements"]
    assert [(item["placement_id"], item["scope"]) for item in orders] == [(answer["placement_id"], "run")]


@pytest.mark.parametrize("scope", ["task", "session", "browser"])
def test_an_ordinary_placement_names_its_scope(scene: Moves, scope: str) -> None:
    """An ordinary placed VM keeps its scope too, and its target's order names it."""
    _, session = scene.task(state="working")
    scene.desk.online(scene.short, FULL)
    answer = poll(scene, session, scope=scope)
    assert (answer["state"], answer["device_id"]) == ("placed", scene.room.id)
    state = scene.fleet.client(scene.room).get(STATE).json()
    assert state["work_start_scope"] is True
    [order] = state["work_placements"]
    assert order["scope"] == scope


def test_a_scope_belongs_to_a_work_start_only(scene: Moves) -> None:
    """`scope` names what a work VM is for; on another kind it is no valid request."""
    _, session = scene.task(state="working")
    body = {**sized(session, 1, 1, kind="ci"), "scope": "run"}
    response = scene.fleet.client(scene.short).post(PATH, json=body, extensions={"contract": False})
    assert (response.status_code, response.json()["error"]) == (400, "request_invalid")


@pytest.mark.parametrize("switches", [CAPPED], indirect=True)
@pytest.mark.parametrize("version", [BEFORE_REPAIR, None])
def test_a_runner_before_the_repair_starts_its_larger_test_vm_on_its_own_device(
    scene: Moves, version: int | None
) -> None:
    """`A` runs a runner whose target refused a placed VM above one core: the test VM of its `test.run` keeps today's
    local path, granted on `A`, and nothing is placed - also not on `A` itself, which would refuse it."""
    _, session = scene.task(state="working")
    operation(scene, session)
    runs(scene, scene.short, version)
    scene.desk.offline(scene.room)
    assert poll(scene, session, cpus=4, scope=None) == {"state": "grant"}
    assert placements(scene, session) == []


@pytest.mark.parametrize("switches", [CAPPED], indirect=True)
def test_a_target_before_the_repair_gets_no_larger_test_vm(scene: Moves) -> None:
    """`B` runs a runner that would refuse the test VM: with room it is no target, and the full caller's start waits;
    once `B` runs `KEPT_DISK_VERSION` the test VM is placed there with its cores."""
    _, session = scene.task(state="working")
    operation(scene, session)
    runs(scene, scene.room, BEFORE_REPAIR)
    scene.desk.online(scene.short, FULL)
    assert waits(poll(scene, session, cpus=4, scope="run")) == ("waiting", starts.DISK)
    assert placements(scene, session) == []
    runs(scene, scene.room, KEPT_DISK_VERSION)
    scene.desk.hub.clock.advance(int(starts.RETRY.total_seconds()) + 1)
    scene.desk.online(scene.short, FULL)
    scene.desk.online(scene.room, ROOMY)
    answer = poll(scene, session, cpus=4, scope="run")
    assert (answer["state"], answer["device_id"]) == ("placed", scene.room.id)
    assert cores(scene, session) == [(scene.room.id, 4)]


def listed(scene: Moves, device: Actor) -> list[tuple[str, str]]:
    """The placements the device's desired state orders, each with its state."""
    orders = scene.fleet.client(device).get(STATE).json()["work_placements"]
    return [(item["placement_id"], item["state"]) for item in orders]


@pytest.mark.parametrize("version", [KEPT_DISK_VERSION - 1, None])
def test_a_device_whose_runner_is_rolled_back_keeps_the_running_vm_it_has(scene: Moves, version: int | None) -> None:
    """`B` falls below the version while it holds a running VM and a start not begun: the running one stays in its list,
    since a disk the list does not name is deleted, and its reports count; the other start and a new one go to it no
    more."""
    task, session = scene.task(state="working")
    sub, new = child(scene, task, session), child(scene, task, session)
    scene.desk.online(scene.short, FULL)
    running = poll(scene, session)["placement_id"]
    assert report(scene, scene.room, running, "accepted").json() == {"state": "accepted"}
    assert report(scene, scene.room, running, "started").json() == {"state": "running"}
    begun = poll(scene, sub, 2)["placement_id"]
    assert listed(scene, scene.room) == [(running, "running"), (begun, "placed")]
    runs(scene, scene.room, version)
    assert listed(scene, scene.room) == [(running, "running")]
    assert report(scene, scene.room, running, "alive").json() == {"state": "running"}
    assert poll(scene, session)["placement_state"] == "running"
    assert waits(poll(scene, new, 3)) == ("waiting", starts.DISK)
    assert placements(scene, new) == []
    assert report(scene, scene.room, begun, "accepted").json() == {"state": "cancelled"}


def begun_on_room(scene: Moves, state: str) -> tuple[str, str, Actor]:
    """A start of the full `A` in `state` (`placed`, `accepted`) on `B`, beside a more occupied `C` with room:
    `(session, placement, C)`."""
    third = scene.device(ROOMY)
    _task, session = scene.task(state="working", away=(third,))
    announced(scene, third)
    scene.desk.online(scene.short, FULL)
    scene.desk.online(third, ROOMY, load=(60, 60))
    first = poll(scene, session)
    assert first["device_id"] == scene.room.id
    if state == "accepted":
        assert report(scene, scene.room, first["placement_id"], "accepted").json() == {"state": "accepted"}
    return session, str(first["placement_id"]), third


@pytest.mark.parametrize("version", [KEPT_DISK_VERSION - 1, None])
@pytest.mark.parametrize("state", ["placed", "accepted"])
def test_a_start_not_begun_leaves_a_device_that_is_rolled_back(scene: Moves, state: str, version: int | None) -> None:
    """`B` falls below the version before it receives the start, or after it accepted it: its list names the start no
    more, the source's next poll places it on `C`, and whatever `B` still reports is answered `cancelled`."""
    session, placement, third = begun_on_room(scene, state)
    runs(scene, scene.room, version)
    assert listed(scene, scene.room) == []
    scene.desk.hub.clock.advance(int(starts.RETRY.total_seconds()) + 1)
    answer = poll(scene, session)
    assert (answer["state"], answer["device_id"]) == ("placed", third.id)
    withdrawn = (scene.room.id, "cancelled", work.WITHDRAWN)
    assert placements(scene, session) == [withdrawn, (third.id, "placed", None)]
    for event in ("accepted", "started", "ended"):
        assert report(scene, scene.room, placement, event).json() == {"state": "cancelled"}
    assert placements(scene, session) == [withdrawn, (third.id, "placed", None)]


@pytest.mark.parametrize("version", [KEPT_DISK_VERSION - 1, None])
@pytest.mark.parametrize("event", ["accepted", "alive", "started", "stopped", "ending"])
@pytest.mark.parametrize("state", ["placed", "accepted"])
def test_a_late_report_of_a_device_that_is_rolled_back_starts_nothing(
    scene: Moves, state: str, event: str, version: int | None
) -> None:
    """`B` received the start at `KEPT_DISK_VERSION` and falls below it before its report, also of a VM that booted: the
    answer is `cancelled`, so `B` deletes that VM, the ticket is open again with no target, and the start goes to `C`
    once."""
    session, placement, third = begun_on_room(scene, state)
    runs(scene, scene.room, version)
    assert report(scene, scene.room, placement, event).json() == {"state": "cancelled"}
    withdrawn = (scene.room.id, "cancelled", work.WITHDRAWN)
    assert placements(scene, session) == [withdrawn]
    assert ticket_of(scene, session) == (None, None, False, starts.REFUSED, scene.now())
    assert poll(scene, session)["device_id"] == third.id
    assert report(scene, scene.room, placement, event).json() == {"state": "cancelled"}
    assert placements(scene, session) == [withdrawn, (third.id, "placed", None)]


def test_a_held_ticket_never_answers_the_start_of_a_device_that_is_rolled_back(scene: Moves) -> None:
    """Another transaction holds the ticket's row, so this poll can withdraw nothing: it is told to wait instead of the
    placement on `B`, and the hub's worker places the start on `C`."""
    session, _placement, third = begun_on_room(scene, "placed")
    runs(scene, scene.room, KEPT_DISK_VERSION - 1)
    scene.desk.hub.clock.advance(int(starts.RETRY.total_seconds()) + 1)
    with scene.desk.hub.pool.connection() as writer, writer.transaction():
        writer.execute("SELECT 1 FROM hub.work_start WHERE session_id = %s FOR UPDATE", (session,))
        answer = poll(scene, session)
        assert (answer["state"], later_store.POLL_AFTER in answer) == ("waiting", True)
    later_store.wait()
    withdrawn = (scene.room.id, "cancelled", work.WITHDRAWN)
    assert placements(scene, session) == [withdrawn, (third.id, "placed", None)]


@pytest.mark.parametrize("event", ["refused", "ended"])
def test_the_end_a_rolled_back_device_reports_itself_counts(scene: Moves, event: str) -> None:
    """`B` gave the start up by itself: its own word is kept, not the withdrawal, and the start goes to `C`."""
    session, placement, third = begun_on_room(scene, "placed")
    runs(scene, scene.room, KEPT_DISK_VERSION - 1)
    assert report(scene, scene.room, placement, event, "no_room").json() == {"state": event}
    assert poll(scene, session)["device_id"] == third.id
    assert placements(scene, session)[0] == (scene.room.id, event, "no_room")


@pytest.mark.parametrize("state", ["placed", "accepted"])
def test_a_device_updated_again_before_anyone_asked_goes_on_with_the_start(scene: Moves, state: str) -> None:
    """Nothing but `B`'s list was read while it was below the version, and that read writes nothing."""
    session, placement, _third = begun_on_room(scene, state)
    runs(scene, scene.room, KEPT_DISK_VERSION - 1)
    assert listed(scene, scene.room) == []
    runs(scene, scene.room, KEPT_DISK_VERSION)
    assert listed(scene, scene.room) == [(placement, state)]
    assert poll(scene, session)["placement_id"] == placement
    assert report(scene, scene.room, placement, "accepted").json() == {"state": "accepted"}
    assert report(scene, scene.room, placement, "started").json() == {"state": "running"}
    assert placements(scene, session) == [(scene.room.id, "running", None)]


def test_a_device_updated_again_after_the_withdrawal_takes_the_start_at_once(scene: Moves) -> None:
    """The withdrawal is no refusal: `B`, of the version again, is not held back and gets a placement of its own, while
    the old one stays over."""
    session, placement, _third = begun_on_room(scene, "accepted")
    runs(scene, scene.room, KEPT_DISK_VERSION - 1)
    assert report(scene, scene.room, placement, "started").json() == {"state": "cancelled"}
    runs(scene, scene.room, KEPT_DISK_VERSION)
    again = poll(scene, session)
    assert (again["state"], again["device_id"]) == ("placed", scene.room.id)
    assert again["placement_id"] != placement
    assert report(scene, scene.room, placement, "started").json() == {"state": "cancelled"}
    assert listed(scene, scene.room) == [(again["placement_id"], "placed")]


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


def test_a_placement_and_its_refusal_clear_the_figures_of_the_wait_before(scene: Moves) -> None:
    """A start waited for the disk and was placed: the figures of the wait go with its reason; the refusal of the target
    is no judgement, so it leaves none beside its own reason either."""
    _, session = scene.task(state="working")
    for device in (scene.short, scene.room):
        scene.desk.online(device, FULL)
    row = "SELECT reason, held FROM hub.work_start"
    assert poll(scene, session)["state"] == "waiting"
    [(reason, kept)] = scene.desk.rows(row)
    assert (reason, kept["reason"]) == ("disk", "disk")
    scene.desk.hub.clock.advance(4)
    scene.desk.online(scene.room, ROOMY)
    answer = poll(scene, session)
    assert (answer["state"], answer["device_id"]) == ("placed", scene.room.id)
    assert scene.desk.rows(row) == [(None, None)]
    scene.desk.execute("UPDATE hub.work_start SET held = '{}'")
    assert report(scene, scene.room, answer["placement_id"], "refused", "no_room").json() == {"state": "refused"}
    assert scene.desk.rows(row) == [("refused", None)]


def test_a_silent_target_loses_its_placement_and_the_start_is_placed_again(scene: Moves) -> None:
    """`B` never reports: after its lease the placement ends `lost` and the source's next poll places the start again
    (here on `B` once more, the only device with room after the hold)."""
    _, session = scene.task(state="working")
    scene.desk.online(scene.short, FULL)
    first = poll(scene, session)["placement_id"]
    scene.desk.hub.clock.advance(int(work.ATTEMPT_LEASE.total_seconds()) + 1)
    scene.desk.online(scene.short, FULL)
    scene.desk.online(scene.room, ROOMY)
    # `B` is held back for the ticket after its loss, and `A` could hold the disk one day (`FULL`)
    assert waits(poll(scene, session)) == ("waiting", starts.DISK)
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


# -- Review 1 pass 3 and Review 2 pass 1 of #2142 ----------------------------------------------------------------------


def placed_on_room(scene: Moves, *, state: str = "working") -> tuple[str, str, str]:
    """A main session on the full `A` whose work VM is placed on `B`: `(task, session, placement)`. Both devices'
    capacities were received 30 s ago, so the placement is newer than their last measurement (`diskroom.RESERVED_SQL`,
    as `test_run_placement.py` sets it)."""
    task, session = scene.task(state=state)
    scene.desk.online(scene.short, FULL)
    scene.desk.execute(
        "UPDATE hub.device SET updated_at = %s WHERE id = ANY(%s::uuid[])",
        scene.now() - timedelta(seconds=30),
        [scene.short.id, scene.room.id],
    )
    answer = poll(scene, session)
    assert (answer["state"], answer["device_id"]) == ("placed", scene.room.id)
    return task, session, str(answer["placement_id"])


def store_report(scene: Moves, placement: str, event: str, reason: str | None = None) -> dict[str, Any]:
    """`store.report` of `B` in a transaction of its own, so a refusal (`HubError`) can be checked."""
    with scene.desk.hub.pool.connection() as connection, connection.transaction():
        return work.report(
            connection, UUID(scene.room.id), placement_id=UUID(placement), event=event, now=scene.now(), reason=reason
        )


def ticket_of(scene: Moves, session: str) -> tuple[Any, ...]:
    """`(target, granted_at, closed, reason, retry_at)` of the session's one ticket."""
    [row] = scene.desk.rows(
        "SELECT target::text, granted_at, closed_at IS NOT NULL, reason, retry_at FROM hub.work_start"
        " WHERE session_id = %s",
        session,
    )
    return tuple(row)


def test_no_path_of_a_placed_work_vm_that_judges_nothing_waits_for_a_lock(
    scene: Moves, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The reports of the target, the source's polls of its placed and its closed ticket (also while the session is
    suspended), its cancel and the close of a ticket that waits behind the placement, all while another transaction
    holds the global audit lock and the placement lock (`occupancy.lock`) from the first of them to the last. A call
    that waited for either would not answer (`ANSWERED_S`). The first `accepted`, `started`, `alive` and cancel of a
    window store the first row of the write log to wait for its place (`readwait.WORK_PLACEMENT_ROUTES`), a repeat
    stores none. The clock of the read log stands still, so a window ends only where the test ends it, however long a
    call takes."""
    hub = scene.desk.hub
    read_log = hub.app.state.hub.read_log
    stopped = read_log._monotonic()
    monkeypatch.setattr(read_log, "_monotonic", lambda: stopped)
    task, session, placement = placed_on_room(scene)
    waiting = child(scene, task, session)
    assert waits(poll(scene, waiting, 2)) == ("waiting", starts.BUSY)
    release = {"placement_id": placement, "reason": "released"}

    def told(event: str) -> Any:
        return report(scene, scene.room, placement, event).json()

    def cancelled() -> Any:
        return scene.fleet.client(scene.short).post(CANCEL, json=release).json()

    with ThreadPoolExecutor(max_workers=1) as asks, hub.pool.connection() as holder, holder.transaction():
        occupancy.lock(holder)
        stored = _waiting(hub)

        def answered(ask: Callable[..., Any], *args: Any, first: bool = False, **options: Any) -> Any:
            if first:
                _first_rows(read_log)
            return asks.submit(ask, *args, **options).result(timeout=ANSWERED_S)

        assert answered(told, "accepted", first=True) == {"state": "accepted"}
        assert answered(poll, scene, session)["placement_state"] == "accepted"
        assert answered(told, "started", first=True) == {"state": "running"}
        assert answered(told, "alive", first=True) == {"state": "running"}
        assert answered(told, "alive") == {"state": "running"}
        assert answered(poll, scene, session)["placement_state"] == "running"
        scene.desk.execute("UPDATE hub.session SET state = 'suspended' WHERE id = %s", session)
        assert answered(poll, scene, session)["placement_state"] == "running"
        assert answered(cancelled, first=True) == {"state": "cancelled"}
        assert answered(cancelled) == {"state": "cancelled"}
        assert answered(poll, scene, waiting, 2, action="close") == {"state": "closed"}
        assert _waiting(hub) - stored == 4
    assert placements(scene, session) == [(scene.room.id, "cancelled", "released")]


OTHERS_SQL = """
WITH ticket AS (
  INSERT INTO hub.work_start (session_id, caller, ticket, kind, cpus, memory_mib, disk_mib, created_at, expires_at,
    retry_at, target)
  SELECT %(session)s, %(other)s, lpad(to_hex(1000 + n), 16, '0'), 'work', 1, 4096, 61440, %(now)s, %(now)s, %(now)s,
    %(other)s
  FROM generate_series(1, %(count)s) n
  RETURNING seq
)
INSERT INTO hub.work_placement (id, work_start, session_id, task_id, source, target, cpus, memory_mib, disk_mib, state,
  created_at, expires_at, ended_at)
SELECT gen_random_uuid(), ticket.seq, %(session)s, %(task)s, %(other)s, kept.target, 1, 4096, 61440, kept.state,
  %(now)s, %(now)s, kept.ended_at
FROM ticket, (VALUES (%(other)s::uuid, 'placed', NULL::timestamptz), (%(target)s::uuid, 'ended', %(now)s::timestamptz))
  kept(target, state, ended_at)
WHERE kept.state = 'placed' OR ticket.seq %% 20 = 0
"""
"""`count` live placements on another device and a twentieth of that many ended ones on the target itself."""


def test_the_orders_of_a_target_read_only_its_own_live_placements(scene: Moves, owner: psycopg.Connection[Any]) -> None:
    """`store.ORDERS_SQL` looks its target up in `work_placement_target`: beside 2,000 live placements of another device
    and 100 ended ones of its own it examines its one live placement and no other row. The planner chooses by the
    tables' real statistics, no setting forces it; the owner of the tables seeds and analyzes them (the hub's writer
    may not), in a transaction that is rolled back."""
    task, session, placement = placed_on_room(scene)
    read = work.orders_read(UUID(scene.room.id))
    values = {
        "task": task,
        "session": session,
        "target": scene.room.id,
        "other": scene.short.id,
        "now": scene.now(),
        "count": 2000,
    }
    with owner.transaction(force_rollback=True):
        owner.execute(OTHERS_SQL, values)
        owner.execute("ANALYZE hub.work_placement, hub.task")
        row = owner.execute("EXPLAIN (ANALYZE, BUFFERS, FORMAT JSON) " + read.query, read.params).fetchone()
    assert row is not None
    plan = row[0][0]["Plan"]
    [scan] = [node for node in _nodes(plan) if node.get("Relation Name") == "work_placement"]
    assert _own_indexes(scan) == {"work_placement_target"}, plan
    [lookup] = [node for node in _nodes(plan) if node.get("Index Name") == "work_placement_target"]
    assert "target = " in lookup.get("Index Cond", ""), plan
    returned = int(scan["Actual Rows"]) * int(scan["Actual Loops"])
    assert returned + _reads(plan, "work_placement")[1] == 1, plan
    assert listed(scene, scene.room) == [(placement, "placed")]


def test_a_placement_reserves_its_disk_on_its_target_not_on_its_caller(scene: Moves) -> None:
    """Review 2, 2: the ticket of a placement names its target but has no `granted_at`, so its caller `A` reserves
    nothing for it; its target `B` reserves the placement's disk through the live placement (`diskroom.RESERVED_SQL`)
    until the placement ends."""
    _task, session, placement = placed_on_room(scene)
    target, granted_at, _closed, _reason, _retry = ticket_of(scene, session)
    assert (target, granted_at) == (scene.room.id, None)
    [(placed_disk,)] = scene.desk.rows("SELECT disk_mib FROM hub.work_placement WHERE id = %s", placement)
    with scene.desk.hub.pool.connection() as connection:
        found = diskroom.reservations(connection, [scene.short.id, scene.room.id], scene.now())
    assert found[scene.room.id].work_mib == placed_disk
    assert found[scene.short.id].work_mib == 0
    assert store_report(scene, placement, "refused", "no_room") == {"state": "refused"}
    with scene.desk.hub.pool.connection() as connection:
        found = diskroom.reservations(connection, [scene.room.id], scene.now())
    assert found[scene.room.id].work_mib == 0  # an ended placement frees its reservation


def test_an_accepted_or_running_placement_counts_on_its_target(scene: Moves) -> None:
    """Review 2, 3: `occupancy.COUNTS` counts the placement on `B` - by the ticket's grant while placed, by the
    placement itself once accepted (the grant went back) and while running. `COUNTS` compares the leases with the
    database's own time (`transaction_timestamp()`), not the test hub's clock: each lease is moved an hour past it
    first, so only the states decide."""

    def counted() -> dict[str, int]:
        scene.desk.execute(
            "UPDATE hub.work_start SET expires_at = now() + interval '1 hour' WHERE session_id = %s", session
        )
        scene.desk.execute(
            "UPDATE hub.work_placement SET expires_at = now() + interval '1 hour' WHERE session_id = %s", session
        )
        with scene.desk.hub.pool.connection() as connection, connection.transaction():
            return occupancy.counts(connection, [scene.room.id], locked=False)

    _task, session, placement = placed_on_room(scene)
    assert counted() == {scene.room.id: 1}  # the ticket's open grant
    assert store_report(scene, placement, "accepted") == {"state": "accepted"}
    assert counted() == {scene.room.id: 1}  # the accepted placement, its grant gone
    assert store_report(scene, placement, "started") == {"state": "running"}
    assert counted() == {scene.room.id: 1}  # the running placement, its ticket closed
    assert store_report(scene, placement, "ended") == {"state": "ended"}
    assert counted() == {scene.room.id: 0}  # `counts` names every device asked for, an idle one with 0


def test_a_running_vm_on_a_silent_target_ends_lost_at_the_poll_of_its_closed_ticket(scene: Moves) -> None:
    """Review 2, 4: the VM runs (its ticket closed) and `B` stops reporting: the source's next poll after the lease
    settles the placement first - it ends `lost` and the poll answers so -, instead of answering `running` for good."""
    _task, session, placement = placed_on_room(scene)
    assert report(scene, scene.room, placement, "accepted").json() == {"state": "accepted"}
    assert report(scene, scene.room, placement, "started").json() == {"state": "running"}
    assert poll(scene, session)["placement_state"] == "running"
    scene.desk.hub.clock.advance(int(work.ATTEMPT_LEASE.total_seconds()) + 1)
    answer = poll(scene, session)
    assert (answer["placement_id"], answer["placement_state"], answer["reason"]) == (
        placement,
        "lost",
        work.REASON_LOST,
    )
    assert placements(scene, session) == [(scene.room.id, "lost", work.REASON_LOST)]
    assert ticket_of(scene, session)[2] is True  # the ticket stays closed: a lost VM is lost


@pytest.mark.parametrize("state", ["suspended", "vm_assigning", "resuming"])
def test_the_closed_ticket_of_a_session_that_has_not_ended_answers_its_placement(scene: Moves, state: str) -> None:
    """The session that requested the VM is suspended while another one of the task uses it: its device still reads how
    the VM stands, the end of the placement as well, and a poll of another size is refused as before."""
    _task, session, placement = placed_on_room(scene)
    assert report(scene, scene.room, placement, "accepted").json() == {"state": "accepted"}
    assert report(scene, scene.room, placement, "started").json() == {"state": "running"}
    scene.desk.execute("UPDATE hub.session SET state = %s WHERE id = %s", state, session)
    answer = poll(scene, session)
    assert (answer["state"], answer["placement_id"], answer["placement_state"]) == ("placed", placement, "running")
    other_size = scene.fleet.client(scene.short).post(PATH, json=sized(session, 1, 2))
    assert (other_size.status_code, other_size.json()["error"]) == (400, "request_invalid")
    assert report(scene, scene.room, placement, "ended").json() == {"state": "ended"}
    answer = poll(scene, session)
    assert (answer["state"], answer["placement_id"], answer["placement_state"]) == ("placed", placement, "ended")


@pytest.mark.parametrize("over", ["stopping", "stopped", "failed", "task"])
def test_the_closed_ticket_of_a_session_that_is_over_answers_closed(scene: Moves, over: str) -> None:
    task, session, placement = placed_on_room(scene)
    assert report(scene, scene.room, placement, "accepted").json() == {"state": "accepted"}
    assert report(scene, scene.room, placement, "started").json() == {"state": "running"}
    if over == "task":
        scene.desk.execute("UPDATE hub.task SET state = 'closed', closed_at = %s WHERE id = %s", scene.now(), task)
    else:
        scene.desk.execute("UPDATE hub.session SET state = %s WHERE id = %s", over, session)
    assert poll(scene, session) == {"state": "closed"}


def test_only_the_sessions_own_device_reads_the_placement_of_its_closed_ticket(scene: Moves) -> None:
    """Neither the VM's target nor a session of another task with a ticket of the same name learns of the placement."""
    _task, session, placement = placed_on_room(scene)
    assert report(scene, scene.room, placement, "accepted").json() == {"state": "accepted"}
    assert report(scene, scene.room, placement, "started").json() == {"state": "running"}
    scene.desk.execute("UPDATE hub.session SET state = 'suspended' WHERE id = %s", session)
    foreign = scene.fleet.client(scene.room).post(PATH, json=sized(session, 1, 1))
    assert (foreign.status_code, foreign.json()["error"]) == (403, "forbidden")
    _other_task, other = scene.task(state="working")
    assert poll(scene, other).get("placement_id") != placement
    assert poll(scene, session)["placement_id"] == placement


def test_a_placed_ticket_neither_waits_nor_holds_a_turn(scene: Moves) -> None:
    """Review 2, 5: once `B` accepted the placement the ticket holds no grant, yet it waits for nothing and holds no
    turn of `A`: `starts.waiting` (the device monitoring) leaves it out, and `starts.AHEAD` - which the placed path
    (`store.dispatch`) reads as well - does not count it ahead of a newer ticket of `A`, also when its retry time is
    due. Nor does an accepted placed run of `A` (a run ticket without a grant and without a reason, `NOT_PLACED_RUN`)
    hold the turn of a newer work start."""
    task, session, placement = placed_on_room(scene)
    assert store_report(scene, placement, "accepted") == {"state": "accepted"}
    [(seq,)] = scene.desk.rows("SELECT seq FROM hub.work_start WHERE session_id = %s", session)
    now = scene.now()
    scene.desk.execute("UPDATE hub.work_start SET retry_at = %s WHERE seq = %s", now, seq)
    params = (seq + 1, scene.short.id, now, now - starts.RETRY, now, starts.DISK)
    with scene.desk.hub.pool.connection() as connection:
        assert starts.waiting(connection, [scene.short.id], now) == {}
        assert connection.execute(starts.AHEAD, params).fetchone() is None
        # the same ticket without its placement would wait and hold the turn: the clause is what leaves it out
        bare = starts.AHEAD.replace(f" AND {work.LIVE_WORK_PLACEMENT}", "")
        assert connection.execute(bare, params).fetchone() == (1,)
    # an accepted placed run of `A`: its ticket gave its grant back and has no reason, its retry time is due
    sub = child(scene, task, session)
    scene.desk.execute(
        "INSERT INTO hub.work_start (session_id, caller, ticket, kind, cpus, memory_mib, disk_mib, created_at,"
        " expires_at, retry_at, operation_id) VALUES (%s, %s, %s, 'run', 1, 2048, 15360, %s, %s, %s,"
        " gen_random_uuid())",
        sub,
        scene.short.id,
        f"{5:016x}",
        now,
        now + starts.LEASE,
        now,
    )
    [(run_seq,)] = scene.desk.rows("SELECT seq FROM hub.work_start WHERE session_id = %s AND kind = 'run'", sub)
    later = (run_seq + 1, scene.short.id, now, now - starts.RETRY, now, starts.DISK)
    with scene.desk.hub.pool.connection() as connection:
        assert connection.execute(starts.AHEAD, later).fetchone() is None
        without = starts.AHEAD.replace(f" AND {starts.NOT_PLACED_RUN}", "")
        assert connection.execute(without, later).fetchone() == (1,)


def placed_unoffered(scene: Moves) -> str:
    """A session of `A`, an `M6`, with ticket 7 of 16 cores, a size only another class offers, placed on `B` while the
    switch was on (its ticket and placement as `place` writes them for an `M5` target)."""
    _task, session = scene.task(state="working")
    now = scene.now()
    need = memory_mib(16, "M5")
    scene.desk.execute(
        "INSERT INTO hub.work_start (session_id, caller, ticket, kind, cpus, memory_mib, disk_mib, created_at,"
        " expires_at, retry_at, target) VALUES (%s, %s, %s, 'work', 16, %s, 61440, %s, %s, %s, %s)",
        session,
        scene.short.id,
        f"{7:016x}",
        need,
        now,
        now + work.ATTEMPT_LEASE,
        now + starts.RETRY,
        scene.room.id,
    )
    [(seq,)] = scene.desk.rows("SELECT seq FROM hub.work_start WHERE session_id = %s", session)
    [(task_id,)] = scene.desk.rows("SELECT task_id FROM hub.session WHERE id = %s", session)
    scene.desk.execute(
        "INSERT INTO hub.work_placement (id, work_start, session_id, task_id, source, target, cpus, memory_mib,"
        " disk_mib, state, created_at, expires_at) VALUES (gen_random_uuid(), %s, %s, %s, %s, %s, 16, %s, 61440,"
        " 'placed', %s, %s)",
        seq,
        session,
        task_id,
        scene.short.id,
        scene.room.id,
        need,
        now,
        now + work.ATTEMPT_LEASE,
    )
    return session


def test_switching_off_ends_a_placed_size_the_callers_class_does_not_offer(scene: Moves) -> None:
    """Review 2, 6: a placed work VM of 16 cores, which the caller's class does not offer (`placed_unoffered`). With the
    switch off its next poll is not refused: the placement is withdrawn, its grant goes back and the ticket ends
    `impossible` (reason `disk`)."""
    session = placed_unoffered(scene)
    with switched_off(scene):
        answer = scene.fleet.client(scene.short).post(PATH, json=sized(session, 7, 16)).json()
    assert (answer["state"], answer["reason"]) == (starts.IMPOSSIBLE, starts.DISK)
    assert placements(scene, session) == [(scene.room.id, "cancelled", work.WITHDRAWN)]
    target, _granted, closed, reason, _retry = ticket_of(scene, session)
    assert (target, closed, reason) == (None, True, starts.DISK)


@pytest.mark.parametrize("lock_held", [False, True])
@pytest.mark.usefixtures("work_start_tries")
def test_the_poll_of_an_unoffered_size_asks_once_whether_the_hub_placed_it(
    scene: Moves, monkeypatch: pytest.MonkeyPatch, lock_held: bool
) -> None:
    """The switch off and the placement of 16 cores ended: the poll sends `starts.PLACED_SQL` exactly once and ends the
    ticket `impossible` (reason `disk`), judged under the placement lock, or without it while another transaction holds
    it and the audit lock (`agent_hub.capacity.later`)."""
    session = placed_unoffered(scene)
    now = scene.now()
    scene.desk.execute(
        "UPDATE hub.work_placement SET state = 'cancelled', reason = 'switched_off', ended_at = %s"
        " WHERE session_id = %s",
        now,
        session,
    )
    scene.desk.execute("UPDATE hub.work_start SET target = NULL, retry_at = %s WHERE session_id = %s", now, session)
    probes = _probes(monkeypatch)
    client = scene.fleet.client(scene.short)
    with (
        switched_off(scene),
        ThreadPoolExecutor(max_workers=1) as asks,
        scene.desk.hub.pool.connection() as holder,
        holder.transaction(),
    ):
        if lock_held:
            occupancy.lock(holder)
        answer = asks.submit(client.post, PATH, json=sized(session, 7, 16)).result(timeout=ANSWERED_S).json()
        assert (answer["state"], answer["reason"]) == (starts.IMPOSSIBLE, starts.DISK)
        assert len(probes) == 1
    assert ticket_of(scene, session)[2] is True


@pytest.mark.parametrize("switches", [True], indirect=True)
def test_an_open_ticket_of_an_unoffered_size_that_was_never_placed_is_refused(scene: Moves) -> None:
    """The switch off: an open ticket of 16 cores of the `M6` caller without any placement gives no evidence that the
    hub placed it (`starts.PLACED_SQL`), so its poll stays `request_invalid` and the ticket is unchanged."""
    _task, session = scene.task(state="working")
    now = scene.now()
    scene.desk.execute(
        "INSERT INTO hub.work_start (session_id, caller, ticket, kind, cpus, memory_mib, disk_mib, created_at,"
        " expires_at, retry_at) VALUES (%s, %s, %s, 'work', 16, %s, 61440, %s, %s, %s)",
        session,
        scene.short.id,
        f"{7:016x}",
        memory_mib(16, "M5"),
        now,
        now + starts.LEASE,
        now,
    )
    ticket = "SELECT * FROM hub.work_start WHERE session_id = %s"
    before = scene.desk.rows(ticket, session)
    refused = scene.fleet.client(scene.short).post(PATH, json=sized(session, 7, 16))
    assert (refused.status_code, refused.json()["error"]) == (400, "request_invalid")
    assert placements(scene, session) == []
    assert scene.desk.rows(ticket, session) == before


def test_report_ended_before_the_start_gives_the_grant_back(scene: Moves) -> None:
    """`ended` of a placement that has not started: it ends, and its ticket's grant goes back at once so the next poll
    places the start again (`_give_back`)."""
    _task, session, placement = placed_on_room(scene)
    assert store_report(scene, placement, "ended") == {"state": "ended"}
    target, _granted, closed, reason, retry = ticket_of(scene, session)
    assert (target, closed, reason, retry) == (None, False, starts.REFUSED, scene.now())


def test_report_ended_while_running_keeps_the_ticket_closed(scene: Moves) -> None:
    """`ended` of a running placement: the target deleted the VM; the ticket stays closed and the source's poll
    answers the ended placement."""
    _task, session, placement = placed_on_room(scene)
    store_report(scene, placement, "accepted")
    store_report(scene, placement, "started")
    assert store_report(scene, placement, "ended") == {"state": "ended"}
    assert ticket_of(scene, session)[2] is True
    assert poll(scene, session)["placement_state"] == "ended"


@pytest.mark.parametrize("gone", ["task_closed", "session_ended", "source_gone"])
def test_a_report_ends_a_placement_whose_source_is_gone(scene: Moves, gone: str) -> None:
    """`source_gone`: the target's next report ends the live placement `cancelled` with the reason - its task closed,
    its session ending, or before the start its ticket's time lapsed (the source stopped polling); the first two close
    the ticket, the last gives its grant back."""
    task, session, placement = placed_on_room(scene)
    if gone == "task_closed":
        scene.desk.execute("UPDATE hub.task SET state = 'closed', closed_at = %s WHERE id = %s", scene.now(), task)
    elif gone == "session_ended":
        scene.desk.execute("UPDATE hub.session SET state = 'stopping' WHERE id = %s", session)
    else:
        scene.desk.hub.clock.advance(int(work.ATTEMPT_LEASE.total_seconds()) + 1)
    assert store_report(scene, placement, "alive") == {"state": "cancelled"}
    assert placements(scene, session) == [(scene.room.id, "cancelled", gone)]
    target, _granted, closed, _reason, _retry = ticket_of(scene, session)
    assert (target, closed) == (None, gone != "source_gone")


def test_a_report_out_of_its_order_is_refused_and_a_repeated_accepted_changes_nothing(scene: Moves) -> None:
    """`started` before `accepted` and `refused` of a running VM are `request_invalid`; a repeated `accepted` answers
    `accepted` again and only renews the lease."""
    _task, _session, placement = placed_on_room(scene)
    with pytest.raises(HubError, match="request_invalid"):
        store_report(scene, placement, "started")
    assert store_report(scene, placement, "accepted") == {"state": "accepted"}
    scene.desk.hub.clock.advance(5)
    assert store_report(scene, placement, "accepted") == {"state": "accepted"}
    [(expires,)] = scene.desk.rows("SELECT expires_at FROM hub.work_placement WHERE id = %s", placement)
    assert expires == scene.now() + work.ATTEMPT_LEASE
    assert store_report(scene, placement, "started") == {"state": "running"}
    with pytest.raises(HubError, match="request_invalid"):
        store_report(scene, placement, "refused", "no_room")


def test_admit_waits_its_turn_behind_an_older_due_ticket(scene: Moves) -> None:
    """`turn`: an older ticket of `A` is due (another session's, never judged): the new ticket leaves `A`'s start to
    it, waits with the reason `turn`, and nothing is placed."""
    task, session = scene.task(state="working")
    sub = child(scene, task, session)
    now = scene.now()
    scene.desk.execute(
        "INSERT INTO hub.work_start (session_id, caller, ticket, kind, cpus, memory_mib, disk_mib, created_at,"
        " expires_at, retry_at) VALUES (%s, %s, %s, 'work', 1, 2048, 15360, %s, %s, %s)",
        sub,
        scene.short.id,
        f"{9:016x}",
        now,
        now + starts.LEASE,
        now,
    )
    answer = poll(scene, session)
    assert waits(answer) == ("waiting", starts.TURN)
    assert ticket_of(scene, session)[3] == starts.TURN
    assert placements(scene, session) == []
    # its turn is judged before any device is read: no figure of the caller (`held.held_back` without a capacity)
    assert answer["held_back"]["disk"]["free_mib"] is None
    assert answer["held_back"]["cores"]["device"] is None
    assert f": {held.TEXTS['turn']}. The VM needs " in answer["held_back"]["message"]


def test_admit_without_an_eligible_device_waits_ineligible(scene: Moves) -> None:
    """`ineligible`: no device of the workgroup has a known class (`eligible` leaves such a device out), so no device
    may take the placed work VM: the ticket waits with the reason `ineligible` and is judged again at its retry
    time."""
    _task, session = scene.task(state="working")
    scene.desk.execute(
        "UPDATE hub.device SET vm_class = NULL WHERE id = ANY(%s::uuid[])", [scene.short.id, scene.room.id]
    )
    assert waits(poll(scene, session)) == ("waiting", work.INELIGIBLE)
    assert ticket_of(scene, session)[3] == work.INELIGIBLE


def test_admit_held_back_after_a_refusal_waits_refused(scene: Moves) -> None:
    """`refused`: only `B` could take the start and it refused it within `REFUSAL_HOLD` (`A` can never hold its disk):
    the ticket waits with the reason `refused` (not `disk` or `busy`) until the hold ends."""
    _task, session, placement = placed_on_room(scene)
    assert store_report(scene, placement, "refused", "no_room") == {"state": "refused"}
    scene.desk.online(scene.short, {**FULL, disk.MAX: 10 * GIB})  # below the clone of one core: never on `A`
    answer = poll(scene, session)
    assert waits(answer) == ("waiting", starts.REFUSED)
    assert ticket_of(scene, session)[3] == starts.REFUSED
    assert f": {held.ANYWHERE['refused']}. " in answer["held_back"]["message"]


def owned(scene: Moves, task: str, *devices: Actor) -> None:
    """The devices are own devices of the task's organization."""
    scene.desk.execute(
        "UPDATE hub.device SET kind = 'org', owner_org = (SELECT org_id FROM hub.task WHERE id = %s)"
        " WHERE id = ANY(%s::uuid[])",
        task,
        [device.id for device in devices],
    )


def test_a_session_on_an_own_device_gets_its_work_vm_only_on_own_devices(scene: Moves) -> None:
    """Rule E-62 (module docstring of `agent_hub.workplace.store`): `A` is an own device without room and `B`, with
    room, one of the platform: the start waits for `A`'s disk instead of going to `B`. Once `B` is an own device of the
    same organization as well, it takes the start."""
    task, session = scene.task(state="working")
    owned(scene, task, scene.short)
    scene.desk.online(scene.short, FULL)
    assert waits(poll(scene, session)) == ("waiting", starts.DISK)
    assert placements(scene, session) == []
    owned(scene, task, scene.room)
    scene.desk.hub.clock.advance(4)  # past the retry time of the ticket
    answer = poll(scene, session)
    assert (answer["state"], answer["device_id"]) == ("placed", scene.room.id)


def test_an_own_device_takes_its_start_itself_beside_a_less_occupied_platform_device(scene: Moves) -> None:
    """The order of ADR-1452 ranks only the devices that may take the start: `B` carries less, but is no own device."""
    task, session = scene.task(state="working")
    busy(scene, scene.short)
    owned(scene, task, scene.short)
    answer = poll(scene, session)
    assert (answer["state"], answer["device_id"]) == ("placed", scene.short.id)


def test_a_session_on_a_platform_device_may_get_its_work_vm_on_an_own_device(scene: Moves) -> None:
    """The rule binds the start of an own device alone: a session on a platform device gets no item for a VM."""
    task, session = scene.task(state="working")
    owned(scene, task, scene.room)
    scene.desk.online(scene.short, FULL)
    assert poll(scene, session)["device_id"] == scene.room.id


def test_a_platform_device_that_refused_is_not_what_an_own_device_waits_for(scene: Moves) -> None:
    """`B` refused the start as a platform device, and `A` can never hold its disk: an own device ends the start at once
    instead of waiting (`refused`) for a device that may not take it."""
    task, session, placement = placed_on_room(scene)
    assert store_report(scene, placement, "refused", "no_room") == {"state": "refused"}
    owned(scene, task, scene.short)
    scene.desk.online(scene.short, {**FULL, disk.MAX: 10 * GIB})  # below the clone of one core
    assert poll(scene, session)["state"] == starts.IMPOSSIBLE


@pytest.mark.parametrize("caller", ["org", "platform"])
def test_an_own_device_of_another_organization_is_no_target_and_no_device_to_wait_for(
    scene: Moves, caller: str
) -> None:
    """`eligible` beside an own device of the same organization, `B`: `C`, an own device of another organization, is
    in neither result, before and after both refused the ticket, whatever the kind of the caller."""
    foreign = scene.device(ROOMY)
    task, session = scene.task(state="working", away=(foreign,))
    announced(scene, foreign)
    owned(scene, task, *([scene.short] if caller == "org" else []), scene.room)
    scene.desk.execute("UPDATE hub.device SET kind = 'org', owner_org = %s WHERE id = %s", new_id(), foreign.id)
    scene.desk.online(scene.short, FULL)
    assert poll(scene, session)["device_id"] == scene.room.id
    [(seq, org)] = scene.desk.rows(
        "SELECT w.seq, t.org_id FROM hub.work_start w, hub.task t WHERE w.session_id = %s AND t.id = %s", session, task
    )

    def found() -> tuple[set[str], set[str]]:
        devices = [scene.short.id, scene.room.id, foreign.id]
        with scene.desk.hub.pool.connection() as connection:
            free, held_back = work.eligible(connection, scene.short.id, devices, seq, scene.now(), org=org)
        return set(free), set(held_back)

    assert found() == ({scene.short.id, scene.room.id}, set())
    scene.desk.execute(
        "UPDATE hub.work_placement SET state = 'refused', ended_at = %s WHERE work_start = %s", scene.now(), seq
    )
    scene.desk.execute(
        "INSERT INTO hub.work_placement SELECT (jsonb_populate_record(p, jsonb_build_object('id', %s::text, 'target',"
        " %s::text))).* FROM hub.work_placement p WHERE p.work_start = %s",
        new_id(),
        foreign.id,
        seq,
    )
    assert found() == ({scene.short.id}, {scene.room.id})


def test_admit_with_the_only_target_holding_a_grant_waits_busy(scene: Moves) -> None:
    """`busy`: `B` holds the disk, but its one open grant is the first start's (not accepted yet): a second start
    waits with the reason `busy`."""
    task, session, _placement = placed_on_room(scene)
    sub = child(scene, task, session)
    assert waits(poll(scene, sub, 2)) == ("waiting", starts.BUSY)
    assert ticket_of(scene, sub)[3] == starts.BUSY


def test_a_placed_start_that_waits_names_why_with_the_callers_figures(scene: Moves) -> None:
    """Review 2 of #2233: the placed path answered a judged wait as a bare `waiting`, so the session read "Waiting for
    central VM assignment" and the device logged `held_back=none` (defect c of ML-16). It names the reason judged over
    every eligible device (`held.ANYWHERE`), with the figures of the caller's device, in the shape of the contract."""
    _task, session = scene.task(state="working")
    scene.desk.online(scene.short, FULL)
    scene.desk.online(scene.room, FULL)
    answer = poll(scene, session)
    contract = REPO_ROOT / "contracts" / "api" / "device-work-start.response.json"
    validator = jsonschema.Draft202012Validator(json.loads(contract.read_text(encoding="utf-8")))
    assert not list(validator.iter_errors(answer)), answer
    found = answer["held_back"]
    assert found["reason"] == starts.DISK
    assert found["short"] == ["disk"]
    assert found["disk"]["free_mib"] == 0  # `A` reports no room for a work VM (`FULL`)
    assert f": {held.ANYWHERE['disk']}. This device has 0.0 GiB of disk free for " in found["message"]
    assert held.AGAIN not in found["message"]
    [(kept,)] = scene.desk.rows("SELECT held FROM hub.work_start")  # what a session of the workgroup reads later
    judged = {name: found[name] for name in ("reason", *held.RESOURCES)}
    assert kept == {"at": format_time(scene.now()), **judged}


def test_a_start_that_waited_for_the_disk_past_the_backstop_ends(scene: Moves) -> None:
    """The backstop of `dispatch`: no device holds the disk now (both full), the ticket waits `disk`; once it waited
    `BACKSTOP` its next judgement ends it `impossible` with the reason `wait`."""
    _task, session = scene.task(state="working")
    scene.desk.online(scene.short, FULL)
    scene.desk.online(scene.room, FULL)
    assert waits(poll(scene, session)) == ("waiting", starts.DISK)
    assert ticket_of(scene, session)[3] == starts.DISK
    scene.desk.hub.clock.advance(int(starts.BACKSTOP.total_seconds()) + 1)
    scene.desk.online(scene.short, FULL)
    scene.desk.online(scene.room, FULL)
    answer = poll(scene, session)
    assert (answer["state"], answer["reason"]) == (starts.IMPOSSIBLE, starts.WAIT)
    assert ticket_of(scene, session)[2] is True


def test_a_placement_lets_the_backstop_count_anew(scene: Moves) -> None:
    """A placement found the disk, so the wait before it is over (`starts.counted`): once its target refused it, a wait
    for the disk has the whole backstop. Red before: the first poll that found the disk short again ended the start."""
    _task, session = scene.task(state="working")

    def asked(room: dict[str, int] = FULL) -> Any:
        scene.desk.online(scene.short, FULL)
        scene.desk.online(scene.room, room)
        return poll(scene, session)

    assert waits(asked()) == ("waiting", starts.DISK)
    scene.desk.hub.clock.advance(int(starts.BACKSTOP.total_seconds()) - 10)
    placed = asked(ROOMY)
    assert placed["state"] == "placed"
    assert store_report(scene, placed["placement_id"], "refused", "no_room") == {"state": "refused"}
    scene.desk.hub.clock.advance(120)  # past the time the target is held back after its refusal
    assert waits(asked()) == ("waiting", starts.DISK)
    scene.desk.hub.clock.advance(int(starts.BACKSTOP.total_seconds()))
    answer = asked()
    assert (answer["state"], answer["reason"]) == (starts.IMPOSSIBLE, starts.WAIT)


@pytest.mark.parametrize("end", ["ended", "lost", "source_gone"])
def test_the_backstop_counts_from_the_end_of_a_placement_that_outlived_it(scene: Moves, end: str) -> None:
    """A placement that lived longer than the backstop before it ended without a start (`_give_back`, `_cancelled`):
    the wait for the disk after it has the whole backstop. Red before: its first poll ended the start."""
    _task, session, placement = placed_on_room(scene)
    assert store_report(scene, placement, "accepted") == {"state": "accepted"}
    lived = 0
    while lived <= int(starts.BACKSTOP.total_seconds()):
        scene.desk.hub.clock.advance(60)
        lived += 60
        assert store_report(scene, placement, "alive") == {"state": "accepted"}
        assert poll(scene, session)["placement_state"] == "accepted"
    if end == "ended":
        assert store_report(scene, placement, "ended") == {"state": "ended"}
    else:
        scene.desk.hub.clock.advance(int(work.ATTEMPT_LEASE.total_seconds()) + 1)
        if end == "source_gone":
            assert store_report(scene, placement, "alive") == {"state": "cancelled"}

    def asked() -> Any:
        for device in (scene.short, scene.room):
            scene.desk.online(device, FULL)
        return poll(scene, session)

    assert waits(asked()) == ("waiting", starts.DISK)
    [(_target, state, reason)] = placements(scene, session)
    assert (state, reason) == {
        "ended": ("ended", None),
        "lost": ("lost", work.REASON_LOST),
        "source_gone": ("cancelled", work.SOURCE_GONE),
    }[end]
    scene.desk.hub.clock.advance(int(starts.BACKSTOP.total_seconds()))
    answer = asked()
    assert (answer["state"], answer["reason"]) == (starts.IMPOSSIBLE, starts.WAIT)


def test_a_placed_start_that_waits_during_a_rollout_is_not_ended_and_says_so(scene: Moves) -> None:
    """PR 3021: the wait for the disk of any device counts from the end of the rollout that holds the caller closed."""
    _task, session = scene.task(state="working")

    def asked() -> Any:
        for device in (scene.short, scene.room):
            scene.desk.online(device, FULL)
        return poll(scene, session)

    rollout(scene, scene.short, scene.room)
    for _ in range(3):
        answer = asked()
        assert waits(answer) == ("waiting", starts.DISK)
        assert answer["rollout"] is True
        scene.desk.hub.clock.advance(int(starts.BACKSTOP.total_seconds()) + 1)
    rollout(scene, scene.short, scene.room, closed=False)
    scene.desk.hub.clock.advance(-2)  # just below the backstop since the last judgement of the rollout
    answer = asked()
    assert waits(answer) == ("waiting", starts.DISK)
    assert "rollout" not in answer
    scene.desk.hub.clock.advance(4)
    answer = asked()
    assert (answer["state"], answer["reason"]) == (starts.IMPOSSIBLE, starts.WAIT)


def test_a_hub_that_was_away_judges_no_lease_at_once(scene: Moves, monkeypatch: pytest.MonkeyPatch) -> None:
    """The served gap (`runplace.store.served` and `lapsed`, which the placements reuse): after a silence of more than
    `SERVING_GAP` real seconds the hub serves anew, so a lease that ran out meanwhile does not end the placement at
    the first poll - its target may report again first."""
    _task, session, placement = placed_on_room(scene)
    scene.desk.hub.clock.advance(int(work.ATTEMPT_LEASE.total_seconds()) + 1)
    assert runplace._SERVED_AT is not None
    monkeypatch.setattr(runplace, "_SERVED_AT", runplace._SERVED_AT - runplace.SERVING_GAP - 1)
    answer = poll(scene, session)
    assert (answer["placement_id"], answer["placement_state"]) == (placement, "placed")
    assert placements(scene, session) == [(scene.room.id, "placed", None)]


def test_a_poll_with_another_size_is_refused(scene: Moves) -> None:
    """A ticket polled with another number of cores than it was opened with is `request_invalid`."""
    _task, session, _placement = placed_on_room(scene)
    with scene.desk.hub.pool.connection() as connection, connection.transaction():
        [(task_id,)] = connection.execute("SELECT task_id FROM hub.session WHERE id = %s", (session,)).fetchall()
        request = SimpleNamespace(session_id=UUID(session), ticket=f"{1:016x}", kind="work", cpus=2, action="poll")
        [task_row] = connection.execute(
            "SELECT id, org_id, wg_id, owner_id, state, state_reason FROM hub.task WHERE id = %s", (task_id,)
        ).fetchall()
        key = (request.session_id, request.ticket, UUID(scene.short.id), "work")
        with pytest.raises(HubError, match="request_invalid"):
            work.dispatch(
                connection,
                UUID(scene.short.id),
                request,
                scene.now(),
                0,
                task=TaskRow(*task_row),
                key=key,
                effects=None,
                judge=False,
            )


def test_the_poll_of_a_placed_ticket_of_an_ended_session_closes_it(scene: Moves) -> None:
    """`unjudged`: the session of a placed ticket is ending: its next poll closes the ticket and ends its placement that
    has not started (`close`: the ticket's row first, then the placement)."""
    _task, session, placement = placed_on_room(scene)
    scene.desk.execute("UPDATE hub.session SET state = 'stopping' WHERE id = %s", session)
    assert poll(scene, session) == {"state": "closed"}
    assert placements(scene, session) == [(scene.room.id, "cancelled", "released")]
    assert ticket_of(scene, session)[:3] == (None, None, True)
    assert placement


@pytest.mark.parametrize("state", ["suspended", "vm_assigning"])
def test_a_suspended_session_keeps_the_waiting_ticket_of_its_test_run(scene: Moves, state: str) -> None:
    """`unjudged` keeps what `starts.dispatch` keeps: both devices are full, the session's `test.run` waits, and the
    session is suspended (or gets a VM again). A poll before the retry time leaves the ticket open, the judged one
    after it as well, and the start is placed once `B` has room."""
    _task, session = scene.task(state="working")
    started_run(scene, session)
    scene.desk.online(scene.short, FULL)
    scene.desk.online(scene.room, FULL)
    assert waits(poll(scene, session)) == ("waiting", starts.DISK)
    scene.desk.execute("UPDATE hub.session SET state = %s WHERE id = %s", state, session)
    assert poll(scene, session) == {"state": "waiting"}  # before its retry time: `unjudged`
    assert ticket_of(scene, session)[2] is False
    scene.desk.hub.clock.advance(4)
    scene.desk.online(scene.short, FULL)
    scene.desk.online(scene.room, ROOMY)
    answer = poll(scene, session)
    assert (answer["state"], answer["device_id"]) == ("placed", scene.room.id)
    again = poll(scene, session)  # a live placement: `unjudged` as well
    assert (again["state"], again["placement_id"]) == ("placed", answer["placement_id"])


def test_an_early_poll_of_a_suspended_session_asks_once_for_its_running_test_run(
    scene: Moves, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The poll before the ticket's retry time of a session outside `starts.LIVE` sends `starts.TEST_RUNNING` exactly
    once, by the hub's own figures (`agent_hub.http.timing`)."""
    _task, session = scene.task(state="working")
    started_run(scene, session)
    scene.desk.online(scene.short, FULL)
    scene.desk.online(scene.room, FULL)
    assert waits(poll(scene, session)) == ("waiting", starts.DISK)
    scene.desk.execute("UPDATE hub.session SET state = 'suspended' WHERE id = %s", session)
    figures = timing.Timings()
    with monkeypatch.context() as recording:
        recording.setattr(timing, "TIMINGS", figures)
        assert poll(scene, session) == {"state": "waiting"}
    asked = timing.shape_of(starts.TEST_RUNNING)
    sent = [item for item in figures.snapshot().statements if item.owner.startswith("POST ")]
    assert sum(item.count for item in sent if item.shape == asked) == 1, sent


@pytest.mark.parametrize("running", [None, "succeeded"], ids=["no-test-run", "test-run-ended"])
def test_a_suspended_session_without_a_running_test_run_loses_its_waiting_ticket(
    scene: Moves, running: str | None
) -> None:
    _task, session = scene.task(state="working")
    if running is not None:
        started_run(scene, session, state=running)
    scene.desk.online(scene.short, FULL)
    scene.desk.online(scene.room, FULL)
    assert waits(poll(scene, session)) == ("waiting", starts.DISK)
    scene.desk.execute("UPDATE hub.session SET state = 'suspended' WHERE id = %s", session)
    assert poll(scene, session) == {"state": "closed"}
    assert ticket_of(scene, session)[2] is True
