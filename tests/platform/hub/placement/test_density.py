"""The hub's order of the running session VMs of a device by its soft target of open sessions (ADR-1872,
`agent_hub.placement.density`): the decision from the facts (pure), and the device state that carries it from the
stored VMs, sessions and samples (`GET /v1/device/state`, `session_vm_order`).

The numbers of the cases are those of the evidence of ADR-1872 (4-core VMs of 8 GiB, 2026-11-29 to 2026-12-19)."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import Any

import pytest

from agent_hub.outbox.handlers_metrics import LATEST_VALUES
from agent_hub.placement import density
from agent_hub.placement.density import VmFacts
from agent_hub.scheduler import diskroom
from agent_hub.scheduler.core import Candidate, Capacity, Load
from agent_hub.scheduler.diskroom import NONE, Reserved
from tests.platform.hub.device.support import Fleet
from tests.platform.hub.orgs.support import World, new_id
from tests.platform.hub.sessions.test_device_state import org_desk, state
from tests.platform.hub.tasks.support import Desk

MIB = 1024 * 1024
WG = "01930002-0000-7000-8000-00000000000a"


def vm(vm_id: str, open_: int, available: int | None, *, largest: int = 300, **kwargs: Any) -> VmFacts:
    """A running 4-core VM of 8 GiB; `available` None: no fresh sample."""
    return VmFacts(vm_id, kwargs.pop("wg_id", WG), 4, 8192, open_, available, None, largest, **kwargs)


# -- crowded ---------------------------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("open_", "available", "largest"),
    [
        (8, 4600, 300),  # 8-10 open, light
        (11, 4096, 300),  # 10-12 open: 4.00 GiB in the median
        (12, 4096, 300),
        (13, 3441, 300),  # 13-14 open: 3.36 GiB
        (15, 3123, 400),  # 15-16 open: 3.05 GiB, a largest task of 400 MiB
        (16, 3123, 400),
        (17, 2950, 260),  # 17-18 open while their sessions are light
        (18, 2950, 260),
        (25, 5200, 100),  # the count alone never makes a VM crowded
    ],
)
def test_a_vm_with_room_is_not_crowded_below_or_some_way_above_the_target(
    open_: int, available: int, largest: int
) -> None:
    assert density.crowded(vm("vm-0000000a", open_, available, largest=largest, load1=0.6)) is None


@pytest.mark.parametrize(
    ("open_", "available", "largest"),
    [
        (20, 2650, 300),  # the sustained example of 2026-12-19: 20 open, 2597-2699 MiB available
        (19, 2662, 350),  # 17-22 open: 2.60 GiB in the median
        (17, 2662, 400),
    ],
)
def test_a_dense_vm_with_room_only_just_above_its_reserve_is_crowded(open_: int, available: int, largest: int) -> None:
    found = vm("vm-0000000a", open_, available, largest=largest)
    assert (found.spare_mib or 0) >= 0  # the runner's reserve alone would still take it (develop did)
    assert density.crowded(found) == "dense"


@pytest.mark.parametrize(("open_", "available", "largest"), [(16, 1934, 274), (22, 1899, 274)])
@pytest.mark.parametrize("sample_reserve", [None, 793, 3000])
def test_the_two_low_memory_samples_are_full_whatever_reserve_the_sample_names(
    open_: int, available: int, largest: int, sample_reserve: int | None
) -> None:
    """16 open / 11 working at 1934 MiB and 22 open / 8 working at 1899 MiB with low CPU: below the placement's
    reserve. A real sample names `mem_reserve_bytes` of 793 MiB (the monitoring light's 10 %): it never lowers the
    floor of 2048 MiB / 25 %; a larger one raises it."""
    found = VmFacts("vm-0000000a", WG, 4, 8192, open_, available, sample_reserve, largest, load1=0.8)
    assert found.floor_mib == max(2048, sample_reserve or 0)
    assert density.crowded(found) == "full"


def test_a_sample_reserve_of_793_mib_does_not_make_a_tight_vm_safe() -> None:
    """With the light's 793 MiB as the floor 2600 MiB available would leave 1507 MiB after a task of 300 MiB; against
    the placement's 2048 MiB it is 252 MiB - dense at 20 open."""
    found = VmFacts("vm-0000000a", WG, 4, 8192, 20, 2600, 793, 300)
    assert (found.floor_mib, found.spare_mib, density.crowded(found)) == (2048, 252, "dense")


def test_eight_heavy_sessions_keep_room_for_one_more_whatever_the_cpu() -> None:
    assert density.crowded(vm("vm-0000000a", 10, 2867, largest=450, heavy=8, load1=0.2)) == "heavy"
    assert density.crowded(vm("vm-0000000a", 10, 4000, largest=450, heavy=8, load1=0.2)) is None
    assert density.crowded(vm("vm-0000000a", 10, 2867, largest=450, heavy=7, load1=0.2)) is None


def test_load_counts_at_or_above_the_target_only() -> None:
    assert density.crowded(vm("vm-0000000a", 13, 4000, largest=260, load1=2.9)) == "load"
    assert density.crowded(vm("vm-0000000a", 11, 4000, largest=260, load1=2.9)) is None


def test_pressure_and_an_unknown_sample() -> None:
    assert density.crowded(vm("vm-0000000a", 5, 4000, pressure_some=0.5, pressure_full=0.0)) == "pressure"
    assert density.crowded(vm("vm-0000000a", 5, 4000, pressure_some=0.0, pressure_full=0.01)) == "pressure"
    # fail safe at or above the target; below it the runner's own measurement decides as before
    assert density.crowded(vm("vm-0000000a", 12, None)) == "unmeasured"
    assert density.crowded(vm("vm-0000000a", 11, None)) is None


def test_the_reserve_the_vm_reports_counts() -> None:
    found = VmFacts("vm-0000000a", WG, 4, 8192, 5, 3000, 2900, 300)
    assert (found.spare_mib, density.crowded(found)) == (-200, "full")


def test_another_package_has_no_target() -> None:
    assert density.crowded(VmFacts("vm-0000000a", WG, 8, 16384, 30, 2100, None, 400)) is None
    assert density.decide([VmFacts("vm-0000000a", WG, 8, 16384, 3, 9000, None, 300)], new_vm=True) == {}


# -- order -----------------------------------------------------------------------------------------------------------


def test_below_the_target_the_fullest_vm_first_then_the_least_full() -> None:
    vms = [
        vm("vm-00000001", 14, 3380),
        vm("vm-00000002", 3, 6000),
        vm("vm-00000003", 11, 4096),
        vm("vm-00000004", 12, 4096),
        vm("vm-00000005", 0, 7000),
    ]
    assert density.decide(vms, new_vm=True) == {
        WG: {"order": ["vm-00000003", "vm-00000002", "vm-00000005", "vm-00000004", "vm-00000001"], "withheld": []}
    }


def test_the_observable_difference_an_under_target_vm_before_a_dense_one_of_an_earlier_id() -> None:
    """develop took the VM of the smallest ID with room; the hub names the one below the target first."""
    decided = density.decide([vm("vm-0000000a", 14, 3380), vm("vm-0000000b", 3, 6000)], new_vm=True)
    assert decided[WG]["order"] == ["vm-0000000b", "vm-0000000a"]


def test_a_vm_crowded_only_by_the_target_is_named_last_never_withheld() -> None:
    """`dense` and `load` are mild: a running VM with room is used before a cold start (no extra VM start for light
    work), only after every VM that is not crowded."""
    vms = [vm("vm-0000000a", 20, 2650), vm("vm-0000000b", 22, 2600, largest=200), vm("vm-0000000c", 5, 6000)]
    assert [density.crowded(item) for item in vms] == ["dense", "dense", None]
    # among them the most room above the reserve first: 352 MiB on vm-b, 302 on vm-a
    expected = {WG: {"order": ["vm-0000000c", "vm-0000000b", "vm-0000000a"], "withheld": []}}
    assert density.decide(vms, new_vm=True) == expected
    assert density.decide(vms, new_vm=False) == expected


def test_a_vm_under_real_pressure_is_withheld_while_the_device_can_start_one_else_named_last() -> None:
    """Heavy work, a VM below its reserve or under memory pressure: withheld, so a VM starts earlier; without the room
    for a VM or a ready pool VM it follows the others instead (the target refuses nothing). The runner takes a withheld
    VM last as well, when no stopped or new VM can be had (`agent_runner.vm.lifecycle._withheld_last`)."""
    vms = [
        vm("vm-0000000a", 10, 2867, largest=450, heavy=8),
        vm("vm-0000000b", 5, 4000, pressure_some=0.5, pressure_full=0.0),
        vm("vm-0000000c", 5, 6000),
        vm("vm-0000000d", 20, 2650),
    ]
    assert [density.crowded(item) for item in vms] == ["heavy", "pressure", None, "dense"]
    assert density.decide(vms, new_vm=True) == {
        WG: {"order": ["vm-0000000c", "vm-0000000d"], "withheld": ["vm-0000000b", "vm-0000000a"]}
    }
    assert density.decide(vms, new_vm=False) == {
        WG: {"order": ["vm-0000000c", "vm-0000000d", "vm-0000000b", "vm-0000000a"], "withheld": []}
    }


def test_workgroups_are_decided_apart() -> None:
    other = "01930002-0000-7000-8000-00000000000b"
    vms = [
        vm("vm-0000000a", 3, 6000),
        vm("vm-0000000b", 9, 4500, wg_id=other),
        vm("vm-0000000c", 10, 2867, largest=450, heavy=8),
    ]
    assert density.decide(vms, new_vm=True) == {
        WG: {"order": ["vm-0000000a"], "withheld": ["vm-0000000c"]},
        other: {"order": ["vm-0000000b"], "withheld": []},
    }


ROOM = {
    "vm_memory_budget_mib": 262144,
    "vm_memory_used_mib": 0,
    "pool_ready": 0,
    "cpus": 16,
    "memory_free_mib": 200000,
    "memory_measured_free_mib": 200000,
    "disk_container_free_mib": 400000,
    "disk_container_size_mib": 1000000,
}
"""A device with RAM, CPU and disk for one more VM of 4 cores and 8 GiB."""
NO_RAM: dict[str, Any] = {"memory_free_mib": 4096, "memory_measured_free_mib": 4096}


def device(cpu_use_pct: int | None = 20, reserved: Reserved = NONE, **figures: int) -> Candidate:
    capacity = {key: value for key, value in (ROOM | figures).items() if value >= 0}
    load = None if cpu_use_pct is None else Load(cpu_use_pct, datetime.now(UTC), cpu_use_pct=cpu_use_pct)
    return Candidate(
        "device", True, Capacity.of(capacity), load=load, cores=capacity.get("cpus", 0), reserved=reserved,
        session_cpus=4, session_memory_mib=8192, session_disk_mib=60 * 1024,
    )  # fmt: skip


@pytest.mark.parametrize(
    ("found", "expected"),
    [
        (device(), True),
        (device(**NO_RAM), False),  # RAM alone
        (device(memory_queued_mib=195000), False),  # taken by the queue
        (device(reserved=Reserved(work_memory_mib=195000)), False),  # promised since the measurement
        (device(cpu_use_pct=80), False),  # CPU alone: 3.2 of 16 cores free
        (device(cpu_use_pct=75), True),
        (device(cpu_use_pct=None), True),  # no fresh measurement: not judged by it, as in a placement
        (device(disk_container_free_mib=110000), False),  # disk alone: 10000 MiB above the reserve
        (device(**NO_RAM, pool_ready=1, vm_pool_cpus=4), True),  # a ready pool VM of these cores is there already
        (device(**NO_RAM, pool_ready=1, vm_pool_cpus=16), False),  # a pool VM of other cores is not taken for it
        (device(**NO_RAM, pool_ready=1), False),  # nor one whose cores are not named
        (device(pool_ready=1, vm_pool_cpus=16), True),  # the free resources hold the VM whatever the pool has
        (device(memory_free_mib=-1, memory_measured_free_mib=-1), False),  # no report: no room is known
        # the counts of an older runner's stored capacity decide nothing, in either direction
        (device(**NO_RAM, vm_slots_free=9, vm_slots_total=9), False),
        (device(vm_slots_free=0, vm_slots_total=9), True),
    ],
)
def test_a_new_vm_is_possible_only_by_the_free_ram_cpu_and_disk(found: Candidate, expected: bool) -> None:
    assert density.can_start_vm(found) is expected


def test_a_device_without_any_report_can_start_no_vm() -> None:
    assert not density.can_start_vm(Candidate("device", True, Capacity.of(None), session_cpus=4))


# -- the device state ------------------------------------------------------------------------------------------------


def report(desk: Desk, cpu_use_pct: int = 20, **figures: int) -> None:
    """The stored capacity `ROOM` of the desk's device with `figures`, and its load measured now, both as the hub stores
    them (the history of the measurements is append-only for its role)."""
    desk.set_capacity(desk.scene.device, ROOM | figures)
    desk.measure(desk.scene.device, cpu_use_pct, 10)


def add_vm(desk: Desk, vm_id: str, *, cpus: int = 4, memory: int = 8192, state_: str = "running") -> None:
    now = desk.hub.clock()
    desk.execute(
        "INSERT INTO hub.vm (id, device_id, wg_id, state, golden_version, cpus, memory_mib, disk_gib, created_at,"
        " state_at) VALUES (%s, %s, %s, %s, 'g1', %s, %s, 60, %s, %s)",
        vm_id, desk.scene.device.id, desk.wg, state_, cpus, memory, now, now,
    )  # fmt: skip


def sample(desk: Desk, kind: str, entity: str, *, age_s: int = 5, **values: Any) -> None:
    ts = desk.hub.clock() - timedelta(seconds=age_s)
    columns = ["entity_kind", "entity_id", "ts", "device_id", "reachable", "state", *values]
    desk.execute(
        f"INSERT INTO hub.metric_sample ({', '.join(columns)}) VALUES ({', '.join(['%s'] * len(columns))})",
        kind, entity, ts, desk.scene.device.id, True, "running", *values.values(),
    )  # fmt: skip
    # the newest sample with its figures, as the outbox handler keeps it (`handlers_metrics.LATEST`)
    figures = [name for name in values if name in LATEST_VALUES]
    named = "".join(f", {name}" for name in figures)
    desk.execute(
        f"INSERT INTO hub.metric_latest (entity_kind, entity_id, ts, device_id, state{named})"
        f" VALUES (%s, %s, %s, %s, 'running'{', %s' * len(figures)}) ON CONFLICT (entity_kind, entity_id) DO UPDATE"
        f" SET ts = EXCLUDED.ts{''.join(f', {name} = EXCLUDED.{name}' for name in figures)}",
        kind, entity, ts, desk.scene.device.id, *(values[name] for name in figures),
    )  # fmt: skip


def occupy(desk: Desk, task: str, parent: str, vm_id: str, count: int, *, mib: int, state_: str = "working") -> None:
    """`count` subagents of the task on the VM, each sampled with `mib` of memory."""
    for _ in range(count):
        child = new_id()
        desk.execute(
            "INSERT INTO hub.session (id, task_id, org_id, wg_id, owner_id, device_id, parent_session_id, depth, state,"
            " vm_id, created_at) VALUES (%s, %s, %s, %s, %s, %s, %s, 1, %s, %s, %s)",
            child, task, desk.org, desk.wg, desk.scene.writer.id, desk.scene.device.id, parent, state_, vm_id,
            desk.hub.clock(),
        )  # fmt: skip
        sample(desk, "session", child, mem_used_bytes=mib * MIB)


def test_the_device_state_names_the_hubs_order_from_stored_vms_sessions_and_samples(world: World, fleet: Fleet) -> None:
    """End to end over the real data path: samples with the `mem_reserve_bytes` a real 4-core guest sends (793 MiB,
    the monitoring light). An under-target VM is named before a dense one of an earlier ID; a dense VM is named last;
    a VM under memory pressure and the low-memory sample of 2026-12-19 (16 open at 1934 MiB) are withheld while the
    device has the RAM, the CPU and the disk for one more VM, named last without one of them. Suspended sessions are not
    counted, a VM of another package is not named."""
    desk = org_desk(world)
    task, main = desk.started()
    for vm_id in ("vm-0000000a", "vm-0000000b", "vm-0000000c", "vm-0000000e", "vm-0000000f"):
        add_vm(desk, vm_id)
    add_vm(desk, "vm-0000000d", cpus=8, memory=16384)
    # every session here is a subagent of one task: the sum on a VM is its largest task (main session and subagents
    # together, as the runner's reserve counts them)
    occupy(desk, task, main, "vm-0000000a", 14, mib=10)  # 140 MiB
    occupy(desk, task, main, "vm-0000000b", 3, mib=10)  # 30 MiB
    occupy(desk, task, main, "vm-0000000b", 4, mib=500, state_="suspended")  # hold no open place, count for nothing
    occupy(desk, task, main, "vm-0000000c", 20, mib=15)  # 300 MiB
    occupy(desk, task, main, "vm-0000000d", 2, mib=230)
    occupy(desk, task, main, "vm-0000000e", 5, mib=10)
    occupy(desk, task, main, "vm-0000000f", 16, mib=10)
    light: dict[str, Any] = {"mem_reserve_bytes": 793 * MIB, "mem_psi_some_avg60": 0.0, "mem_psi_full_avg60": 0.0}
    sample(desk, "vm", "vm-0000000a", guest_mem_available_bytes=3380 * MIB, load1=0.6, **light)
    sample(desk, "vm", "vm-0000000b", guest_mem_available_bytes=6000 * MIB, load1=0.3, **light)
    sample(desk, "vm", "vm-0000000c", guest_mem_available_bytes=2650 * MIB, load1=1.0, **light)
    sample(desk, "vm", "vm-0000000e", guest_mem_available_bytes=5000 * MIB, load1=0.3,
           **(light | {"mem_psi_some_avg60": 0.5}))  # fmt: skip
    sample(desk, "vm", "vm-0000000f", guest_mem_available_bytes=1934 * MIB, load1=0.8, **light)
    withheld = {"order": ["vm-0000000b", "vm-0000000a", "vm-0000000c"], "withheld": ["vm-0000000e", "vm-0000000f"]}
    report(desk)
    assert state(fleet, desk.scene.device)["session_vm_order"] == {desk.wg: withheld}
    # without the room for a VM and a ready pool VM the withheld VMs are named last instead: the target refuses nothing;
    # the count of an older runner's stored capacity changes nothing
    last = {"order": withheld["order"] + withheld["withheld"], "withheld": []}
    scarce: tuple[dict[str, int], ...] = (NO_RAM, {"cpu_use_pct": 90}, {"disk_container_free_mib": 100000})
    for figures in scarce:
        report(desk, **figures, vm_slots_free=9)
        assert state(fleet, desk.scene.device)["session_vm_order"][desk.wg] == last, figures
    report(desk, **NO_RAM, pool_ready=1, vm_pool_cpus=16)
    assert state(fleet, desk.scene.device)["session_vm_order"][desk.wg] == last
    report(desk, **NO_RAM, pool_ready=1, vm_pool_cpus=4)
    assert state(fleet, desk.scene.device)["session_vm_order"][desk.wg] == withheld


def test_the_vm_reserved_for_the_waiting_session_itself_takes_no_room_from_it(world: World, fleet: Fleet) -> None:
    """RAM for exactly one more VM (12000 MiB) while a session of the workgroup waits for that VM: a VM under real
    pressure stays withheld, so the session starts the VM that fits. The VM another workgroup's session waits for takes
    the room."""
    desk = org_desk(world)
    task, main = desk.started()
    add_vm(desk, "vm-0000000a")
    occupy(desk, task, main, "vm-0000000a", 3, mib=300)
    desk.execute("UPDATE hub.session SET vm_id = 'vm-0000000a' WHERE id = %s", main)
    sample(desk, "vm", "vm-0000000a", guest_mem_available_bytes=5000 * MIB, mem_psi_some_avg60=0.5)
    withheld, last = {"order": [], "withheld": ["vm-0000000a"]}, {"order": ["vm-0000000a"], "withheld": []}
    one = {"memory_free_mib": 12000, "memory_measured_free_mib": 12000}
    report(desk, **one)
    # the VM of the desk was given its workgroup just now: the reservation of a new VM is not the question here
    desk.execute("UPDATE hub.vm SET created_at = created_at - interval '1 hour' WHERE id = 'vm-0000000a'")
    assert state(fleet, desk.scene.device)["session_vm_order"] == {desk.wg: withheld}
    occupy(desk, task, main, "vm-0000000a", 1, mib=10)
    desk.execute(
        "UPDATE hub.session SET vm_id = NULL, state = 'requested', placed_at = %s"
        " WHERE id = (SELECT id FROM hub.session WHERE parent_session_id = %s ORDER BY id DESC LIMIT 1)",
        desk.hub.clock(), main,
    )  # fmt: skip
    with desk.hub.pool.connection() as connection:
        reserved = diskroom.reservations(connection, [desk.scene.device.id], desk.hub.clock())[desk.scene.device.id]
    assert [wg for wg, _, _ in reserved.pending] == [desk.wg]
    assert not density.can_start_vm(device(reserved=reserved, **one))
    assert density.can_start_vm(device(reserved=reserved.without_pending(desk.wg), **one))
    assert not density.can_start_vm(device(reserved=reserved.without_pending(new_id()), **one))
    assert state(fleet, desk.scene.device)["session_vm_order"] == {desk.wg: withheld}
    report(desk, **NO_RAM)
    assert state(fleet, desk.scene.device)["session_vm_order"] == {desk.wg: last}


def test_the_statement_sums_each_task_and_counts_heavy_sessions_from_stored_samples(world: World, fleet: Fleet) -> None:
    """Review 1 D5: two tasks on one VM, eight heavy sessions (450 MiB) and two light ones: the largest task is the
    sum of one task's sessions (main session and subagents together, as the runner's reserve counts them), not one
    session and not every session of the VM; `heavy` counts the open sessions of 400 MiB or more, never a suspended one.
    The device state withholds the VM as `heavy` while the device can start a VM."""
    desk = org_desk(world)
    first, first_main = desk.started()
    second, second_main = desk.started()
    add_vm(desk, "vm-0000000a")
    occupy(desk, first, first_main, "vm-0000000a", 4, mib=450)  # 1800 MiB, the largest task
    occupy(desk, second, second_main, "vm-0000000a", 4, mib=450)
    occupy(desk, second, second_main, "vm-0000000a", 2, mib=100)  # 2000 MiB: the second task is the largest
    occupy(desk, second, second_main, "vm-0000000a", 3, mib=900, state_="suspended")  # neither open nor heavy
    sample(desk, "vm", "vm-0000000a", guest_mem_available_bytes=5000 * MIB, mem_reserve_bytes=793 * MIB, load1=0.4,
           mem_psi_some_avg60=0.0, mem_psi_full_avg60=0.0)  # fmt: skip
    report(desk)
    with desk.hub.pool.connection() as connection:
        (found,) = density.facts(connection, desk.scene.device.id, desk.hub.clock())
    assert (found.open, found.largest_mib, found.heavy, found.available_mib) == (10, 2000, 8, 5000)
    # 5000 - 2000 - 2048 = 952 MiB above the floor: less than one more largest task with 8 heavy sessions
    assert (found.floor_mib, found.spare_mib, density.crowded(found)) == (2048, 952, "heavy")
    assert state(fleet, desk.scene.device)["session_vm_order"][desk.wg] == {"order": [], "withheld": ["vm-0000000a"]}


def test_a_stale_sample_counts_as_none(world: World, fleet: Fleet) -> None:
    desk = org_desk(world)
    task, main = desk.started()
    add_vm(desk, "vm-0000000a")
    occupy(desk, task, main, "vm-0000000a", 13, mib=10)
    sample(desk, "vm", "vm-0000000a", age_s=density.FRESH_SECONDS + 5, guest_mem_available_bytes=5000 * MIB)
    report(desk)
    # at or above the target without a fresh sample: withheld (fail safe)
    assert state(fleet, desk.scene.device)["session_vm_order"][desk.wg] == {"order": [], "withheld": ["vm-0000000a"]}


def test_no_session_no_statement_and_an_empty_order(world: World, fleet: Fleet) -> None:
    desk = org_desk(world)
    add_vm(desk, "vm-0000000a")
    assert state(fleet, desk.scene.device)["session_vm_order"] == {}
