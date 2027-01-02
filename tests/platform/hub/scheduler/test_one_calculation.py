"""U-HUB-scheduler (ADR-5880 section 4, contracts/changes/VM-REFUSAL.md): one calculation for the start of a VM. The hub
judges a device by what the device reports; the device's own check (`VmManager._take_slot`) reads what it measures.
Over a grid of measurements both give the same answer, so a start the hub orders is refused only when the device changed
after its report. A constant or a term that drifts apart on one side fails here."""

from __future__ import annotations

import asyncio
import itertools
from functools import partial
from types import SimpleNamespace
from typing import Any, cast

from agent_hub.scheduler import diskroom, refusals
from agent_hub.scheduler.core import Candidate, Capacity
from agent_runner.vm import capacity as device_ram
from agent_runner.vm import diskfit, refused
from agent_runner.vm.lifecycle import VmManager
from agent_runner.vm.pool import Pool

GIB = 1024
PHYSICAL = 64 * GIB
DEFAULT_VM = 8192
"""The memory of a VM of the default size, what a VM the device is creating is counted with."""
FREE_FOR_ONE = PHYSICAL - device_ram.HOST_BASE_MIB - device_ram.vm_footprint_mib(DEFAULT_VM)
"""The memory the host uses while exactly one VM of the default size fits."""
USED = (4096, FREE_FOR_ONE - 2 * 8400, FREE_FOR_ONE - 8400, FREE_FOR_ONE, FREE_FOR_ONE + 1, FREE_FOR_ONE + 6144, 63000)
RESERVE = diskfit.RESERVE_MIN_MIB
START = diskfit.START_GIB * GIB
DISKS = (
    # the container's free space and its size (None: not read)
    (RESERVE + START, None),
    (RESERVE + START - 1, None),
    (RESERVE + 3 * START, 200 * GIB),
    (RESERVE + 2 * START - 1, 200 * GIB),
    (RESERVE + 15 * GIB, None),
    (RESERVE + 3 * START, 1000 * GIB),
    (10 * GIB, None),
)
SIZES = ((2048, 15), (4096, 30), (8192, 60), (24576, 180))
"""The session VMs: memory in MiB, disk in GiB."""


def _measured(used: int, in_flight: int, settling: int) -> device_ram.Capacity:
    return device_ram.compute(
        physical_mib=PHYSICAL,
        reserve_mib=None,
        vm_memory_mib=DEFAULT_VM,
        vms=[("running", DEFAULT_VM)],
        in_flight=in_flight,
        other=device_ram.Usage(settling_mib=settling),
        measured_used_mib=used,
    )


def _figures(disk: tuple[int, int | None], starting_gib: int) -> diskfit.Figures:
    return diskfit.Figures(
        container_free_mib=disk[0],
        container_growth_mib=0,
        work_free_mib=None,
        work_growth_mib=0,
        container_size_mib=disk[1],
        container_starting_mib=starting_gib * GIB,
    )


def _hub(ram: device_ram.Capacity, queued: int, disk: diskfit.Figures, size: tuple[int, int]) -> str:
    """What the hub says against the VM from the device's report: empty when it orders the start."""
    report = {
        **ram.heartbeat(),
        "memory_free_mib": ram.memory_free_mib,
        "memory_measured_free_mib": ram.measured_free_mib,
        "memory_queued_mib": queued,
        **disk.heartbeat(),
    }
    return Candidate(
        "device", True, Capacity.of(report), session_memory_mib=size[0], session_disk_mib=size[1] * GIB
    ).start_short()


