"""The disk of a work VM clone (docs/platform/spec/13-work-vm.md section 2, ADR-1085): never less than the disk of the
base it is cloned from - Lima grows the disk of a clone but cannot shrink it (2026-12-15: every start on class M5
failed with "shrinking the disk (50GiB --> 25GiB) is not supported")."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import psycopg
import pytest
from psycopg.rows import dict_row

from agent_runner import vm_size
from agent_runner.operations.extensions import OperationFailed
from agent_runner.store.migrate import migrate
from agent_runner.vm import capacity
from agent_runner.vm.lima import LimaError
from agent_runner.workvm import manager as manager_module
from agent_runner.workvm import records, service
from agent_runner.workvm.manager import WorkVms
from agent_runner.workvm.records import Pooled

from .kit import CHILD, START, TASK_B, World, session

BASE_GIB = 50
"""The disk of the work image (`images/workvm.yaml`), so of every clone base made from it."""


@pytest.fixture
def world(runner_dsn: str, tmp_path: Path) -> World:
    assert migrate(runner_dsn).status == "applied"
    created = World(dsn=runner_dsn, tmp=tmp_path)
    assert created.image is not None
    created.bases[created.image] = BASE_GIB
    return created


def on_class(world: World, vm_class: str, **changes: Any) -> None:
    world.settings = manager_module.Settings(**{**world.settings.__dict__, "vm_class": vm_class, **changes})


def disks(world: World) -> list[int]:
    with psycopg.connect(world.dsn, autocommit=True, row_factory=dict_row) as conn:
        return [int(row["disk_gib"]) for row in conn.execute("SELECT disk_gib FROM runner.workvm ORDER BY id")]


def disk_set(world: World) -> str:
    [sets] = world.sets.values()
    [found] = [item for item in sets if item.startswith(".disk=")]
    return found


@pytest.mark.parametrize(
    ("vm_class", "cpus", "cores_gib"),
    [(vm_size.M5, 1, 15), (vm_size.M5, 2, 30), (vm_size.M6, 1, 15), (vm_size.M6, 2, 30)],
)
def test_a_clone_of_fewer_cores_keeps_the_disk_of_its_base(
    world: World, vm_class: str, cpus: int, cores_gib: int
) -> None:
    on_class(world, vm_class)
    assert world.settings.sizes[cpus][2] == cores_gib < BASE_GIB  # the cores alone would shrink the base's disk

    result = world.run(lambda vms: vms.request(session(), {"cpus": cpus}))

    assert (result["created"], result["state"], result["cpus"]) == (True, "running", cpus)
    assert disk_set(world) == f'.disk="{BASE_GIB}GiB"'
    assert result["disk_gib"] == BASE_GIB
    assert disks(world) == [BASE_GIB]  # the row books the disk the VM really holds
    [logged] = [line for line in world.logs if line.startswith("runner.workvm clone_disk")]
    assert f"booked_gib={cores_gib} base_gib={BASE_GIB}" in logged  # the safety net: the base was not known before


@pytest.mark.parametrize(("vm_class", "cpus", "cores_gib"), [(vm_size.M5, 8, 120), (vm_size.M6, 4, 60)])
def test_a_clone_of_more_cores_grows_the_disk(world: World, vm_class: str, cpus: int, cores_gib: int) -> None:
    on_class(world, vm_class)
    result = world.run(lambda vms: vms.request(session(), {"cpus": cpus}))
    assert disk_set(world) == f'.disk="{cores_gib}GiB"'
    assert result["disk_gib"] == cores_gib
    assert disks(world) == [cores_gib]
    assert not any(line.startswith("runner.workvm clone_disk") for line in world.logs)


def test_the_disk_booking_counts_the_disk_of_the_base(world: World) -> None:
    on_class(world, vm_size.M6)

    async def body(vms: WorkVms) -> int:
        await vms.request(session(), {"cpus": 1})
        return await records.disk_in_use(vms.deps.db, 0)

    assert world.run(body) == BASE_GIB  # not the 15 GiB of one core


def test_a_base_lima_does_not_know_leaves_the_disk_of_the_cores(world: World) -> None:
    world.bases.clear()
    on_class(world, vm_size.M6)
    result = world.run(lambda vms: vms.request(session(), {"cpus": 1}))
    assert disk_set(world) == '.disk="15GiB"'
    assert result["disk_gib"] == 15


def test_a_pool_entry_keeps_the_disk_of_a_larger_base(world: World) -> None:
    """Review 1 of #1858: a base larger than the known one (an older base whose replacement failed) gives the pool
    entry 70 GiB. The entry records the 70 GiB its clone got, the next pass keeps it (not cloned again and again), and
    its assignment books 70 GiB - never the 60 GiB of the pool's 4 cores."""
    on_class(world, vm_size.M6, pool_size=1)
    assert world.image is not None
    world.bases[world.image] = 70  # more than the 60 GiB of the pool's 4 cores; the known base is not raised

    async def body(vms: WorkVms) -> tuple[Any, ...]:
        started = await vms.pool_pass()
        [entry] = await records.pool(vms.deps.db)
        again = await vms.pool_pass()
        kept = [found.lima_name for found in await records.pool(vms.deps.db)]
        assigned = await vms.request(session(), {"cpus": 4})
        return started, entry, again, kept, assigned

    started, entry, again, kept, assigned = world.run(body)
    assert disk_set(world) == '.disk="70GiB"'
    assert (started, entry.disk_gib, again, kept) == (1, 70, 0, [entry.lima_name])
    assert (assigned["disk_gib"], disks(world)) == (70, [70])


