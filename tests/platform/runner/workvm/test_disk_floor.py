"""A work VM's disk is never set below the disk of the base it is cloned from (2026-12-15: since the sizes follow the
cores, 1 and 2 cores have 25 GiB on M5 while the work image is built with 50 GiB; Lima cannot shrink a disk, so every
such start failed within seconds while 4 and 8 cores started). The fake Lima refuses a clone that shrinks its base's
disk, as Lima does."""

from __future__ import annotations

import dataclasses
from pathlib import Path
from typing import Any

import pytest

from agent_runner.github import snapshot
from agent_runner.store.migrate import migrate
from agent_runner.workvm import records
from agent_runner.workvm.manager import WorkVms

from .kit import TASK, TASK_B, World, session

GIB = 1024**3


@pytest.fixture
def world(runner_dsn: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> World:
    assert migrate(runner_dsn).status == "applied"
    created = World(dsn=runner_dsn, tmp=tmp_path)
    created.settings = dataclasses.replace(created.settings, slots=3, queue_seconds=10)
    assert created.image is not None
    created.instances[created.image] = "Stopped"  # the slot's base of the work image (`base_for` names the image)
    created.disks[created.image] = 50 * GIB  # `images/workvm.yaml`: disk 50GiB

    async def guest_for(env: Any, local: Any) -> Any:
        return created.guest()

    monkeypatch.setattr(snapshot, "guest_for", guest_for)
    return created


def of(task_id: str) -> Any:
    return session("0193000b" + task_id[8:], task_id=task_id)


def disk_of(world: World, lima_name: str) -> str:
    return next(item for item in world.sets[lima_name] if item.startswith(".disk="))


def test_a_vm_smaller_than_its_image_starts_and_a_larger_one_keeps_its_disk(world: World) -> None:
    """2 cores (a disk below 50 GiB in every class) start with the base's 50 GiB; 8 cores keep their larger disk. Red
    before: the 2-core start failed (`upstream_error`) - the clone set the size's own disk, which Lima cannot shrink to."""

    async def body(vms: WorkVms) -> list[Any]:
        small = await vms.request(of(TASK), {"cpus": 2})
        large = await vms.request(of(TASK_B), {"cpus": 8})
        found = [await records.for_scope(vms.deps.db, task_id=task, session_id=None) for task in (TASK, TASK_B)]
        assert all(row is not None for row in found)
        return [small["created"], large["created"], *(disk_of(world, row.lima_name) for row in found if row)]

    created_small, created_large, small_disk, large_disk = world.run(body)
    assert (created_small, created_large) == (True, True)
    assert small_disk == '.disk="50GiB"'
    assert int(large_disk.split('"')[1].removesuffix("GiB")) > 50
