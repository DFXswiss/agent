"""ADR-2020 package ML-17, ADR-1774 gap V5: the hub switch `child_anywhere` (`agent_hub.scheduler.load.child_anywhere`)
decides how the child of a `subagent.request` is placed (`agent_hub.operations.placement.device_for`).

On, the child goes to the first usable device with room in the one order of every candidate, its parent's device one
candidate like any other, and with none it waits or is denied (`placement.Waits`). Off, the decision before ML-17
(`placement._beside_parent`): the parent's device keeps the child while it has room and is as little occupied as the
best other, else another device with room, else the parent's device - never `Waits`. The scenes are those of
`test_child_independent_placement.py`, without a database.
"""

from __future__ import annotations

from typing import Any
from uuid import UUID

import pytest

from agent_hub.features import CHILD_ANYWHERE, Switches
from agent_hub.operations import placement
from agent_hub.scheduler import load
from tests.platform.hub.operations.test_child_independent_placement import placed  # noqa: F401 - the fixture
from tests.platform.hub.scheduler.test_strain import STUDIO, ULTRA, device, studio

FULL = {"memory_free_mib": 1024, "memory_measured_free_mib": 1024}
"""A capacity whose warning is on: no room for a child (`placement.with_room` of the fixture)."""


@pytest.fixture(params=[True, False], ids=["on", "off"])
def anywhere(request: pytest.FixtureRequest, monkeypatch: pytest.MonkeyPatch, placed: Any) -> bool:  # noqa: F811
    """The switch, on and off in turn; set after `placed`, which sets it on for its own module."""
    del placed
    monkeypatch.setitem(load._bound, "child_anywhere", request.param)
    return bool(request.param)


def test_the_switch_is_read_from_the_bound_switches(monkeypatch: pytest.MonkeyPatch) -> None:
    """`load.bind` keeps the switch of the app's environment; `load.child_anywhere` reads it. The bound switches are
    a copy of this test, so no other test sees them."""
    monkeypatch.setattr(load, "_bound", dict(load._bound))
    load.bind(Switches("local", frozenset({CHILD_ANYWHERE})))
    assert load.child_anywhere()
    load.bind(Switches("prd"))
    assert not load.child_anywhere()


def test_a_child_goes_to_another_device_when_its_parents_has_no_room(placed: Any, anywhere: bool) -> None:  # noqa: F811
    """The parent's device is full and another device has room: the child is placed there, with the switch on and off
    alike."""
    parent = device(STUDIO, studio(**FULL), 10)
    other = device(ULTRA, studio(), 90)
    assert parent.capacity.low
    assert placed(STUDIO, parent, other) == UUID(ULTRA)


def test_the_parents_device_is_one_candidate_like_any_other(placed: Any, anywhere: bool) -> None:  # noqa: F811
    """Two free devices of equal strain and occupancy, the parent on the one with the higher load score. On, the order
    decides and the lower score takes the child wherever the parent runs; off, the parent's device keeps it on the tie
    (the deviation ML-17 ends). The better device is chosen in both states when the parent runs on it."""
    calm, busy = device(ULTRA, studio(), 10), device(STUDIO, studio(), 70)
    assert placed(ULTRA, calm, busy) == UUID(ULTRA)
    assert placed(STUDIO, calm, busy) == (UUID(ULTRA) if anywhere else UUID(STUDIO))


def test_with_no_room_anywhere_the_child_waits_only_while_the_switch_is_on(
    placed: Any,  # noqa: F811
    anywhere: bool,
) -> None:
    """No device has room. On, no device is named: the child waits (`Waits`, routable while another device takes a
    remote child). Off, the parent's device is the fallback, as before ML-17, also a full one."""
    full_parent = device(STUDIO, studio(**FULL), 10)
    full_other = device(ULTRA, studio(**FULL), 60)
    expected: object = placement.Waits("capacity_exhausted", routable=True) if anywhere else UUID(STUDIO)
    assert placed(STUDIO, full_parent, full_other) == expected


def test_a_parent_whose_runner_takes_no_remote_child(placed: Any, anywhere: bool) -> None:  # noqa: F811
    """ADR-1284 decision 6: a parent whose runner has not announced `capacity.move` keeps its child on its own device
    while that device has room, in both states. With its device full, on denies the request (`Waits` not routable,
    `workvm_unavailable` at the registration) and off places it there as before."""
    better, parent = device(ULTRA, studio(), 10), device(STUDIO, studio(), 70)
    assert placed(STUDIO, better, parent, outdated=(STUDIO,)) == UUID(STUDIO)
    full = device(STUDIO, studio(**FULL), 70)
    expected: object = placement.Waits("capacity_exhausted", routable=False) if anywhere else UUID(STUDIO)
    assert placed(STUDIO, better, full, outdated=(STUDIO,)) == expected


def test_a_child_of_its_own_program_never_goes_to_its_parents_device(placed: Any, anywhere: bool) -> None:  # noqa: F811
    """#1988's rule (ADR-1882, amendment of 2026-12-21) holds in both states: a review child of its own program goes
    only to another device that runs the program, never to its parent's, also when that is the best; with no other
    device that runs it no device is named (None), and the registration takes the reviewer's fallback
    (`register._review_fallback`, reason `no_device`)."""
    parent, other = device(STUDIO, studio(), 10), device(ULTRA, studio(), 90)
    assert placed(STUDIO, parent, other, runs=(STUDIO, ULTRA)) == UUID(ULTRA)
    assert placed(STUDIO, parent, other, runs=(STUDIO,)) is None
