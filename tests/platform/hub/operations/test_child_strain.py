"""A child placed by the hub (ADR-631 section 7) leaves a strained parent device for the least strained device with room
(ADR-1284): its work VMs would start and wait in the parent device's queue.

Every test runs with the hub switch `child_anywhere` off and on (`anywhere`): off, the placement before ML-17
(`placement._beside_parent`, stated in the module docstring of `agent_hub.operations.placement`, section "The switch",
and in `docs/platform/spec/03-api.md` section 4.6.2); on (rule E-92), the parent's device is judged like any other and
without room no device is named (`placement.Waits`)."""

from __future__ import annotations

from dataclasses import replace
from typing import Any
from uuid import UUID

import pytest

from agent_hub.capacity import room as capacity_room
from agent_hub.device.features import CAPACITY_MOVE, SUBAGENT_BESIDE
from agent_hub.operations import placement
from agent_hub.scheduler import load
from agent_hub.scheduler.core import Candidate
from tests.platform.hub.operations.support import CHILD_NEED
from tests.platform.hub.scheduler.test_strain import MINI, NOW, STUDIO, ULTRA, device, m5_ultra, m6_mini, studio


@pytest.fixture(params=[False, True], ids=["off", "on"])
def anywhere(request: pytest.FixtureRequest, monkeypatch: pytest.MonkeyPatch) -> bool:
    """The hub switch `child_anywhere` off and on in turn (`agent_hub.scheduler.load.child_anywhere`)."""
    monkeypatch.setitem(load._bound, "child_anywhere", request.param)
    return bool(request.param)


@pytest.fixture
def placed(monkeypatch: pytest.MonkeyPatch, anywhere: bool) -> Any:
    """`placement.device_for` over the given candidates (no database): room is the really free RAM for a child without
    bookings; `older` names the devices whose runner has not announced `capacity.move` (ADR-1284 decision 6), `below`
    those whose runner is below the minimum runner version (KONZEPT E-89). It runs with the switch `anywhere` sets."""
    assert load.child_anywhere() is anywhere
    found: list[Candidate] = []
    older: set[str] = set()
    old: set[str] = set()

    def inputs(*_args: Any, **_kwargs: Any) -> load.Inputs:
        return load.Inputs(list(found))

    def announced(_connection: Any, device: Any, feature: str) -> bool:
        assert feature in (CAPACITY_MOVE, SUBAGENT_BESIDE)
        # no runner of these scenes starts a child placed beside its parent later (ADR-2928)
        return feature == CAPACITY_MOVE and str(device) not in older

    def outdated(_connection: Any, devices: Any, feature: str) -> list[str]:
        assert feature == CAPACITY_MOVE
        return sorted(str(item) for item in devices if str(item) in older)

    monkeypatch.setattr(placement, "announced", announced)
    monkeypatch.setattr(placement, "outdated_devices", outdated)
    monkeypatch.setattr(placement, "outdated_parent", lambda *_args: False)
    monkeypatch.setattr(placement, "_bound", lambda *_args: False)
    monkeypatch.setattr(placement, "below_minimum", lambda _connection, device: str(device) in old)
    monkeypatch.setattr(load, "inputs", inputs)
    # the occupancy the candidates carry (ADR-1452): no database read again
    monkeypatch.setattr(load, "refreshed", lambda _connection, candidates: candidates)
    monkeypatch.setattr(load, "task_model", lambda *_args: False)
    # room by the hub's own formula without bookings, in the candidates' order: both branches
    # ask `with_room` once per placement
    monkeypatch.setattr(
        placement,
        "with_room",
        lambda _connection, items, _now: [
            item for item in items if capacity_room.has_room(item, CHILD_NEED, 0)
        ],
    )
    monkeypatch.setattr(load, "runtime_of", lambda *_args: None)
    # the scene's candidates are the workgroup's devices: another one with `capacity.move` lets a child wait (the task
    # is pinned to no program), and the task is below its bound of sessions that have not ended and the parent's device
    # below its bound of waiting first children
    monkeypatch.setattr(
        placement,
        "other_mover",
        lambda _connection, _wg, parent, _task=None, **_own: any(
            item.device_id != str(parent) and item.device_id not in older for item in found
        ),
    )
    monkeypatch.setattr(placement, "task_full", lambda *_args: False)
    monkeypatch.setattr(placement, "device_full", lambda *_args: False)

    def run(
        parent: str, *candidates: Candidate, outdated: tuple[str, ...] = (), below: tuple[str, ...] = ()
    ) -> UUID | placement.Waits | None:
        found[:] = candidates
        older.clear()
        older.update(outdated)
        old.clear()
        old.update(below)
        task: Any = type("Task", (), {"wg_id": "wg", "owner_id": "owner", "id": "task"})()
        return placement.device_for(None, task, UUID(parent), NOW, 30)  # type: ignore[arg-type]

    return run


def test_a_child_stays_on_a_parent_device_that_is_not_strained(placed: Any, anywhere: bool) -> None:
    """Off: the parent's device that is not strained keeps the child. On (rule E-92): of two devices without strain
    the order decides (here the lower score), not the parent's location."""
    chosen = placed(STUDIO, device(STUDIO, studio(), 70), device(ULTRA, studio(), 10))
    assert chosen == (UUID(ULTRA) if anywhere else UUID(STUDIO))
    assert placed(STUDIO, device(STUDIO, studio(), 10), device(ULTRA, studio(), 70)) == UUID(STUDIO)


