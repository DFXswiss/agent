"""A child placed by the hub (ADR-631 section 7) leaves a strained parent device for the least strained device with room
(ADR-1284): its work VMs would start and wait in the parent device's queue."""

from __future__ import annotations

from typing import Any
from uuid import UUID

import pytest

from agent_hub.operations import placement
from agent_hub.scheduler import load
from agent_hub.scheduler.core import Candidate
from tests.platform.hub.scheduler.test_strain import MINI, NOW, STUDIO, ULTRA, device, m5_ultra, m6_mini, studio


@pytest.fixture
def placed(monkeypatch: pytest.MonkeyPatch) -> Any:
    """`placement.device_for` over the given candidates (no database): room is the capacity warning off."""
    found: list[Candidate] = []

    def inputs(*_args: Any, **_kwargs: Any) -> load.Inputs:
        return load.Inputs(list(found))

    monkeypatch.setattr(placement, "outdated_parent", lambda *_args: False)
    monkeypatch.setattr(placement, "_bound", lambda *_args: False)
    monkeypatch.setattr(load, "inputs", inputs)
    monkeypatch.setattr(load, "task_model", lambda *_args: False)
    monkeypatch.setattr(placement, "room", lambda _connection, item, _now: not item.capacity.low)

    def run(parent: str, *candidates: Candidate) -> UUID | None:
        found[:] = candidates
        task: Any = type("Task", (), {"wg_id": "wg", "owner_id": "owner", "id": "task"})()
        return placement.device_for(None, task, UUID(parent), NOW, 30)  # type: ignore[arg-type]

    return run


def test_a_child_stays_on_a_parent_device_that_is_not_strained(placed: Any) -> None:
    chosen = placed(STUDIO, device(STUDIO, studio(), 70), device(ULTRA, studio(), 10))
    assert chosen == UUID(STUDIO)


def test_a_child_leaves_a_parent_device_whose_work_would_wait(placed: Any) -> None:
    """The parent device has room by its warning, but VMs wait in its queue: the child goes to a device without."""
    queued = studio(vms_queued=2, memory_queued_mib=8192)
    assert not queued.low
    chosen = placed(MINI, device(MINI, queued, 5, vm=True), device(ULTRA, studio(), 60))
    assert chosen == UUID(ULTRA)


def test_a_child_of_the_finding_goes_to_the_least_strained_device(placed: Any) -> None:
    """The Mac mini M6 of 2026-12-15 has no room; of the other two, the one with a free slot and one queued VM comes
    before the one without a free slot, whatever the scores."""
    full = studio(free=0, vms_queued=3, memory_queued_mib=8192)
    chosen = placed(
        MINI, device(MINI, m6_mini(), 5, vm=True), device(STUDIO, full, 10, vm=True), device(ULTRA, m5_ultra(), 60)
    )
    assert chosen == UUID(ULTRA)


def test_without_any_room_the_child_stays_with_its_parent(placed: Any) -> None:
    chosen = placed(MINI, device(MINI, m6_mini(), 5, vm=True), device(ULTRA, m6_mini(), 60, vm=True))
    assert chosen == UUID(MINI)
