"""Rule E-92, ADR-1774 gap V5: a child's device follows the one central order of every candidate, never its parent's
location (`agent_hub.operations.placement.device_for`, `order`, `usable`).

The tests run the real order (`agent_hub.capacity.room.eligible` with `agent_hub.scheduler.core.judge` and
`room_key`) over scenes without a database, as `test_child_strain.py` does: room is the capacity warning off, `older`
names the devices whose runner has not announced `capacity.move`, `below` those below the minimum runner version.
Every scene is placed once with the parent on each of its devices: the parent's location may change the answer only
where protocol compatibility or "no eligible device at all" decide, never where the order decides.
"""

from __future__ import annotations

from dataclasses import replace
from typing import Any
from uuid import UUID

import pytest

from agent_hub.device.features import CAPACITY_MOVE
from agent_hub.operations import placement
from agent_hub.scheduler import load
from agent_hub.scheduler.core import Candidate, NoPlacement, Placement, choose
from tests.platform.hub.scheduler.test_strain import MINI, NOW, STUDIO, ULTRA, device, m6_mini, studio

RUNTIME = "agent.codex-app-server"
"""The runtime feature of a second program a review subagent runs (ADR-1882)."""


@pytest.fixture
def placed(monkeypatch: pytest.MonkeyPatch) -> Any:
    """`placement.device_for` over the given candidates (no database, module docstring), with the hub switch
    `child_anywhere` on: these tests are the rule E-92 that switch turns on; the switch off is tested by
    `test_child_anywhere_switch.py` and `test_child_strain.py`."""
    monkeypatch.setitem(load._bound, "child_anywhere", True)
    found: list[Candidate] = []
    older: set[str] = set()
    old: set[str] = set()
    running: set[str] = set()  # the devices that announced the child's own program (`runtime`, ADR-1882)

    def announced(_connection: Any, device_id: Any, feature: str) -> bool:
        if feature == RUNTIME:
            return str(device_id) in running
        assert feature == CAPACITY_MOVE
        return str(device_id) not in older

    def with_runtime(_connection: Any, candidates: list[Candidate], runtime: str | None) -> list[Candidate]:
        return candidates if runtime is None else [item for item in candidates if item.device_id in running]

    def outdated(_connection: Any, devices: Any, feature: str) -> list[str]:
        assert feature == CAPACITY_MOVE
        return sorted(str(item) for item in devices if str(item) in older)

    monkeypatch.setattr(placement, "announced", announced)
    monkeypatch.setattr(placement, "outdated_devices", outdated)
    monkeypatch.setattr(placement, "outdated_parent", lambda *_args: False)
    monkeypatch.setattr(placement, "_bound", lambda *_args: False)
    monkeypatch.setattr(placement, "below_minimum", lambda _connection, device_id: str(device_id) in old)
    monkeypatch.setattr(load, "inputs", lambda *_args, **_kwargs: load.Inputs(list(found)))
    monkeypatch.setattr(load, "refreshed", lambda _connection, candidates: candidates)
    monkeypatch.setattr(load, "task_model", lambda *_args: False)
    monkeypatch.setattr(load, "with_runtime", with_runtime)
    # room is the capacity warning off, in the candidates' order: both branches ask `with_room` once per placement
    monkeypatch.setattr(
        placement, "with_room", lambda _connection, items, _now: [item for item in items if not item.capacity.low]
    )
    # the scene's candidates are the workgroup's devices: another one with `capacity.move` lets a child wait
    monkeypatch.setattr(
        placement,
        "other_mover",
        lambda _connection, _wg, parent: any(
            item.device_id != str(parent) and item.device_id not in older for item in found
        ),
    )

    def run(
        parent: str,
        *candidates: Candidate,
        outdated: tuple[str, ...] = (),
        below: tuple[str, ...] = (),
        runs: tuple[str, ...] | None = None,
    ) -> UUID | placement.Waits | None:
        """`runs`: the child runs its own program (ADR-1882), which only these devices announced; None: the task's."""
        found[:] = candidates
        older.clear()
        older.update(outdated)
        old.clear()
        old.update(below)
        running.clear()
        running.update(runs or ())
        task: Any = type("Task", (), {"wg_id": "wg", "owner_id": "owner", "id": "task"})()
        runtime = None if runs is None else RUNTIME
        return placement.device_for(None, task, UUID(parent), NOW, 30, runtime=runtime)  # type: ignore[arg-type]

    return run


def _each_parent(placed: Any, *candidates: Candidate) -> set[UUID | None]:
    """The answers with the parent on each device of the scene: one answer means the location decided nothing."""
    return {placed(item.device_id, *candidates) for item in candidates}