async def _device(
    ram: device_ram.Capacity, queued: int, disk: diskfit.Figures, size: tuple[int, int]
) -> refused.VmRefused | str | None:
    """The device's answer to the order from the same measurement: None, what must give room first, or its refusal."""

    async def value(found: Any, *_args: Any) -> Any:
        return found

    env = SimpleNamespace(
        disk_free_mib=lambda: disk.container_free_mib,
        figures=partial(value, disk.heartbeat()),
        other_usage=partial(value, device_ram.NO_USAGE),
        admission=SimpleNamespace(ahead_mib=partial(value, queued), hold=lambda _kind: None),
        log=lambda *_args: None,
    )
    pool: Any = SimpleNamespace(env=env, filling=0, disk_in_flight=lambda: disk.container_starting_mib // GIB)
    pool.disk_room_mib = partial(cast(Any, Pool.disk_room_mib), pool)
    manager: Any = SimpleNamespace(env=env, pool=pool, reserved=0, capacity=partial(value, ram))
    for name in ("_refuse", "_log_refusal", "_numbers"):
        setattr(manager, name, partial(getattr(VmManager, name), manager))
    try:
        short: str | None = await cast(Any, VmManager._take_slot)(
            manager, "wg", size[0], diskfit.start_gib(size[1])
        )
        return short
    except refused.VmRefused as exc:
        return exc


def test_the_hub_orders_exactly_the_starts_the_device_holds() -> None:
    """The memory and the host share of the VM, the VMs the device is creating and booting, the work VMs that go first,
    the reserve of the disk and the VMs whose disk the free space does not show yet: counted alike on both sides, and a
    refusal names the need the hub asked for."""

    async def run() -> set[str]:
        answers = set()
        grid = itertools.product(USED, (0, 1, 2), (0, 2256), (0, 4304), DISKS, (0, 16, 32), SIZES)
        for used, in_flight, settling, queued, disk, starting, size in grid:
            case = (used, in_flight, settling, queued, disk, starting, size)
            ram, figures = _measured(used, in_flight, settling), _figures(disk, starting)
            hub, device = _hub(ram, queued, figures, size), await _device(ram, queued, figures, size)
            assert (hub == "") is (device is None), (case, hub, device)
            if isinstance(device, refused.VmRefused):
                resource, need = str(device.refusal["resource"]), device.refusal["need_mib"]
                asked = diskroom.start_mib(size[1] * GIB) if resource == "disk" else diskroom.footprint_mib(size[0])
                assert need == asked, case
                answers.add(resource)
            else:
                answers.add(device or "fits")
        return answers

    # the grid saw a start that fits and every refusal; `short`: the device looks for idle VMs to stop, then refuses
    assert asyncio.run(run()) == {"fits", "disk", "turn", "short"}


def test_the_constants_are_the_runners() -> None:
    assert diskroom.VM_HOST_MIB == device_ram.VM_HOST_MIB
    assert diskroom.START_MIB == diskfit.START_GIB * GIB
    assert (diskroom.RESERVE_DIVISOR, diskroom.RESERVE_MIN_MIB) == (diskfit.RESERVE_DIVISOR, diskfit.RESERVE_MIN_MIB)
    assert (refusals.REASON, refusals.REPORTS) == (refused.REASON, refused.REPORTS)
    assert refused.CONTAINER_STARTING == diskroom.CONTAINER_STARTING
    for memory in (1, 2048, 8192, 24576):
        assert diskroom.footprint_mib(memory) == device_ram.vm_footprint_mib(memory)
    for gib in (1, 15, 16, 17, 60):
        assert diskroom.start_mib(gib * GIB) == diskfit.start_gib(gib) * GIB
    for size in (0, 199 * GIB, 200 * GIB, 201 * GIB, 1000 * GIB):
        assert diskroom.reserve_mib(size) == diskfit.reserve_mib(size)


def test_the_hub_reads_the_disk_room_of_the_devices_report() -> None:
    for disk, starting in itertools.product(DISKS, (0, 16, 32)):
        figures = _figures(disk, starting)
        assert diskroom.session_room_mib(figures.heartbeat()) == figures.room_mib()


def test_an_older_runner_reports_no_starting_disk_and_is_judged_as_before() -> None:
    """A runner of the release before sends no `disk_container_starting_mib`: the hub counts none and refuses nothing
    for it."""
    figures = _figures(DISKS[0], 16)
    report = figures.heartbeat()
    assert diskroom.session_room_mib(report) == 0
    del report[diskroom.CONTAINER_STARTING]
    assert diskroom.session_room_mib(report) == START
