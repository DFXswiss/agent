"""The placement by the free figure (ADR-2020 D-2020-15, package ML-22, KONZEPT E-71 as changed on 2026-12-22).

Among eligible devices of equal occupancy (ADR-1452) the one with the higher stored free figure comes first instead of
the one with the lower score, while every eligible device has a figure (`core.free_ordered`, `core.free_key`); a device
without a figure keeps the order of before for the whole decision, nothing is guessed. The figure only orders: what a
device must hold is the same with the switch `placement_free_figure` on and off (ADR-2928). The switch decides in
`agent_hub.scheduler.load`: off, no candidate carries a figure.
"""

from __future__ import annotations

from dataclasses import replace
from datetime import UTC, datetime
from types import SimpleNamespace
from typing import Any, cast
from uuid import UUID

import pytest

from agent_hub.capacity import disk
from agent_hub.operations import placement
from agent_hub.scheduler import diskroom, load
from agent_hub.scheduler.core import (
    RUNNING,
    Candidate,
    Capacity,
    Load,
    Placement,
    Vm,
    choose,
    free_ordered,
    judge,
)
from agent_hub.sessions.taskstate import TaskRow
from tests.platform.hub.tasks.support import Desk

NOW = datetime(2026, 12, 22, 15, 0, tzinfo=UTC)
GIB = 1024
SESSION_MIB = 15 * GIB
"""A one-core session VM's disk on the class sold."""
ROOM: dict[str, int] = {
    "vm_memory_budget_mib": 65536,
    "vm_memory_used_mib": 0,
    "pool_ready": 0,
}


def _measured(disk_gib: int) -> dict[str, int]:
    """The room of `ROOM` with `disk_gib` GiB of container room above the reserve."""
    return {**ROOM, disk.CONTAINER_FREE: disk_gib * GIB + diskroom.reserve_mib(), disk.CONTAINER_GROWTH: 0}


def device(
    name: str,
    *,
    score: int = 19,
    free: int | None = None,
    disk_gib: int = 500,
    occupancy: int = 0,
    **more: Any,
) -> Candidate:
    """An online, fresh, eligible candidate with `disk_gib` GiB of measured container room, its score and its stored
    free figure (`free`, None: none)."""
    capacity = {**_measured(disk_gib), **more}
    return Candidate(
        device_id=name,
        online=True,
        capacity=Capacity.of(capacity),
        load=Load(score, NOW),
        occupancy=occupancy,
        session_cpus=1,
        session_disk_mib=SESSION_MIB,
        free_milli=free,
    )


def chosen(*items: Candidate) -> str:
    decision = choose(items, now=NOW)
    assert isinstance(decision, Placement), decision
    return decision.device_id


def test_among_equal_occupancy_the_freer_device_comes_first_not_the_lower_score() -> None:
    """The production case of 2026-12-22: the score called a device 81 % free while its disk bound it."""
    disk_bound = device("a", score=19, free=120)
    freer = device("b", score=40, free=600)
    assert chosen(disk_bound, freer) == "b"
    assert chosen(freer, disk_bound) == "b"  # whatever the order they come in


def test_the_occupancy_stays_first() -> None:
    """The owner's change of E-71 of 2026-12-16 put the occupancy first; the free figure takes only the score's
    place."""
    busy = device("a", free=900, occupancy=3)
    calm = device("b", free=200, occupancy=0)
    assert chosen(busy, calm) == "b"


def test_a_device_without_a_figure_keeps_the_order_of_before_for_the_whole_decision() -> None:
    """No figure is guessed: while one eligible device has none, the score orders as before."""
    unknown = device("a", score=10, free=None)
    freer = device("b", score=40, free=900)
    assert not free_ordered([unknown, freer])
    assert chosen(unknown, freer) == "a"
    assert free_ordered([freer, device("c", free=0)])


def test_without_figures_the_decision_and_its_log_are_those_of_before() -> None:
    first, second = device("a", score=10), device("b", score=40)
    decision = choose([second, first], now=NOW)
    assert isinstance(decision, Placement)
    assert decision.device_id == "a"
    assert " free=" not in decision.detail


def test_the_log_names_every_eligible_devices_figure_when_the_decision_orders_by_it() -> None:
    decision = choose([device("a", free=120), device("b", free=600)], now=NOW)
    assert isinstance(decision, Placement)
    assert " free=b:600,a:120 " in decision.detail