def test_two_free_devices_the_lower_score_takes_the_child_wherever_the_parent_runs(placed: Any) -> None:
    """Both devices are free and equally occupied: the lower load score decides (ADR-1452), with the parent on the
    first, on the second, and with the scores swapped. Before rule E-92 the parent's device kept the child on a tie of
    strain and occupancy, whatever its score."""
    low, high = device(ULTRA, studio(), 10), device(STUDIO, studio(), 70)
    assert _each_parent(placed, low, high) == {UUID(ULTRA)}
    swapped = device(ULTRA, studio(), 70), device(STUDIO, studio(), 10)
    assert _each_parent(placed, *swapped) == {UUID(STUDIO)}


def test_the_occupancy_comes_before_the_score_for_every_device(placed: Any) -> None:
    busy = replace(device(STUDIO, studio(), 5), occupancy=4)
    calm = replace(device(ULTRA, studio(), 90), occupancy=1)
    assert _each_parent(placed, busy, calm) == {UUID(ULTRA)}
    # the occupancies swapped: the other device takes it, again wherever the parent runs
    assert _each_parent(placed, replace(busy, occupancy=1), replace(calm, occupancy=4)) == {UUID(STUDIO)}


def test_an_exact_tie_takes_turns_by_the_round_never_by_the_parent(placed: Any) -> None:
    """Equal strain, occupancy and score: the turn of the decision's round decides (`occupancy.turn`), the same for a
    parent on either device, and the rounds alternate between the two."""
    chosen = []
    for round_ in range(4):
        scene = [replace(device(item, studio(), 40), occupancy=2, turn=round_) for item in (STUDIO, ULTRA)]
        answers = _each_parent(placed, *scene)
        assert len(answers) == 1, f"round {round_}: the parent's location decided {answers}"
        chosen.append(answers.pop())
    assert chosen == [UUID(STUDIO), UUID(ULTRA), UUID(STUDIO), UUID(ULTRA)]


def test_a_strained_parent_and_a_strained_other_are_ordered_alike(placed: Any) -> None:
    """The parent's device had to be free of strain to keep a child; another device was taken strained. Now both pass
    the same key (`room_key`): of two strained devices with room the less strained takes it, wherever the parent
    runs."""
    one_queued = device(STUDIO, studio(vms_queued=1), 5)
    three_queued = device(ULTRA, studio(vms_queued=3), 1)
    assert _each_parent(placed, one_queued, three_queued) == {UUID(STUDIO)}


def test_without_room_anywhere_no_device_is_named(placed: Any) -> None:
    """No device has room: no full device is named and the parent's is no fallback - the child waits with the typed
    reason `capacity_exhausted` (routable: the parent's runner follows a child elsewhere), wherever the parent runs."""
    full_a = device(STUDIO, studio(memory_free_mib=1024, memory_measured_free_mib=1024), 10)
    full_b = device(ULTRA, studio(memory_free_mib=1024, memory_measured_free_mib=1024), 60)
    assert full_a.capacity.low
    assert full_b.capacity.low
    assert _each_parent(placed, full_a, full_b) == {placement.Waits("capacity_exhausted", routable=True)}
    # a parent whose runner cannot follow a child elsewhere: not routable, the registration denies it
    assert placed(STUDIO, full_a, full_b, outdated=(STUDIO,)) == placement.Waits("capacity_exhausted", routable=False)


def test_room_comes_before_the_order_among_the_usable_devices(placed: Any) -> None:
    """The first device in the order has no room: the next one with room takes it, for a parent on either."""
    first_full = device(STUDIO, studio(memory_free_mib=1024, memory_measured_free_mib=1024), 1)
    second = device(ULTRA, studio(), 80)
    assert _each_parent(placed, first_full, second) == {UUID(ULTRA)}


def test_fewer_eligible_devices(placed: Any) -> None:
    """One eligible device takes the child wherever the parent runs; a parent device that is not eligible (it
    reported no score) is passed over; with no eligible device at all nothing is named - the child waits with the
    scheduler's typed reason, also on a parent below the minimum runner version."""
    stale = replace(device(STUDIO, studio(), 10), load=None)  # it never reported a score: not eligible
    free = device(ULTRA, studio(), 90)
    assert placed(STUDIO, stale, free) == UUID(ULTRA)
    assert placed(ULTRA, stale, free) == UUID(ULTRA)
    assert placed(ULTRA, free) == UUID(ULTRA)
    # zero eligible: the reason is the scheduler's own (`load_unknown` for devices without a score); the child may
    # wait only while another device of the workgroup could ever take it
    stale_other = replace(device(ULTRA, studio(), 10), load=None)
    assert placed(STUDIO, stale, stale_other) == placement.Waits("load_unknown", routable=True)
    assert placed(STUDIO, stale, stale_other, below=(STUDIO,)) == placement.Waits("load_unknown", routable=True)
    offline = replace(device(STUDIO, studio(), 10), online=False)
    offline_other = replace(device(ULTRA, studio(), 10), online=False)
    assert placed(STUDIO, offline, offline_other) == placement.Waits("device_offline", routable=True)