def test_the_disk_of_a_known_base_is_booked_before_the_clone(world: World) -> None:
    """Review 1 of #1304: the row and the disk checks hold the base's disk from the start, so `_clone_disk` finds
    nothing to correct."""
    on_class(world, vm_size.M6)
    assert world.image is not None
    world.known_bases[world.image] = BASE_GIB
    result = world.run(lambda vms: vms.request(session(), {"cpus": 1}))
    assert (result["disk_gib"], disks(world), disk_set(world)) == (BASE_GIB, [BASE_GIB], f'.disk="{BASE_GIB}GiB"')
    assert not any(line.startswith("runner.workvm clone_disk") for line in world.logs)


def test_the_disk_check_reserves_the_disk_of_the_base(world: World) -> None:
    """Review 1 of #1304: two 1-core VMs of 15 GiB fit a quota of 60 GiB, two clones of a 50 GiB base do not."""
    on_class(world, vm_size.M6, slots=3, disk_quota_gib=60, queue_seconds=2)
    assert world.image is not None
    world.known_bases[world.image] = BASE_GIB
    assert world.run(lambda vms: vms.request(session(), {"cpus": 1}))["created"] is True
    with pytest.raises(OperationFailed) as caught:  # 50 + 50 > 60: it waits for the disk and times out
        world.run(lambda vms: vms.request(session(CHILD, task_id=TASK_B), {"cpus": 1}))
    assert caught.value.code == "timeout"
    assert disks(world) == [BASE_GIB]


def test_can_start_counts_the_disk_of_the_base(world: World) -> None:
    on_class(world, vm_size.M6, disk_quota_gib=40)
    assert world.run(lambda vms: vms.can_start(1)) is True  # 15 GiB of one core
    assert world.image is not None
    world.known_bases[world.image] = BASE_GIB
    assert world.run(lambda vms: vms.can_start(1)) is False  # the clone would hold 50 GiB


def test_the_disk_check_counts_a_pool_entry_with_the_disk_of_its_base(world: World) -> None:
    """Review 2 of #1304: a pool entry cloned from a 70 GiB base holds 70 GiB, not the 60 GiB of its 4 cores. With one
    entry and a quota of 135 GiB a 1-core clone of that base (70 GiB) does not fit: 70 + 70 > 135 (60 + 70 would)."""
    on_class(world, vm_size.M6, disk_quota_gib=135)
    assert world.image is not None
    image = world.image
    world.known_bases[image] = 70

    async def body(vms: WorkVms) -> bool:
        await records.pool_add(vms.deps.db, Pooled("wp-t-pool", 0, image, 8192, "ready", START))
        return await vms.can_start(1)

    assert world.run(body) is False
    world.known_bases[image] = 60  # a base no larger than the pool's cores: 60 + 60 fits

    async def again(vms: WorkVms) -> bool:
        return await vms.can_start(1)

    assert world.run(again) is True