def test_the_figure_never_makes_a_full_device_eligible() -> None:
    """CPU and memory 81 % free, the disk one GiB short of the session VM: no new session there while another device
    has room, whatever its free figure; with exactly the disk it is eligible and the figure puts it first."""
    short = device("a", score=19, free=900, disk_gib=SESSION_MIB // GIB - 1)
    roomy = device("b", score=60, free=100, disk_gib=200)
    assert chosen(short, roomy) == "b"
    judged = judge([short, roomy], NOW)
    assert [(item.device_id, why) for item, why in judged.not_eligible] == [
        ("a", f"full(disk need_mib={SESSION_MIB} free_mib={SESSION_MIB - GIB})")
    ]
    exact = device("a", score=19, free=900, disk_gib=SESSION_MIB // GIB)
    assert chosen(exact, roomy) == "a"


def test_the_figure_changes_no_yes_or_no() -> None:
    """The same devices with and without figures are asked for the same (ADR-2928)."""
    for room in (0, SESSION_MIB // GIB - 1, SESSION_MIB // GIB, 500):
        fits = {device("a", free=free, disk_gib=room).fit() for free in (None, 0, 1000)}
        assert len(fits) == 1


def test_a_child_leaves_its_parent_for_a_freer_device_of_equal_occupancy_only_by_the_figure() -> None:
    parent = device("p", free=200)
    other = device("o", free=700)
    weights = {"p": 1, "o": 1}
    pair, rest = (parent, parent.fit()), (other, other.fit())
    assert placement.balance_key(pair, weights) <= placement.balance_key(rest, weights)  # before: the parent keeps it
    assert placement.balance_key(pair, weights, by_free=True) > placement.balance_key(rest, weights, by_free=True)


def test_a_device_with_the_figure_zero_stays_eligible_and_comes_last() -> None:
    """A figure of 0 is a figure (D-2020-15), not a missing one: the decision still orders by the figures, the device
    stays eligible and comes after every freer one; alone it takes the session."""
    empty = device("z", score=1, free=0)
    some, most = device("a", score=50, free=300), device("b", score=90, free=600)
    assert free_ordered([empty, some, most])
    judged = judge([empty, some, most], NOW, strain=True)
    assert [item.device_id for _value, item, _fit in judged.eligible] == ["b", "a", "z"]
    assert not judged.not_eligible
    assert chosen(empty, some, most) == "b"
    assert chosen(empty) == "z"
    decision = choose([empty, some], now=NOW)
    assert isinstance(decision, Placement)
    assert " free=a:300,z:0 " in decision.detail


def test_a_chosen_device_is_asked_for_the_same_as_every_other() -> None:
    """A chosen VM is a preference (KONZEPT E-78): its device needs the disk of a session VM like every device
    (ADR-2928). One MiB short of it, the session goes elsewhere; with exactly that disk it stays."""
    need = SESSION_MIB

    def chosen_device(room_mib: int) -> Candidate:
        capacity = {**ROOM, disk.CONTAINER_FREE: room_mib + diskroom.reserve_mib(), disk.CONTAINER_GROWTH: 0}
        return replace(
            device("a", score=10, free=900),
            capacity=Capacity.of(capacity),
            vms=(Vm("vm-1", RUNNING, 1, SESSION_MIB),),
            pinned_vm="vm-1",
        )

    other = device("b", score=60, free=100)
    decision = choose([chosen_device(need - 1), other], now=NOW, preferred="a")
    assert isinstance(decision, Placement), decision
    assert decision.device_id == "b"
    assert f"preferred=a:full(disk need_mib={need} free_mib={need - 1})" in decision.detail
    decision = choose([chosen_device(need), other], now=NOW, preferred="a")
    assert isinstance(decision, Placement), decision
    assert decision.device_id == "a"


def test_a_work_start_orders_by_the_figure() -> None:
    """The admission of a work start (`agent_hub.capacity.starts._eligible`: `judge` with `strain`) orders its eligible
    devices by the figure while every one has it, else by the score."""
    bound, freer = device("a", score=10, free=120), device("b", score=40, free=600)
    started = judge([bound, freer], NOW, strain=True)
    assert [item.device_id for _value, item, _fit in started.eligible] == ["b", "a"]
    unknown = replace(bound, free_milli=None)
    started = judge([unknown, freer], NOW, strain=True)
    assert [item.device_id for _value, item, _fit in started.eligible] == ["a", "b"]


@pytest.mark.parametrize("anywhere", [False, True], ids=["beside-parent", "child-anywhere"])
def test_a_child_goes_to_the_freer_device_through_device_for(monkeypatch: pytest.MonkeyPatch, anywhere: bool) -> None:
    """`placement.device_for` with `by_free` (`core.free_ordered` over the eligible devices): at equal occupancy the
    child leaves its parent for a freer device. With the switch `child_anywhere` off it stays with its parent while one
    device has no figure and when both are equally free; on (ML-17), the one order decides, so the freer device takes
    it wherever the parent runs, and without figures or at equal ones the lower score and then the round do."""
    parent, other = device(PARENT, free=200), device(OTHER, free=700)
    found: list[Candidate] = []
    monkeypatch.setitem(load._bound, "child_anywhere", anywhere)
    monkeypatch.setattr(placement, "outdated_parent", lambda *args: False)
    monkeypatch.setattr(placement, "below_minimum", lambda *args: False)
    monkeypatch.setattr(placement, "_bound", lambda *args: False)
    monkeypatch.setattr(placement, "announced", lambda *args: True)
    monkeypatch.setattr(placement, "outdated_devices", lambda *args: [])
    monkeypatch.setattr(placement, "with_room", lambda connection, items, now: list(items))
    monkeypatch.setattr(load, "inputs", lambda *args, **kwargs: None)
    monkeypatch.setattr(load, "task_model", lambda *args: False)
    monkeypatch.setattr(load, "runtime_of", lambda *args: None)
    monkeypatch.setattr(load, "for_model", lambda *args: SimpleNamespace(candidates=list(found)))
    monkeypatch.setattr(load, "with_runtime", lambda connection, candidates, runtime: candidates)
    monkeypatch.setattr(load, "refreshed", lambda connection, candidates, **kwargs: candidates)
    task = cast(TaskRow, SimpleNamespace(id="task", wg_id="wg", owner_id="owner"))

    def child() -> UUID | placement.Waits | None:
        return placement.device_for(cast(Any, None), task, UUID(PARENT), NOW, 30)

    found[:] = [parent, other]
    assert child() == UUID(OTHER)
    if anywhere:
        found[:] = [replace(parent, free_milli=900), other]  # the parent's device is the freer one: it takes it
        assert child() == UUID(PARENT)
        return
    found[:] = [replace(parent, free_milli=None), other]  # the switch off, or one device without a figure
    assert child() == UUID(PARENT)
    found[:] = [parent, replace(other, free_milli=parent.free_milli)]  # equally free: the parent keeps it
    assert child() == UUID(PARENT)


PARENT = "0190f000-0000-7000-8000-0000000000a1"
OTHER = "0190f000-0000-7000-8000-0000000000a2"


def test_the_switch_off_reads_no_figure() -> None:
    """Off, the candidates' statement names no `d.free_milli`; on, it appends that one column."""
    off, on = load.candidates_sql(by_free=False), load.candidates_sql(by_free=True)
    assert "free_milli" not in off
    assert on == off.replace(" FROM hub.wg_device a ", ", d.free_milli FROM hub.wg_device a ", 1)
    assert on != off


def test_the_candidates_from_the_database_carry_no_figure_while_the_switch_is_off(
    desk: Desk, monkeypatch: pytest.MonkeyPatch
) -> None:
    """`load.candidates` (and `load.refreshed` after it) from the database: a device with a stored figure gives no
    candidate a figure while the switch is off; on, it carries it. The CPU use of the newest load measurement, which the
    room asks, comes either way."""
    device_id = desk.scene.device.id
    desk.online(desk.scene.device)
    desk.execute("UPDATE hub.device SET free_milli = 640, free_binding = 'disk' WHERE id = %s", device_id)

    def read(on: bool) -> Candidate:
        monkeypatch.setitem(load._bound, "placement_free_figure", on)
        with desk.hub.pool.connection() as connection:
            found = load.candidates(connection, desk.wg, desk.hub.clock(), 30)
            again = load.refreshed(connection, found, locked=False)
        return {item.device_id: item for item in again}[device_id]

    off, on = read(False), read(True)
    assert (off.free_milli, on.free_milli) == (None, 640)
    assert replace(on, free_milli=None) == off
    assert off.load is not None
    assert off.load.cpu_use_pct is not None
