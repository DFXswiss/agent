"""The work VMs' disk figures of the heartbeat and the hub's final answer `impossible` (contracts/changes/WORK-DISK.md).

The runner only measures and reports (rule E-76): the room a new work VM may still be promised, the disk of the ready
pool entries a start gives back, and the most one work VM can ever get; the hub judges them. When the hub answers a
start `impossible`, the start ends at once with the hub's message and is not asked again by the runner.
"""

from __future__ import annotations

import asyncio
import dataclasses
from collections.abc import Mapping
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from agent_runner import registry, vm_size
from agent_runner.operations.extensions import OperationFailed
from agent_runner.store.migrate import migrate
from agent_runner.vm import capacity, tasks
from agent_runner.workvm import capacity as workvm_capacity
from agent_runner.workvm import manager as manager_module
from agent_runner.workvm import records, service
from agent_runner.workvm.manager import WorkVms
from agent_runner.workvm.records import Pooled

from .kit import START, World

GIB = 1024


@pytest.fixture
def world(runner_dsn: str, tmp_path: Path) -> World:
    assert migrate(runner_dsn).status == "applied"
    return World(dsn=runner_dsn, tmp=tmp_path)


def figures(world: World, room: int | None, most: int | None, *, ready: int = 0, **settings: Any) -> dict[str, int]:
    world.settings = manager_module.Settings(**{**world.settings.__dict__, **settings})

    async def disk_room(_pool_gib: int) -> int | None:
        return room

    async def disk_max() -> int | None:
        return most

    async def body(vms: WorkVms) -> dict[str, int]:
        vms.deps = dataclasses.replace(vms.deps, disk_room_gib=disk_room, disk_max_gib=disk_max)
        for index in range(ready):
            await records.pool_add(vms.deps.db, Pooled(f"wp-t-{index}", index, "img", 8192, "ready", START))
        await records.pool_add(vms.deps.db, Pooled("wp-t-boot", 9, "img", 8192, "starting", START))
        return await vms.disk_figures()

    return world.run(body)


def test_the_figures_of_a_device_of_the_class_sold(world: World) -> None:
    """dfx26001: no quota, 188 GiB to promise less the agent VM and the agent pool: 68 GiB room, 188 GiB at most; one
    ready work VM pool entry (the pool's 4 cores, 60 GiB) is given back by a start, one that boots is not."""
    found = figures(world, 68, 188, ready=1, vm_class=vm_size.M6)
    assert found == {
        "workvm_disk_room_mib": 68 * GIB,
        "workvm_disk_reclaim_mib": 60 * GIB,
        "workvm_disk_max_mib": 188 * GIB,
    }


def test_a_quota_bounds_the_room_and_the_most(world: World) -> None:
    """A new mini with a work VM quota of 100 GiB: the quota less what the work VMs and the pool hold bounds the room,
    and no VM ever gets more than the quota."""
    found = figures(world, 150, 188, ready=1, vm_class=vm_size.M6, disk_quota_gib=100)
    # the two pool entries hold 2 x 60 GiB of the quota: nothing left, never below 0
    assert found == {
        "workvm_disk_room_mib": 0,
        "workvm_disk_reclaim_mib": 60 * GIB,
        "workvm_disk_max_mib": 100 * GIB,
    }


@pytest.mark.parametrize(("room", "most"), [(None, 188), (68, None)])
def test_an_unknown_volume_reports_nothing(world: World, room: int | None, most: int | None) -> None:
    assert figures(world, room, most, vm_class=vm_size.M6) == {}


def test_a_device_not_held_to_the_sum_reports_nothing(world: World) -> None:
    """An M5 Studio is handed out several times over: no figure, so the hub leaves its disk to its own check."""
    assert figures(world, 68, 188, vm_class=vm_size.M5) == {}


def test_the_most_one_vm_gets(monkeypatch: pytest.MonkeyPatch) -> None:
    sizes = iter([228, None])
    monkeypatch.setattr(service, "disk_total_gib", lambda _home: next(sizes))

    async def read(vm_class: str) -> int | None:
        return await service.disk_max_of(vm_class, lambda: "/home")()

    async def unknown() -> int | None:
        return await manager_module._no_disk_max()  # the default of `Deps.disk_max_gib`

    assert asyncio.run(read(vm_size.M6)) == 228 - capacity.HOST_DISK_RESERVE_GIB
    assert asyncio.run(read(vm_size.M6)) is None
    assert asyncio.run(read(vm_size.M5)) is None
    assert asyncio.run(unknown()) is None


def test_the_area_reports_its_figures_through_the_registry(monkeypatch: pytest.MonkeyPatch) -> None:
    """`workvm.capacity.FIGURES` is found by the registry and merged by the VM area into the heartbeat."""
    assert workvm_capacity.FIGURES in registry.capacity_figures()
    context = SimpleNamespace()
    assert asyncio.run(workvm_capacity.figures(context)) == {}  # no work VMs in this process yet

    class Vms:
        async def disk_figures(self) -> dict[str, int]:
            return {"workvm_disk_room_mib": 1}

    monkeypatch.setattr(workvm_capacity, "existing", lambda _context: Vms())
    assert asyncio.run(workvm_capacity.figures(context)) == {"workvm_disk_room_mib": 1}

    async def first(_context: Any) -> dict[str, int]:
        return {"a": 1, "b": 1}

    async def second(_context: Any) -> dict[str, int]:
        return {"b": 2}

    assert asyncio.run(tasks.figures_of(context, [first, second])()) == {"a": 1, "b": 2}


def test_a_registry_figure_that_is_not_callable_is_refused(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(workvm_capacity, "FIGURES", 1)
    with pytest.raises(Exception, match="registry_invalid"):
        registry.capacity_figures()


def link(answer: dict[str, Any]) -> service.HubLink:
    class Link(service.HubLink):
        async def post(self, target: str, body: Mapping[str, Any]) -> Mapping[str, Any]:
            del target, body
            return answer

    return Link(SimpleNamespace())


def test_the_hubs_impossible_ends_the_start_with_its_message() -> None:
    message = "A work VM of 8 cores needs 120 GiB of disk, which no device this session may use can ever hold."
    with pytest.raises(OperationFailed) as caught:
        asyncio.run(link({"state": "impossible", "reason": "disk", "message": message}).start_request({}))
    assert (caught.value.code, caught.value.retryable, caught.value.message) == ("workvm_unavailable", False, message)
    with pytest.raises(OperationFailed) as bare:
        asyncio.run(link({"state": "impossible"}).start_request({}))
    assert bare.value.message == service.IMPOSSIBLE_TEXT
    assert asyncio.run(link({"state": "waiting"}).start_request({})) == "waiting"