def test_the_room_of_the_device_counts_a_pool_entry_with_the_disk_of_its_base(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Review of #1304 (ADR-1085 D3, no quota): with a 70 GiB base the pool entry holds 70 GiB and a 1-core clone
    needs 70 GiB; a volume of 40 (reserve) + 70 + 69 GiB leaves 69 GiB, so the clone does not fit - counted with the
    60 GiB of the pool's cores it would. The report of the slots counts the same disk."""
    on_class(world, vm_size.M6)
    assert world.image is not None
    image = world.image
    world.known_bases[image] = 70
    monkeypatch.setattr(service, "disk_total_gib", lambda _home: capacity.HOST_DISK_RESERVE_GIB + 70 + 69)

    async def body(vms: WorkVms) -> tuple[bool, int, int]:
        vms.deps.disk_room_gib = service.disk_room_of(vm_size.M6, vms.deps.db, lambda: "/home")
        await records.pool_add(vms.deps.db, Pooled("wp-t-pool", 0, image, 8192, "ready", START))
        fits = await vms.can_start(1)
        return fits, vms.pool_gib, (await vms.slot_state()).disk_used_gib

    assert world.run(body) == (False, 70, 70)


def test_a_pool_entry_assigned_books_the_disk_of_the_base(world: World) -> None:
    on_class(world, vm_size.M6, pool_size=1)
    assert world.image is not None
    world.bases[world.image] = world.known_bases[world.image] = 70  # more than the 60 GiB of the pool's 4 cores

    async def body(vms: WorkVms) -> dict[str, Any]:
        assert await vms.pool_pass() == 1
        return await vms.request(session(), {"cpus": 4})

    result = world.run(body)
    assert (result["disk_gib"], disks(world), disk_set(world)) == (70, [70], '.disk="70GiB"')


def test_a_base_lima_cannot_look_up_leaves_the_booked_disk(world: World) -> None:
    """`_clone_disk`: a failed lookup of the base (`LimaError`) leaves the disk booked for the clone."""
    on_class(world, vm_size.M6)
    world.bases.clear()
    assert world.image is not None
    world.get_fails.add(world.image)
    result = world.run(lambda vms: vms.request(session(), {"cpus": 1}))
    assert (result["disk_gib"], disks(world), disk_set(world)) == (15, [15], '.disk="15GiB"')
    assert not any(line.startswith("runner.workvm clone_disk") for line in world.logs)


def test_the_fake_lima_refuses_to_shrink_as_lima_does(world: World) -> None:
    """The double of the tests above: without `_clone_disk` the clone fails as in production."""
    on_class(world, vm_size.M5)
    lima = world.deps(None).lima_for(0)
    assert world.image is not None
    with pytest.raises(LimaError) as caught:
        lima.clone(world.image, "wp-t-x", sets=['.disk="25GiB"'])
    assert "shrinking the disk (50GiB --> 25GiB) is not supported" in caught.value.detail


def test_a_pool_entry_from_before_the_upgrade_is_never_assigned_and_is_replaced(world: World) -> None:
    """15 GiB per vCPU (2026-12-19), the first refill after an upgrade with the image unchanged: an entry the former
    runner made records no disk - its clone may hold a disk of another table or base. A request of the pool's cores
    before the refill never takes it (it is cloned cold with its real disk), the pool pass replaces it, and the new
    entry is assigned with exactly the disk its clone got; no assigned VM is touched."""
    on_class(world, vm_size.M6, pool_size=1)
    assert world.image is not None
    image = world.image
    world.bases[image] = world.known_bases[image] = 15

    async def body(vms: WorkVms) -> tuple[Any, ...]:
        await records.pool_add(vms.deps.db, Pooled("wp-t-legacy", 7, image, 8192, "ready", START))
        first = await vms.request(session(), {"cpus": 4})
        kept = [entry.lima_name for entry in await records.pool(vms.deps.db)]
        assert await vms.pool_pass() == 1  # the legacy entry goes, a new one is made
        [fresh] = await records.pool(vms.deps.db)
        second = await vms.request(session(CHILD, task_id=TASK_B), {"cpus": 4})
        return first, kept, fresh, second, await records.get(vms.deps.db, first["workvm_id"])

    first, kept, fresh, second, row = world.run(body)
    assert kept == ["wp-t-legacy"]  # not taken by the request before the refill
    assert row is not None
    assert (first["disk_gib"], row.disk_gib, row.lima_name != "wp-t-legacy") == (60, 60, True)
    assert fresh.disk_gib == 60
    assert second["disk_gib"] == 60
