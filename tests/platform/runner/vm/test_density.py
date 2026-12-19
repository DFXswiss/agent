"""The hub's soft target of open sessions per session VM (`vm.density`, ADR-1872): the open count of a measured VM, the
order of the running VMs and when a VM with room is crowded - by its measurements, never by the count alone.

The numbers of the cases are those of the evidence of ADR-1872 (4-core VMs of 8 GiB, 2026-11-29 to 2026-12-19)."""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any

import pytest

from agent_runner.metrics.memory import VmMemory
from agent_runner.metrics.parsers import GuestMetrics, GuestSession
from agent_runner.vm import density, room
from agent_runner.vm.records import VmRow

MIB = 1024 * 1024
TARGETS = {"session_vm_open_targets": [{"cpus": 4, "memory_mib": 8192, "open": 12}]}
NOW = datetime(2026, 12, 19, 12, 0, 0, tzinfo=UTC)


def vm(vm_id: str) -> VmRow:
    return VmRow(vm_id, f"wp-{vm_id}", "g1", "wg", "org", "running", "0" * 64, 4, 8192, NOW, NOW, NOW)


def guest(
    available_mib: int,
    sessions: list[tuple[str, int]],
    *,
    load1: float = 0.6,
    pressure: tuple[float, float] | None = None,
    prefix: str = "0193000a-0000-7000-8000-0000000",
) -> GuestMetrics:
    """A guest of 8 GiB with `available_mib` available and the sessions `(state, MiB)` it reports."""
    total = 8192 * MIB
    used = total - available_mib * MIB
    listed = tuple(
        GuestSession(f"{prefix}{index:05d}", state, {"mem_current_bytes": memory * MIB})
        for index, (state, memory) in enumerate(sessions)
    )
    some, full = pressure if pressure is not None else (0.0, 0.0)
    memory = VmMemory(
        total_bytes=total,
        available_bytes=total - used,
        psi_some_avg10=some,
        psi_some_avg60=some,
        psi_full_avg10=full,
        psi_full_avg60=full,
        swap_used_bytes=0,
    )
    vm_values = {"mem_total_bytes": total, "mem_used_bytes": used, "disk_total_bytes": 40 << 30}
    vm_values["disk_used_bytes"] = 10 << 30
    return GuestMetrics(vm_values, load1, listed, memory)


def judged(available_mib: int, sessions: list[tuple[str, int]], **kwargs: Any) -> room.Room:
    tasks = kwargs.pop("tasks", None)
    held = kwargs.pop("held", 0)
    return room.judge(guest(available_mib, sessions, **kwargs), 4, 0.85, tasks, held)


def light(count: int, mib: int = 260) -> list[tuple[str, int]]:
    """`count` open sessions of `mib` each, half working, half idle."""
    return [("working" if index % 2 else "idle", mib) for index in range(count)]


# -- the hub's targets -----------------------------------------------------------------------------------------------


def test_the_target_comes_from_the_hub_and_applies_to_its_package_only() -> None:
    found = density.targets(TARGETS)
    assert found == (density.Target(4, 8192, 12),)
    assert density.target_of(found, 4, 8192) == 12
    assert density.target_of(found, 8, 16384) is None  # another package keeps the order by ID
    assert density.target_of(found, 4, 4096) is None  # the same cores with other RAM is another package
    # an older hub sends no field: no target anywhere, the runner has no default of its own (rule E-78)
    assert density.targets(None) == density.targets({}) == ()


@pytest.mark.parametrize(
    "listed",
    [
        "12",
        [{"cpus": 4, "memory_mib": 8192}],
        [{"cpus": 4, "memory_mib": 8192, "open": 0}],
        [{"cpus": 4, "memory_mib": 8192, "open": True}],
        [{"cpus": "4", "memory_mib": 8192, "open": 12}],
        ["4:12"],
    ],
)
def test_a_malformed_target_is_left_out(listed: Any) -> None:
    assert density.targets({"session_vm_open_targets": listed}) == ()


# -- counting open sessions ------------------------------------------------------------------------------------------


def test_open_counts_every_main_session_and_subagent_once_and_leaves_out_suspended_and_ended() -> None:
    reported = [("working", 300)] * 4 + [("idle", 220)] * 3 + [("agent_starting", 40)]
    reported += [("suspended", 200)] * 2 + [("stopped", 0), ("failed", 0)]
    metrics = guest(4000, reported)
    ids = [session.session_id for session in metrics.sessions]
    # one task with a main session and three subagents, the others a task each; two sessions placed, not reported
    tasks = {ids[0]: "t1", ids[1]: "t1", ids[2]: "t1", ids[3]: "t1"} | {sid: sid for sid in ids[4:]}
    tasks |= {"0193000a-0000-7000-8000-00000000ff01": "t9", "0193000a-0000-7000-8000-00000000ff02": "t9"}
    found = room.judge(metrics, 4, 0.85, tasks, held=1)
    # 8 open reported (the starting one once, not again as pending), 2 placed but not reported, 1 resume held
    assert found.open == 8 + 2 + 1
    assert found.pending == 2 + 1 + 1  # unchanged: the loading session holds room, it is counted open once
    assert found.heavy == 0


def test_heavy_sessions_are_those_of_400_mib_or_more() -> None:
    found = judged(4000, [("working", 450)] * 3 + [("working", 399), ("idle", 400), ("suspended", 900)])
    assert found.heavy == 4  # the suspended one holds no open place