def test_a_workgroup_of_one_device_never_lets_a_child_wait(placed: Any) -> None:
    """Review 2 of #1845, defect 1: with no other device of the workgroup that takes a remote child, nothing could ever
    start a waiting child (the parent's device takes no child placed later), so the answer is not routable and the
    registration denies the request instead of leaving the parent's `subagent.request` waiting for good."""
    stale = replace(device(STUDIO, studio(), 10), load=None)
    full = device(STUDIO, studio(memory_free_mib=1024, memory_measured_free_mib=1024), 10)
    assert placed(STUDIO, stale) == placement.Waits("load_unknown", routable=False)
    assert placed(STUDIO, full) == placement.Waits("capacity_exhausted", routable=False)
    assert placed(STUDIO) == placement.Waits("device_offline", routable=False)
    # the only other device takes no remote child: the same
    other = device(ULTRA, studio(memory_free_mib=1024, memory_measured_free_mib=1024), 10)
    assert placed(STUDIO, full, other, outdated=(ULTRA,)) == placement.Waits("capacity_exhausted", routable=False)
    assert placed(STUDIO, full, other) == placement.Waits("capacity_exhausted", routable=True)


def test_eligible_devices_that_take_no_remote_child_are_named_as_the_reason(placed: Any) -> None:
    """The only eligible device has room but its runner takes no remote child, and the parent's device is full:
    nothing is named, the reason says why (`device_outdated`). A third, current device that is not eligible now (no
    score) could take the child later, so it waits; without that device nothing could ever start it, so the request
    is denied (`routable` False)."""
    full = device(STUDIO, studio(memory_free_mib=1024, memory_measured_free_mib=1024), 10)
    other = device(ULTRA, studio(), 90)
    later = replace(device(MINI, studio(), 10), load=None)
    waits = placement.Waits("capacity_exhausted", routable=True)
    assert placed(STUDIO, full, other, later, outdated=(ULTRA,)) == waits
    stale = replace(device(STUDIO, studio(), 10), load=None)
    outdated = placement.Waits("device_outdated", routable=True)
    assert placed(STUDIO, stale, other, later, outdated=(ULTRA,)) == outdated
    assert placed(STUDIO, full, other, outdated=(ULTRA,)) == placement.Waits("capacity_exhausted", routable=False)
    assert placed(STUDIO, stale, other, outdated=(ULTRA,)) == placement.Waits("device_outdated", routable=False)


def test_protocol_compatibility_is_the_only_difference_of_the_parents_device(placed: Any) -> None:
    """ADR-1284 decision 6: a parent whose runner has not announced `capacity.move` can take its child only on its own
    device (its parser refuses `child_elsewhere`), and only while the order finds that device eligible with room; a
    candidate without it is passed over. That is the protocol, not the order: with every runner current the same scene
    has one answer."""
    better, parent = device(ULTRA, studio(), 10), device(STUDIO, studio(), 70)
    assert _each_parent(placed, better, parent) == {UUID(ULTRA)}
    assert placed(STUDIO, better, parent, outdated=(STUDIO,)) == UUID(STUDIO)
    assert placed(STUDIO, better, parent, outdated=(ULTRA,)) == UUID(STUDIO)
    # the older parent's device is full or not eligible: no fallback to it, the request is denied (not routable)
    full = device(STUDIO, studio(memory_free_mib=1024, memory_measured_free_mib=1024), 70)
    assert placed(STUDIO, better, full, outdated=(STUDIO,)) == placement.Waits("capacity_exhausted", routable=False)
    stale = replace(parent, load=None)
    assert placed(STUDIO, better, stale, outdated=(STUDIO,)) == placement.Waits("device_outdated", routable=False)


def test_a_parent_below_the_minimum_runner_version_is_never_chosen(placed: Any) -> None:
    old = replace(device(MINI, studio(), 1), below_minimum=True)
    other = device(ULTRA, studio(), 90)
    assert placed(MINI, old, other, below=(MINI,)) == UUID(ULTRA)
    # alone: no other device could take it - not routable, denied (`CHILD_VERSION_REFUSAL`)
    assert placed(MINI, old, below=(MINI,)) == placement.Waits("device_outdated", routable=False)
    assert placed(MINI, old, other, below=(MINI,), outdated=(MINI,)) == placement.Waits(
        "device_outdated", routable=False
    )


