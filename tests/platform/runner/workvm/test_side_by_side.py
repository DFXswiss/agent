"""HOT-42: the work VMs of a peak boot side by side - the start queue holds no request behind one that already got its
VM."""

from __future__ import annotations

import asyncio
from pathlib import Path
from typing import Any

import pytest

from agent_runner.github import snapshot
from agent_runner.store.migrate import migrate
from agent_runner.workvm.manager import WorkVms

from .kit import TASK, TASK_B, World, session


@pytest.fixture
def world(runner_dsn: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> World:
    assert migrate(runner_dsn).status == "applied"
    created = World(dsn=runner_dsn, tmp=tmp_path)

    async def guest_for(env: Any, local: Any) -> Any:
        return created.guest()

    monkeypatch.setattr(snapshot, "guest_for", guest_for)
    return created


def test_work_vms_of_a_peak_boot_side_by_side(world: World) -> None:
    """1 December: new work VMs waited 5-6 minutes in the start queue (`queue_ms=329112`) with 310 GiB free - every
    request waited until the VM before it had booted. Now a request that got its VM no longer holds the ones behind it:
    the VMs of two tasks (the kit's two slots) are cloned at the same time (red before: one at a time)."""
    opened = asyncio.Event()
    inside: list[int] = []

    async def base_for(_slot: int, image: str) -> str:
        inside.append(len(inside))
        await opened.wait()
        return image

    async def poll(_seconds: float) -> None:
        await asyncio.sleep(0.01)

    async def body(vms: WorkVms) -> list[Any]:
        vms.deps.base_for = base_for
        vms.deps.sleep = poll
        sessions = [
            session(f"0193000a-0000-7000-8000-0000000000d{n}", task_id=task) for n, task in enumerate([TASK, TASK_B])
        ]
        requests = [asyncio.ensure_future(vms.request(found, {"cpus": 4})) for found in sessions]
        for _ in range(300):  # 3 s: the boots wait at the clone, the queue does not
            if len(inside) == 2:
                break
            await asyncio.sleep(0.01)
        at_once = len(inside)
        opened.set()
        done = await asyncio.gather(*requests)
        return [at_once, [found["state"] for found in done]]

    at_once, done = world.run(body)
    assert at_once == 2
    assert done == ["running"] * 2
