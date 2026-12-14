"""A new work VM never takes a slot whose local SSH port is still taken (2026-12-14: from about 11 UTC half of the
starts on the platform device failed with `listen tcp 127.0.0.1:47237: bind: address already in use` - the lowest free
slot was given again while the previous instance of it still held its fixed port `ssh_port_base + slot`)."""

from __future__ import annotations

import dataclasses
import socket
from pathlib import Path
from typing import Any

import pytest

from agent_runner.github import snapshot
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
        await vms.request(of(TASK), {})
        first = await records.for_scope(vms.deps.db, task_id=TASK, session_id=None)
        taken.clear()  # the old instance has exited: its slot is given again
        await vms.request(of(TASK_B), {})
        second = await records.for_scope(vms.deps.db, task_id=TASK_B, session_id=None)
        assert first is not None
        assert second is not None
        return [first.slot, second.slot]

    assert world.run(body) == [1, 0]
    busy = [line for line in world.logs if line.startswith("runner.workvm slot_port_busy")]
    assert busy == [f"runner.workvm slot_port_busy slot=0 port={base}"]


def test_the_port_probe_sees_a_listener_and_its_end() -> None:
    """`port_free` is False while a process listens on the port and True once it closed it."""
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as listener:
        listener.bind(("127.0.0.1", 0))
        listener.listen()
        port = listener.getsockname()[1]
        assert manager.port_free(port) is False
    assert manager.port_free(port) is True
