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
from agent_runner.store.migrate import migrate
from agent_runner.vm.lima import LimaError
from agent_runner.workvm import manager as manager_module
from agent_runner.workvm import records
from agent_runner.workvm.manager import WorkVms

from .kit import World, session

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
    [(vm_size.M5, 1, 25), (vm_size.M5, 2, 25), (vm_size.M6, 1, 15), (vm_size.M6, 2, 30)],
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
    assert f"cores_gib={cores_gib} base_gib={BASE_GIB}" in logged


@pytest.mark.parametrize(("vm_class", "cpus", "cores_gib"), [(vm_size.M5, 8, 100), (vm_size.M6, 4, 60)])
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
    on_class(world, vm_size.M6, pool_size=1)
    assert world.image is not None
    world.bases[world.image] = 70  # more than the 60 GiB of the pool's 4 cores

    assert world.run(lambda vms: vms.pool_pass()) == 1
    assert disk_set(world) == '.disk="70GiB"'
    assert disks(world) == []  # a pool entry has no row before it is assigned


def test_the_fake_lima_refuses_to_shrink_as_lima_does(world: World) -> None:
    """The double of the tests above: without `_clone_disk` the clone fails as in production."""
    on_class(world, vm_size.M5)
    lima = world.deps(None).lima_for(0)
    assert world.image is not None
    with pytest.raises(LimaError) as caught:
        lima.clone(world.image, "wp-t-x", sets=['.disk="25GiB"'])
    assert "shrinking the disk (50GiB --> 25GiB) is not supported" in caught.value.detail
