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
from types import SimpleNamespace
from typing import Any, cast
from uuid import UUID

import pytest

from agent_hub import vm_size
from agent_hub.capacity import disk
from agent_hub.operations import placement
from agent_hub.scheduler import diskroom, load, occupancy
from agent_hub.scheduler.core import (
    RUNNING,
    STOPPED,
    Candidate,
    Capacity,
    Load,
    Placement,
    Vm,
    choose,
    free_ordered,
    judge,
)
from agent_hub.scheduler.diskroom import Reserved
from agent_hub.sessions.taskstate import TaskRow
from tests.platform.hub.tasks.support import Desk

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
    assert [(item.device_id, why) for item, why in judged.not_eligible] == [
        ("a", f"full(disk need_mib={SESSION_MIB + WORK_MIB} free_mib={SESSION_MIB + WORK_MIB - GIB})")
    ]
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
    assert tight.work_short()
    assert not enough.work_short()
    assert not silent.work_short()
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


def test_a_device_with_the_figure_zero_stays_eligible_and_comes_last() -> None:
    """A figure of 0 is a figure (D-2020-15), not a missing one: the decision still orders by the figures, the device
    stays eligible and comes after every freer one; alone it takes the session."""
    empty = device("z", score=1, free=0)
    some, most = device("a", score=50, free=300), device("b", score=90, free=600)
    assert free_ordered([empty, some, most])
    judged = judge([empty, some, most], NOW, strain=True, expect_work=True)
    assert [item.device_id for _value, item, _fit in judged.eligible] == ["b", "a", "z"]
    assert not judged.not_eligible
    assert chosen(empty, some, most) == "b"
    assert chosen(empty) == "z"
    decision = choose([empty, some], now=NOW)
    assert isinstance(decision, Placement)
    assert " free=a:300,z:0 " in decision.detail


STOPPED_VM = Vm("vm-1", STOPPED, 0, SESSION_MIB)
"""A stopped session VM of the workgroup with the disk of a one-core session VM."""


