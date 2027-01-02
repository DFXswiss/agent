"""U-HUB-scheduler (free figure, ADR-2020 D-2020-15, the owner's change of E-71 of 2026-12-22, package ML-21): the free
capacity of a device is the smallest of three free shares of the whole device - CPU, memory and disk -, each clamped to
0..1 and kept in thousandths, with the resource that binds it; the disk share counts the hub's reservations on the
device and the reserve no VM is placed into (ADR-2928); without the container's size or the disk figures there is no
figure (`agent_hub.scheduler.core.free_share`).

The owner's words: „die agent api muss doch wissen wie stark die runner frei sind, dafür braucht es doch diese zahl“."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from agent_hub.scheduler import diskroom
from agent_hub.scheduler.core import (
    DISK_SIZE,
    FREE_BINDINGS,
    FREE_FULL_MILLI,
    OPTIONAL_KEYS,
    Capacity,
    Free,
    free_share,
)
from agent_hub.stream.ws import OPTIONAL_CAPACITY_KEYS

ROOT = Path(__file__).parents[4]
GIB = 1024
SIZE = 228 * GIB + 225
"""The APFS container of an M6 of the inventory of 2026-12-22 (228.22 GiB, 233,697 MiB), in MiB."""


def disk(free_gib: int, growth_gib: int, size: int | None = SIZE) -> dict[str, int]:
    """The disk figures of a heartbeat: the container's free space and growth, and its size unless None."""
    found = {diskroom.CONTAINER_FREE: free_gib * GIB, diskroom.CONTAINER_GROWTH: growth_gib * GIB}
    return found if size is None else {**found, DISK_SIZE: size}


def test_the_disk_binds_the_device_the_score_called_81_percent_free() -> None:
    """The production measurement of 2026-12-22 13:44 UTC in the inventory: CPU 19 %, memory 14 % - the score calls
    the device 81 % free - while its container holds 120 GiB free. The figure is the disk share of what is free above
    the reserve of a tenth, and the disk is named as what binds it; the 115.5 GiB the disks may still take decide
    nothing (ADR-2928)."""
    found = free_share(19, 14, {**disk(120, 115), diskroom.CONTAINER_GROWTH: 115 * GIB + 512})
    assert found == Free(milli=425, binding="disk", cpu_milli=810, memory_milli=860, disk_milli=425)
    assert found.milli == min(found.cpu_milli, found.memory_milli, found.disk_milli or 0)


@pytest.mark.parametrize(
    ("cpu", "memory", "figures", "expected"),
    [
        # CPU binds
        (90, 40, disk(200, 20), Free(100, "cpu", 100, 600, 776)),
        # memory binds
        (10, 75, disk(200, 20), Free(250, "memory", 900, 250, 776)),
        # all three equal: the first of cpu, memory, disk names it
        (
            50,
            50,
            disk(600, 0, size=1000 * GIB),
            Free(500, "cpu", 500, 500, 500),
        ),
        # memory and disk equal below the CPU: memory comes first
        (
            0,
            50,
            disk(600, 0, size=1000 * GIB),
            Free(500, "memory", 1000, 500, 500),
        ),
        # a device at the limit everywhere
        (100, 100, disk(10, 10), Free(0, "cpu", 0, 0, 0)),
        # wholly free: the reserve is never offered
        (
            0,
            0,
            {diskroom.CONTAINER_FREE: SIZE, diskroom.CONTAINER_GROWTH: 0, DISK_SIZE: SIZE},
            Free(900, "disk", 1000, 1000, 900),
        ),
    ],
)
def test_the_figure_is_the_smallest_share_and_names_its_resource(
    cpu: int, memory: int, figures: dict[str, int], expected: Free
) -> None:
    assert free_share(cpu, memory, figures) == expected
    assert expected.binding in FREE_BINDINGS


def test_each_share_is_clamped_to_0_to_1_and_rounded_down() -> None:
    """A room below zero (less free than the reserve) is 0, never negative; a measured free space above the
    reported size (a size read before a resize) is 1, never more; thousandths are rounded down, so no rounding calls a
    device freer than it is."""
    over = free_share(0, 0, disk(10, 30))
    assert (over.disk_milli, over.milli, over.binding) == (0, 0, "disk")
    above = free_share(0, 0, disk(3000, 0, size=2000 * GIB))
    assert above.disk_milli == FREE_FULL_MILLI == 1000
    assert above.milli == 1000
    # 100 GiB above the reserve of 1000 GiB less one MiB is 99.999 thousandths: 99
    rounded = free_share(0, 0, {diskroom.CONTAINER_FREE: 200 * GIB - 1, DISK_SIZE: 1000 * GIB})
    assert rounded.disk_milli == 99