def test_a_child_leaves_a_parent_device_whose_work_would_wait(placed: Any) -> None:
    """The parent device has room, but VMs wait in its queue: the child goes to a device without."""
    queued = studio(vms_queued=2, memory_queued_mib=8192)
    assert not queued.low
    chosen = placed(MINI, device(MINI, queued, 5, vm=True), device(ULTRA, studio(), 60))
    assert chosen == UUID(ULTRA)


def test_a_child_of_the_finding_goes_to_the_least_strained_device(placed: Any) -> None:
    """The Mac mini M6 of 2026-12-15 has no room; of the other two, the one whose queue waits for less RAM comes first,
    whatever the scores."""
    longer = studio(vms_queued=3, memory_queued_mib=24576)
    chosen = placed(
        MINI, device(MINI, m6_mini(), 5, vm=True), device(STUDIO, longer, 10, vm=True), device(ULTRA, m5_ultra(), 60)
    )
    assert chosen == UUID(ULTRA)


def test_without_any_room_the_child_stays_with_its_parent_only_while_the_switch_is_off(
    placed: Any, anywhere: bool
) -> None:
    """No device has room. Off: the child stays with its parent, as before. On (rule E-92): the parent's full device
    is no fallback; the child waits (`Waits`)."""
    chosen = placed(MINI, device(MINI, m6_mini(), 5, vm=True), device(ULTRA, m6_mini(), 60, vm=True))
    if not anywhere:
        assert chosen == UUID(MINI)
        return
    assert isinstance(chosen, placement.Waits)
    assert chosen.routable


def test_a_parent_on_an_older_runner_keeps_its_child(placed: Any, anywhere: bool) -> None:
    """ADR-1284 decision 6: the parent's runner has not announced `capacity.move` (its parser refuses
    `child_elsewhere`), so its child stays with it. Off, as before, although another device has room and its own is
    full; on, only its own device is usable - here full, so nothing is named and the request is denied (`routable`
    False), never a start on the full device. With a current runner the child goes to the device with room."""
    candidates = (device(MINI, m6_mini(), 5, vm=True), device(ULTRA, m5_ultra(), 60))
    found = placed(MINI, *candidates, outdated=(MINI,))
    if anywhere:
        assert isinstance(found, placement.Waits)
        assert not found.routable
    else:
        assert found == UUID(MINI)
    assert placed(MINI, *candidates) == UUID(ULTRA)
    assert placed(MINI, device(MINI, studio(), 5), outdated=(MINI,)) == UUID(MINI)  # eligible with room: its own


def test_a_parent_below_the_minimum_runner_version_never_keeps_its_child(placed: Any, anywhere: bool) -> None:
    """KONZEPT E-89: a parent device below the minimum runner version (no candidate, point 1a of the scheduler) keeps no
    child - with `capacity.move` the child goes to another device with room. Without one: off, the answer is None (the
    registration denies the request); on, the child waits for one that could take it, else the request is denied
    (`routable` False). Never the parent's device."""
    old = replace(device(MINI, m6_mini(), 70), below_minimum=True)
    candidates = (old, device(ULTRA, m5_ultra(), 60))
    assert placed(MINI, *candidates, below=(MINI,)) == UUID(ULTRA)
    full_other = device(ULTRA, m6_mini(), 60, vm=True)
    if not anywhere:
        assert placed(MINI, *candidates, below=(MINI,), outdated=(MINI,)) is None
        assert placed(MINI, *candidates, below=(MINI,), outdated=(ULTRA,)) is None
        assert placed(MINI, old, full_other, below=(MINI,)) is None
        assert placed(MINI, old, below=(MINI,)) is None
        return
    assert placed(MINI, *candidates, below=(MINI,), outdated=(MINI,)) == placement.Waits(
        "device_outdated", routable=False
    )
    # the only other device takes no remote child: nothing could ever start the child, so it is denied (not routable)
    assert placed(MINI, *candidates, below=(MINI,), outdated=(ULTRA,)) == placement.Waits(
        "device_outdated", routable=False
    )
    # another eligible device without room: nothing named, the child waits - never the old parent
    waits = placed(MINI, old, full_other, below=(MINI,))
    assert isinstance(waits, placement.Waits)
    assert waits.routable
    assert isinstance(placed(MINI, old, below=(MINI,)), placement.Waits)


def test_a_child_goes_only_to_a_device_that_takes_a_remote_child(placed: Any, anywhere: bool) -> None:
    """A candidate whose runner has not announced `capacity.move` is passed over: the child goes to the next device
    with room that has; when none has, off it stays with its parent, on it waits (the parent's full device is no
    fallback)."""
    candidates = (device(MINI, m6_mini(), 5, vm=True), device(ULTRA, m5_ultra(), 60), device(STUDIO, studio(), 70))
    assert placed(MINI, *candidates, outdated=(ULTRA,)) == UUID(STUDIO)
    found = placed(MINI, *candidates, outdated=(ULTRA, STUDIO))
    if anywhere:
        assert isinstance(found, placement.Waits)
    else:
        assert found == UUID(MINI)


def test_a_parent_strained_only_by_the_reason_queued_lets_its_child_go(
    placed: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Review 2 of #1284, point 7: a parent device strained by its queue through the RAM it waits for alone (no
    `vms_queued`) is strained in the key as well, so the child is not kept there even while the parent has room."""
    monkeypatch.setattr(placement, "with_room", lambda _connection, items, _now: list(items))
    reason_only = studio(memory_queued_mib=65536)
    assert reason_only.optional.get("vms_queued", 0) == 0
    assert reason_only.strain() == ("queue",)
    chosen = placed(STUDIO, device(STUDIO, reason_only, 5, vm=True), device(ULTRA, studio(), 60))
    assert chosen == UUID(ULTRA)