def test_the_restart_of_a_stopped_vm_holds_the_expected_work_vms_beside_it() -> None:
    """`Candidate.restart_disk_mib` with an extra (the expected work VMs of a new session): the stopped VM's disk and
    the extra fit the container's room, one MiB more does not; a restart the hub reserves already
    (`Reserved.restarting`) needs only the extra beside its reservation."""
    item = device("a", free=900, disk_gib=(SESSION_MIB + WORK_MIB) // GIB)
    assert not item.disk_short(item.restart_disk_mib(STOPPED_VM))
    assert not item.disk_short(item.restart_disk_mib(STOPPED_VM) + WORK_MIB)
    assert item.disk_short(item.restart_disk_mib(STOPPED_VM) + WORK_MIB + 1)
    reserved = replace(item, reserved=Reserved(restarts=((STOPPED_VM.vm_id, SESSION_MIB),)))
    assert reserved.reserved.restarting(STOPPED_VM.vm_id)
    assert not reserved.disk_short(reserved.restart_disk_mib(STOPPED_VM) + WORK_MIB)
    assert reserved.disk_short(reserved.restart_disk_mib(STOPPED_VM) + WORK_MIB + 1)
    # another stopped VM is not the reserved restart: its own disk counts beside the reservation, so no extra fits
    other = Vm("vm-2", STOPPED, 0, SESSION_MIB)
    assert not reserved.disk_short(reserved.restart_disk_mib(other))
    assert reserved.disk_short(reserved.restart_disk_mib(other) + 1)


def test_a_new_session_restarts_a_stopped_vm_only_where_its_work_vm_fits_too() -> None:
    """`Candidate.fit` with `expect_work` on the restart of a stopped VM (an older runner's `sessions_per_vm`, so the
    session takes the stopped VM): the level of a restart with the work VM's disk beside it, none without the room."""
    room = (SESSION_MIB + WORK_MIB) // GIB
    roomy = replace(device("a", free=900, disk_gib=room, sessions_per_vm=2), vms=(STOPPED_VM,))
    assert roomy.fit(expect_work=True).level == 2
    short = replace(device("a", free=900, disk_gib=room - 1, sessions_per_vm=2), vms=(STOPPED_VM,))
    assert short.fit().level == 2  # the targets of a move or a child: the restart alone, as before
    assert short.fit(expect_work=True).level == 0
    reserved = replace(roomy, reserved=Reserved(restarts=((STOPPED_VM.vm_id, SESSION_MIB),)))
    assert reserved.fit(expect_work=True).level == 2


def test_a_chosen_running_vm_keeps_the_session_only_where_its_expected_work_vm_fits() -> None:
    """`Candidate.fit` with `expect_work` through `choose` with `preferred`: the chosen device's running VM
    (`pinned_vm`) holds the session without new disk, so only the expected work VM's disk decides (`disk_short` of the
    extra). One MiB short of it, the session goes elsewhere; with exactly that disk it stays."""
    big = 1000 * GIB
    headroom = big - cast(int, diskroom.session_room_mib(_measured(big // GIB)))

    def chosen_device(room_mib: int) -> Candidate:
        capacity = {**ROOM, disk.CONTAINER_FREE: room_mib + headroom, disk.CONTAINER_GROWTH: 0}
        return replace(
            device("a", score=10, free=900),
            capacity=Capacity.of(capacity),
            vms=(Vm("vm-1", RUNNING, 1, SESSION_MIB),),
            pinned_vm="vm-1",
        )

    other = device("b", score=60, free=100)
    short = chosen_device(WORK_MIB - 1)
    assert short.fit().level == 1  # the running VM alone holds the session
    decision = choose([short, other], now=NOW, preferred="a")
    assert isinstance(decision, Placement), decision
    assert decision.device_id == "b"
    assert f"preferred=a:full(disk need_mib={WORK_MIB} free_mib={WORK_MIB - 1})" in decision.detail
    decision = choose([chosen_device(WORK_MIB), other], now=NOW, preferred="a")
    assert isinstance(decision, Placement), decision
    assert decision.device_id == "a"


def test_a_work_start_orders_by_the_figure_without_counting_an_expected_work_vm() -> None:
    """The admission of a work start (`agent_hub.capacity.starts._eligible`: `judge` with `strain`, no `expect_work`)
    orders its eligible devices by the figure while every one has it, else by the score; the work VM it starts is the
    one it asks for, so no expected work VM narrows its room."""
    bound, freer = device("a", score=10, free=120), device("b", score=40, free=600)
    started = judge([bound, freer], NOW, strain=True)
    assert [item.device_id for _value, item, _fit in started.eligible] == ["b", "a"]
    unknown = replace(bound, free_milli=None)
    started = judge([unknown, freer], NOW, strain=True)
    assert [item.device_id for _value, item, _fit in started.eligible] == ["a", "b"]
    short = device("c", free=900, disk_gib=SESSION_MIB // GIB)
    assert [item.device_id for _value, item, _fit in judge([short], NOW, strain=True).eligible] == ["c"]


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


def test_the_switch_off_reads_the_statements_of_before(monkeypatch: pytest.MonkeyPatch) -> None:
    """Off, the candidates' statement is the one before ML-22 byte for byte (no `d.free_milli`), on it appends that one
    column; the reservations' statement is the same either way and builds `Reserved.sessions` only on. The switch
    `central_images` is off here: on, it adds a statement of its own (`diskroom.IMAGE_RESERVED_SQL`)."""
    monkeypatch.setitem(occupancy._bound, "central_images", False)
    off, on = load.candidates_sql(by_free=False), load.candidates_sql(by_free=True)
    assert "free_milli" not in off
    assert on == off.replace(" FROM hub.wg_device a ", ", d.free_milli FROM hub.wg_device a ", 1)
    assert on != off
    executed: list[str] = []

    class Connection:
        def execute(self, statement: str, params: object) -> Any:
            executed.append(statement)
            row: tuple[Any, ...] = ("d-1", 0, 0, ["wg-2:1:3"], vm_size.SOLD, 0, [], False)
            return SimpleNamespace(fetchall=lambda: [row])

    plain = diskroom.reservations(Connection(), ["d-1"], NOW)["d-1"]
    counted = diskroom.reservations(Connection(), ["d-1"], NOW, sessions=True)["d-1"]
    assert executed == [diskroom.RESERVED_SQL, diskroom.RESERVED_SQL]
    assert plain.sessions == ()
    assert counted.sessions == (("wg-2", 3),)
    assert replace(counted, sessions=()) == plain


def test_a_device_without_a_class_reserves_no_placed_sessions(monkeypatch: pytest.MonkeyPatch) -> None:
    """`diskroom.reservations` with `sessions` (the switch on): a device without a class takes no placement, so its
    `wg:cores:sessions` give no `Reserved.sessions` (`diskroom._sessions`, as `_pending`). `central_images` is off: the
    stand-in answers the one statement of the reservations."""
    monkeypatch.setitem(occupancy._bound, "central_images", False)

    class Connection:
        def execute(self, statement: str, params: object) -> Any:
            row: tuple[Any, ...] = ("d-1", 0, 0, ["wg-2:1:3"], None, 0, [], False)
            return SimpleNamespace(fetchall=lambda: [row])

    assert diskroom.reservations(Connection(), ["d-1"], NOW, sessions=True)["d-1"].sessions == ()


def test_the_candidates_from_the_database_carry_no_figure_while_the_switch_is_off(
    desk: Desk, monkeypatch: pytest.MonkeyPatch
) -> None:
    """`load.candidates` (and `load.refreshed` after it) from the database: a device with a stored figure gives no
    candidate a figure, an expected work VM or placed sessions while the switch is off; on, it carries them."""
    device_id = desk.scene.device.id
    desk.online(desk.scene.device)
    desk.execute("UPDATE hub.device SET free_milli = 640, free_binding = 'disk' WHERE id = %s", device_id)

    def read(on: bool) -> Candidate:
        monkeypatch.setitem(load._bound, "placement_free_figure", on)
        with desk.hub.pool.connection() as connection:
            found = load.candidates(connection, desk.wg, desk.hub.clock(), 30)
            again = load.refreshed(connection, found, locked=False)
        return {item.device_id: item for item in again}[device_id]

    off = read(False)
    assert (off.free_milli, off.work_disk_mib, off.work_memory_mib, off.reserved.sessions) == (None, 0, 0, ())
    assert off.expected_work_vms() == 0
    on = read(True)
    assert on.free_milli == 640
    assert on.work_disk_mib > 0