def test_the_hub_s_reservations_count_against_the_disk_share() -> None:
    """The room is the one the session placement reads (`diskroom.session_room_mib`): the measured free space less
    the reserve less every reservation the measurement does not hold yet - the work starts granted, the session VMs
    created, the pending session VMs and the stopped VMs a session restarts."""
    figures = disk(100, 20)
    reserved = diskroom.Reserved(
        work_mib=10 * GIB,
        session_mib=15 * GIB,
        pending=(("wg", 15 * GIB, 8 * GIB),),
        restarts=(("vm-00000001", 10 * GIB, 8 * GIB),),
    )
    assert reserved.container_mib == 50 * GIB
    left = 50 * GIB - SIZE // 10
    assert diskroom.session_room_mib(figures, reserved) == left
    assert free_share(0, 0, figures, reserved).disk_milli == left * 1000 // SIZE == 119
    assert free_share(0, 0, figures).disk_milli == (100 * GIB - SIZE // 10) * 1000 // SIZE == 338


def test_the_growth_of_the_disks_changes_no_figure() -> None:
    """What the disks could still grow to is shown and decides nothing, reported or not (ADR-2928)."""
    without = {diskroom.CONTAINER_FREE: 100 * GIB, DISK_SIZE: SIZE}
    assert free_share(0, 0, without) == free_share(0, 0, disk(100, 0)) == free_share(0, 0, disk(100, 500))


@pytest.mark.parametrize(
    "figures",
    [
        # a runner before the size (version 11): the disk figures without the container's size
        disk(100, 20, size=None),
        # no disk figures at all (a runner before DISK-MEASURED, or a failed read)
        {DISK_SIZE: SIZE},
        {},
        # incomplete figures: no container free space
        {diskroom.CONTAINER_GROWTH: 0, DISK_SIZE: SIZE},
        {diskroom.WORK_FREE: 10 * GIB, DISK_SIZE: SIZE},
        # a size of 0, or one that is no whole number, gives no share
        disk(100, 20, size=0),
        {**disk(100, 20), DISK_SIZE: True},
        {**disk(100, 20), DISK_SIZE: "228"},
    ],
)
def test_without_the_size_or_the_disk_figures_there_is_no_figure(figures: dict[str, object]) -> None:
    """No fallback (D-2020-15): the two other shares are kept, the disk share, the figure and its binding are None."""
    assert free_share(30, 40, figures) == Free(None, None, 700, 600, None)


@pytest.mark.parametrize("counter", ["work_vms_stopped", "work_vms_stopped_bytes"])
def test_the_stopped_work_vms_are_capacity_counters_of_the_contract(counter: str) -> None:
    """The device reports its stopped work VMs and the bytes they hold (WORKVM-DELETED.md): the hub's parser accepts
    both, the stored capacity keeps and serves them, and they change neither the free figure nor the room."""
    assert counter in OPTIONAL_CAPACITY_KEYS
    assert counter in OPTIONAL_KEYS
    with_it, without = ({**disk(100, 20), **more} for more in ({counter: 7}, {}))
    assert Capacity.of(with_it).json() == {**Capacity.of(without).json(), counter: 7}
    assert free_share(30, 40, with_it) == free_share(30, 40, without)
    capacity = json.loads((ROOT / "contracts" / "common.json").read_text())["$defs"]["capacity"]
    assert counter in capacity["properties"]
    assert counter in capacity["anyOf"][0]["properties"]
    assert counter in capacity["anyOf"][1]["propertyNames"]["enum"]


def test_the_size_is_a_capacity_counter_of_the_contract() -> None:
    """The device reports `disk_container_size_mib` in its heartbeat (FREE-FIGURE.md): the hub's parser accepts it,
    the stored capacity keeps and serves it, and the contract names it in the capacity and in both of its forms."""
    assert DISK_SIZE == "disk_container_size_mib"
    assert DISK_SIZE in OPTIONAL_CAPACITY_KEYS
    assert DISK_SIZE in OPTIONAL_KEYS
    assert Capacity.of(disk(1, 1)).json()[DISK_SIZE] == SIZE
    defs = json.loads((ROOT / "contracts" / "common.json").read_text())["$defs"]
    capacity = defs["capacity"]
    assert capacity["properties"][DISK_SIZE]["$ref"] == "#/$defs/count"
    assert DISK_SIZE in capacity["anyOf"][0]["properties"]
    assert DISK_SIZE in capacity["anyOf"][1]["propertyNames"]["enum"]
    row = defs["device_load"]["anyOf"][1]["properties"]
    assert row["free_binding"]["anyOf"][0]["enum"] == list(FREE_BINDINGS) == ["cpu", "memory", "disk"]
    assert list(row["free_shares"]["required"]) == list(FREE_BINDINGS)
    assert (defs["free_share"]["minimum"], defs["free_share"]["maximum"]) == (0, 1)
