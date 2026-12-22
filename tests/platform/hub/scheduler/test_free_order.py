"""The placement by the free figure (ADR-2020 D-2020-15, package ML-22, KONZEPT E-71 as changed on 2026-12-22).

Among eligible devices of equal occupancy (ADR-1452) the one with the higher stored free figure comes first instead of
the one with the lower score, while every eligible device has a figure (`core.free_ordered`, `core.free_key`); a device
without a figure keeps the order of before for the whole decision, nothing is guessed. The room of a new session on a
device with a figure also holds the work VM of 1 core each session placed there lets expect (`Candidate.fit` with
`expect_work`, `Candidate.expected_work_vms`): a device with CPU and memory 81 % free whose disk cannot hold the session
VM and that work VM gets no new session while another has room. The switch `placement_free_figure` decides in
`agent_hub.scheduler.load` (`_with_free`): off, no candidate carries a figure or an expected work VM.
"""

from __future__ import annotations

from dataclasses import replace
from datetime import UTC, datetime
from typing import Any

from agent_hub import vm_size
from agent_hub.capacity import disk
from agent_hub.operations import placement
from agent_hub.scheduler import load
from agent_hub.scheduler.core import Candidate, Capacity, Load, Placement, choose, free_ordered, judge
from agent_hub.scheduler.diskroom import Reserved

NOW = datetime(2026, 12, 22, 15, 0, tzinfo=UTC)
GIB = 1024
SESSION_MIB = 15 * GIB
"""A one-core session VM's disk on the class sold."""
WORK_MIB = vm_size.disk_gib(vm_size.DEFAULT_CPUS, vm_size.SOLD) * GIB
"""The disk of the work VM a new session lets expect (one core of the class sold)."""
WORK_RAM = vm_size.memory_mib(vm_size.DEFAULT_CPUS, vm_size.SOLD)
ROOM: dict[str, int] = {
    "vm_memory_budget_mib": 65536,
    "vm_memory_used_mib": 0,
    "vm_slots_total": 8,
    "vm_slots_free": 8,
    "pool_ready": 0,
}


def _measured(disk_gib: int) -> dict[str, int]:
    """The room of `ROOM` with `disk_gib` GiB of measured container room and no growth."""
    return {**ROOM, disk.CONTAINER_FREE: disk_gib * GIB, disk.CONTAINER_GROWTH: 0}


def device(
    name: str,
    *,
    score: int = 19,
    free: int | None = None,
    disk_gib: int = 500,
    occupancy: int = 0,
    expected: bool = True,
    **more: Any,
) -> Candidate:
    """An online, fresh, eligible candidate with `disk_gib` GiB of measured container room, its score, its stored free
    figure (`free`, None: none) and - like `load._with_free` while the switch is on - the expected work VM when it has a
    figure (`expected`)."""
    capacity = {**_measured(disk_gib), **more}
    counted = expected and free is not None
    return Candidate(
        device_id=name,
        online=True,
        capacity=Capacity.of(capacity),
        load=Load(score, NOW),
        occupancy=occupancy,
        session_cpus=1,
        session_disk_mib=SESSION_MIB,
        free_milli=free,
        work_disk_mib=WORK_MIB if counted else 0,
        work_memory_mib=WORK_RAM if counted else 0,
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


def test_a_device_whose_disk_holds_the_session_vm_but_not_its_work_vm_gets_no_new_session() -> None:
    """ML-22 acceptance: CPU and memory 81 % free, the disk holds the session VM alone - no new session there while
    another device has room for both; the free figure of that device never makes it eligible."""
    short = device("a", score=19, free=900, disk_gib=SESSION_MIB // GIB + WORK_MIB // GIB - 1)
    roomy = device("b", score=60, free=100, disk_gib=200)
    assert chosen(short, roomy) == "b"
    judged = judge([short, roomy], NOW, strain=True, expect_work=True)
    assert [(item.device_id, why) for item, why in judged.not_eligible] == [("a", "full")]
    # the same device with exactly the disk of both is eligible
    exact = device("a", score=19, free=900, disk_gib=SESSION_MIB // GIB + WORK_MIB // GIB)
    assert chosen(exact, roomy) == "a"


def test_the_expected_work_vm_counts_only_for_a_new_session() -> None:
    """The targets of a move or a child (`judge` without `expect_work`) keep their room test of before."""
    short = device("a", free=900, disk_gib=SESSION_MIB // GIB)
    assert short.fit().level > 0
    assert short.fit(expect_work=True).level == 0


def test_every_session_placed_there_lets_expect_a_work_vm() -> None:
    """The workgroup's pending sessions and those of other workgroups each let expect one work VM until they have
    their session VM (`Reserved.sessions`)."""
    other = Reserved(sessions=(("wg-2", 2),))
    item = device("a", free=900, disk_gib=1000)
    assert replace(item, pending=1, reserved=other).expected_work_vms() == 4
    # four work VMs of 15 GiB beside the new session VM: 75 GiB fit, 74 do not
    assert replace(item, pending=1, reserved=other, capacity=Capacity.of(_measured(75))).fit(expect_work=True).level
    assert not replace(item, pending=1, reserved=other, capacity=Capacity.of(_measured(74))).fit(expect_work=True).level
    assert device("b", free=None).expected_work_vms() == 0
    assert Reserved(sessions=(("wg-1", 1), ("wg-2", 2))).without("wg-1").expected_sessions == 2


def test_the_expected_work_vm_needs_its_ram_where_the_device_reports_its_free_ram() -> None:
    tight = device("a", free=900, memory_free_mib=WORK_RAM - 1)
    enough = device("b", free=100, memory_free_mib=WORK_RAM)
    silent = device("c", free=900)  # reports no free RAM: not judged by it, as before
    assert not tight.work_fits()
    assert enough.work_fits()
    assert silent.work_fits()
    assert tight.fit(expect_work=True).level == 0


def test_a_child_leaves_its_parent_for_a_freer_device_of_equal_occupancy_only_by_the_figure() -> None:
    parent = device("p", free=200)
    other = device("o", free=700)
    weights = {"p": 1, "o": 1}
    pair, rest = (parent, parent.fit()), (other, other.fit())
    assert placement.balance_key(pair, weights) <= placement.balance_key(rest, weights)  # before: the parent keeps it
    assert placement.balance_key(pair, weights, by_free=True) > placement.balance_key(rest, weights, by_free=True)


def test_the_switch_off_gives_no_candidate_a_figure_or_an_expected_work_vm() -> None:
    plain = device("a", expected=False)
    assert load._with_free(plain, 640, vm_size.SOLD, on=False) == plain
    assert load._with_free(plain, None, vm_size.SOLD, on=True) == plain  # no figure: nothing guessed
    found = load._with_free(plain, 640, vm_size.SOLD, on=True)
    assert (found.free_milli, found.work_disk_mib, found.work_memory_mib) == (640, WORK_MIB, WORK_RAM)
    classless = load._with_free(plain, 640, None, on=True)
    assert (classless.free_milli, classless.work_disk_mib) == (640, 0)