def test_open_and_heavy_are_no_part_of_the_gate() -> None:
    """The room check compares as before: the two counts only order and hold back (`compare=False`)."""
    assert room.Room(True, 4096, 480, 0.35, open=3, heavy=1) == room.Room(True, 4096, 480, 0.35)


# -- order -----------------------------------------------------------------------------------------------------------


def test_below_the_target_the_fullest_vm_first_then_the_least_full_one() -> None:
    rows = [vm(f"vm-0000000{index}") for index in range(1, 7)]
    counts = {"vm-00000001": 14, "vm-00000002": 3, "vm-00000003": 11, "vm-00000004": 12, "vm-00000005": 20}
    ordered = [row.id for row in density.order(rows, counts, 12)]
    # under the target: 11, 3, 0 (vm-6 has none); at or above it: 12, 14, 20
    assert ordered == ["vm-00000003", "vm-00000002", "vm-00000006", "vm-00000004", "vm-00000001", "vm-00000005"]


def test_ties_go_by_vm_id() -> None:
    rows = [vm("vm-000000bb"), vm("vm-000000aa"), vm("vm-000000cc")]
    counts = {"vm-000000aa": 5, "vm-000000bb": 5, "vm-000000cc": 13}
    assert [row.id for row in density.order(rows, counts, 12)] == ["vm-000000aa", "vm-000000bb", "vm-000000cc"]


# -- crowded ---------------------------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("open_", "available_mib", "largest_mib"),
    [
        (8, 4600, 300),  # 8-10 open, light
        (11, 4096, 300),  # 10-12 open: 4.00 GiB in the median
        (12, 4096, 300),
        (13, 3441, 300),  # 13-14 open: 3.36 GiB
        (15, 3123, 400),  # 15-16 open: 3.05 GiB, a largest task of 400 MiB
        (16, 3123, 400),
        (17, 2950, 250),  # 17-18 open while their sessions are light
        (18, 2950, 250),
    ],
)
def test_a_vm_with_measured_room_is_not_crowded_below_or_some_way_above_the_target(
    open_: int, available_mib: int, largest_mib: int
) -> None:
    found = judged(available_mib, light(open_ - 1) + [("working", largest_mib)])
    assert found.fits is True
    assert found.open == open_
    assert density.crowded(found, 12) is None


@pytest.mark.parametrize(
    ("open_", "available_mib", "largest_mib"),
    [
        (20, 2650, 300),  # the sustained example of 2026-12-19: 20 open, 2597-2699 MiB available
        (19, 2662, 350),  # 17-22 open: 2.60 GiB in the median
        (17, 2662, 400),
    ],
)
def test_a_dense_vm_with_room_left_only_just_above_its_reserve_is_crowded(
    open_: int, available_mib: int, largest_mib: int
) -> None:
    found = judged(available_mib, light(open_ - 1) + [("working", largest_mib)])
    assert found.fits is True  # the gate of `vm.room` alone would still take it (as develop did)
    assert density.crowded(found, 12) == "dense"


@pytest.mark.parametrize(
    ("open_", "working", "available_mib"),
    [(16, 11, 1934), (22, 8, 1899)],  # the two low-memory samples of 2026-12-19
)
def test_the_two_low_memory_samples_take_no_session_before_and_after(
    open_: int, working: int, available_mib: int
) -> None:
    sessions = [("working", 274)] * working + [("idle", 219)] * (open_ - working)
    found = judged(available_mib, sessions, load1=0.8)  # low CPU
    assert found.fits is False  # the reserve already refuses it: nothing new is needed for these
    assert density.crowded(found, 12) is None


def test_eight_heavy_sessions_keep_room_for_one_more_to_grow_whatever_the_cpu() -> None:
    sessions = [("working", 450)] * 8 + [("idle", 220)] * 2
    tight = judged(2867, sessions, load1=0.2)  # 10 open, below the target, CPU almost idle
    assert tight.fits is True
    assert density.crowded(tight, 12) == "heavy"
    roomy = judged(4000, sessions, load1=0.2)
    assert density.crowded(roomy, 12) is None
    seven = judged(2867, [("working", 450)] * 7 + [("idle", 220)] * 3, load1=0.2)
    assert density.crowded(seven, 12) is None  # below `HEAVY_PLAN` the gate alone decides


def test_a_vm_at_the_target_with_a_high_load_is_crowded_below_it_not() -> None:
    above = judged(4000, light(13), load1=2.9)  # 72 % per vCPU before one more task
    assert above.fits is True
    assert density.crowded(above, 12) == "load"
    below = judged(4000, light(11), load1=2.9)
    assert density.crowded(below, 12) is None


def test_a_vm_without_room_or_unmeasured_is_never_judged_crowded() -> None:
    """The gates decide first: memory pressure, the reserve and an unmeasured guest are no room."""
    pressed = judged(4000, light(5), pressure=(0.5, 0.0))
    assert pressed.fits is False
    assert density.crowded(pressed, 12) is None
    assert density.crowded(room.UNMEASURED, 12) is None
    assert density.spare_mib(room.UNMEASURED) is None


def test_the_count_alone_never_makes_a_vm_crowded() -> None:
    """At 25 open with plenty of measured room (all idle and light) the VM is not crowded: the target is no limit."""
    found = judged(5200, light(25, 100), load1=0.5)
    assert found.fits is True
    assert density.crowded(found, 12) is None
