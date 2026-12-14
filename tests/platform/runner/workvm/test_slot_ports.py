"""A new work VM never takes, and a stopped VM never resumes in, a slot whose local SSH port is still taken (2026-12-14:
from about 11 UTC half of the starts on the platform device failed with `listen tcp 127.0.0.1:<port>: bind: address
already in use` - a slot was given while its fixed port `ssh_port_base + slot` was still bound, by an instance that was
still exiting or one the runner no longer tracks)."""

from __future__ import annotations

import dataclasses
import socket
from pathlib import Path
from typing import Any

import pytest

from agent_runner.github import snapshot
from agent_runner.operations.extensions import OperationFailed
from agent_runner.store.migrate import migrate
from agent_runner.workvm import manager, records
from agent_runner.workvm.manager import WorkVms

from .kit import TASK, TASK_B, World, session


@pytest.fixture
def world(runner_dsn: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> World:
    assert migrate(runner_dsn).status == "applied"
    created = World(dsn=runner_dsn, tmp=tmp_path)
    created.settings = dataclasses.replace(created.settings, slots=3, queue_seconds=10)

    async def guest_for(env: Any, local: Any) -> Any:
        return created.guest()

    monkeypatch.setattr(snapshot, "guest_for", guest_for)
    return created


def of(task_id: str) -> Any:
    return session("0193000b" + task_id[8:], task_id=task_id)


def test_a_new_vm_skips_the_slot_whose_port_is_still_taken(world: World) -> None:
    """Slot 0 is free in the store, but its port is still bound (the previous instance still exits): the new VM takes
    slot 1, and the busy port is logged once. Red before: the VM took slot 0, and its start failed on the port."""
    base = world.settings.ssh_port_base
    taken = {base}

    async def body(vms: WorkVms) -> list[Any]:
        vms.deps.port_free = lambda port: port not in taken
        async with vms.slot_lock:  # two looks while the port is taken: one line
            assert await vms._free_slot() == 1
            assert await vms._free_slot() == 1
        await vms.request(of(TASK), {"cpus": 4})
        first = await records.for_scope(vms.deps.db, task_id=TASK, session_id=None)
        taken.clear()  # the old instance has exited: its slot is given again
        await vms.request(of(TASK_B), {"cpus": 4})
        second = await records.for_scope(vms.deps.db, task_id=TASK_B, session_id=None)
        assert first is not None
        assert second is not None
        return [first.slot, second.slot]

    assert world.run(body) == [1, 0]
    busy = [line for line in world.logs if line.startswith("runner.workvm slot_port_busy")]
    assert busy == [f"runner.workvm slot_port_busy slot=0 port={base}"]


def test_a_stopped_vm_resumes_in_its_slot_only_once_the_port_is_free(world: World) -> None:
    """A stopped VM starts again only in its own slot; while that slot's port is still taken (the instance that gave
    way there may still exit), its resume waits instead of failing on the port, and it starts once the port is free.
    Red before: the resume started at once with the port taken."""
    world.settings = dataclasses.replace(world.settings, queue_seconds=4)
    base = world.settings.ssh_port_base
    taken: set[int] = set()

    async def body(vms: WorkVms) -> list[Any]:
        vms.deps.port_free = lambda port: port not in taken
        await vms.request(of(TASK), {"cpus": 4})
        stopped = await records.for_scope(vms.deps.db, task_id=TASK, session_id=None)
        assert stopped is not None
        await vms.stop(stopped, reason="idle")
        taken.add(base + stopped.slot)
        with pytest.raises(OperationFailed) as late:
            await vms.request(of(TASK), {"cpus": 4})
        waiting = await records.for_scope(vms.deps.db, task_id=TASK, session_id=None)
        taken.clear()
        await vms.request(of(TASK), {"cpus": 4})
        resumed = await records.for_scope(vms.deps.db, task_id=TASK, session_id=None)
        assert waiting is not None
        assert resumed is not None
        return [late.value.code, waiting.state, resumed.state, resumed.id == stopped.id, resumed.slot == stopped.slot]

    assert world.run(body) == ["timeout", "stopped", "running", True, True]
    assert any(line.startswith("runner.workvm slot_port_busy slot=") for line in world.logs)


def test_the_port_probe_sees_a_listener_and_its_end() -> None:
    """`port_free` is False while a process listens on the port and True once it closed it."""
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as listener:
        listener.bind(("127.0.0.1", 0))
        listener.listen()
        port = listener.getsockname()[1]
        assert manager.port_free(port) is False
    assert manager.port_free(port) is True