def test_one_device_and_two_devices_give_the_same_device(placed: Any) -> None:
    """The same scenes once with the parent on the device the order chooses (one device: parent and child together)
    and once with it on another (two devices): the child's device is the same."""
    scenes = [
        (device(MINI, m6_mini(), 5, vm=True), device(STUDIO, studio(), 70), device(ULTRA, studio(), 20)),
        (replace(device(STUDIO, studio(), 30), occupancy=3), replace(device(ULTRA, studio(), 30), occupancy=2)),
        (device(STUDIO, studio(vms_queued=2), 1), device(ULTRA, studio(), 99)),
    ]
    for scene in scenes:
        answers = _each_parent(placed, *scene)
        assert len(answers) == 1, answers


FULL = {"memory_free_mib": 1024, "memory_measured_free_mib": 1024}
"""A device's capacity without room for a child (its capacity warning on)."""


def test_a_child_of_its_own_program_never_waits_without_a_device(placed: Any) -> None:
    """ADR-1882 merged with rule E-92 (Review 2 of #1845 at f08d668): the parent and another device announced
    `capacity.move` and both run the child's program, but neither has room. A child of the task's program waits there
    (routable); a child of its own program does not - `other_mover` does not ask whether another device runs that
    program - so it is not routable, and the registration takes the reviewer's fallback (`register._review_fallback`,
    reason `no_device`)."""
    parent = device(STUDIO, studio(**FULL), 10)
    other = device(ULTRA, studio(**FULL), 60)
    assert placed(STUDIO, parent, other) == placement.Waits("capacity_exhausted", routable=True)
    assert placed(STUDIO, parent, other, runs=(STUDIO, ULTRA)) == placement.Waits("capacity_exhausted", routable=False)


def test_a_device_without_the_childs_program_is_passed_over(placed: Any) -> None:
    """The only device with room does not run the child's own program: it is passed over, never named - None while
    only the parent's device runs the program, which never takes such a child, and the registration takes the
    reviewer's fallback (ADR-1882, amendment "the reviewer never starts on its parent's device"); a device that runs
    the program and has room takes the child, also when the parent's device does not run it."""
    parent = device(STUDIO, studio(**FULL), 10)
    roomy = device(ULTRA, studio(), 60)
    assert placed(STUDIO, parent, roomy, runs=(STUDIO,)) is None
    assert placed(STUDIO, parent, roomy, runs=(STUDIO, ULTRA)) == UUID(ULTRA)
    assert placed(STUDIO, parent, roomy, runs=(ULTRA,)) == UUID(ULTRA)


def test_no_device_with_the_childs_program_is_refused_as_adr_1882_refuses_it(placed: Any) -> None:
    """No device of the workgroup runs the child's own program: `device_for` answers None, as `_beside_parent` does,
    and the registration takes the reviewer's fallback (`register._review_fallback`); so does an older parent's
    runner (no `capacity.move`) without the program, whatever another device runs, and one with the program, whose
    own device never takes such a child (ADR-1882, amendment "the reviewer never starts on its parent's device")."""
    parent = device(STUDIO, studio(), 10)
    other = device(ULTRA, studio(), 60)
    assert placed(STUDIO, parent, other, runs=()) is None
    assert placed(STUDIO, parent, other, runs=(ULTRA,), outdated=(STUDIO,)) is None
    # an older parent's runner with the program and room: its own device is its only usable one, and it is refused
    assert placed(STUDIO, parent, other, runs=(STUDIO,), outdated=(STUDIO,)) is None
    assert placed(STUDIO, parent, other, runs=(STUDIO, ULTRA), outdated=(STUDIO,)) is None


def test_the_sweep_judges_the_expected_work_vms_the_first_placement_leaves_out() -> None:
    """Review 2 of #2046, defect 4 (ADR-1452 as amended by ADR-1774): the first placement orders the candidates as
    `capacity.room.eligible` judges them, without the expected work VMs of ML-22 (`placement.order`); the sweep places
    a waiting child by the scheduler's judgment of a new session (`core.choose`), which counts them. An unstrained
    device with room for a child whose free RAM does not hold its expected work VM leads the first placement's order,
    while the sweep takes the other device; alone, it leaves the waiting child without a device in the sweep."""
    tight = replace(device(ULTRA, studio(), 10), work_memory_mib=200_000)
    roomy = device(STUDIO, studio(), 70)
    assert tight.capacity.strain() == ()
    assert [item.device_id for item in placement.order([tight, roomy], NOW)] == [ULTRA, STUDIO]
    swept = choose([tight, roomy], now=NOW)
    assert isinstance(swept, Placement), swept
    assert swept.device_id == STUDIO, swept
    assert isinstance(choose([tight], now=NOW), NoPlacement)


def test_the_order_never_names_the_parent() -> None:
    """`order` takes no parent at all: the one order of every candidate."""
    scene = [device(STUDIO, studio(), 70), device(ULTRA, studio(), 10)]
    assert [item.device_id for item in placement.order(scene, NOW)] == [ULTRA, STUDIO]
    assert [item.device_id for item in placement.order(list(reversed(scene)), NOW)] == [ULTRA, STUDIO]
