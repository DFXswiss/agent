"""U-RUN-vm retire hooks (`vm.extensions`, KOR-33 review no. 2): before a running VM is stopped or deleted the
hooks run (bounded in time, failures logged), and a stopped VM a hook still needs is kept instead of replaced by a
clone of a newer golden."""

from __future__ import annotations

import asyncio
import dataclasses
from collections.abc import Callable
from types import SimpleNamespace
from typing import Any

import pytest

from agent_runner.errors import RunnerError
from agent_runner.vm.extensions import Retire, RetireHook, retire_hooks
from agent_runner.vm.lifecycle import VmManager
from agent_runner.vm.records import VmRow
from agent_runner.vm.room import Room

from .guests import ORG, WG_A, Harness
from .test_lifecycle import settings, stop_vm_of


class Hooks:
    """A recording hook: `flush` notes the VM and its state at that moment, `pending` answers `keep`."""

    def __init__(self, harness: Harness, *, keep: bool = False) -> None:
        self.harness = harness
        self.keep = keep
        self.flushed: list[tuple[str, str]] = []
        self.asked: list[str] = []

    async def flush(self, context: Any, row: VmRow) -> None:
        assert context == "ctx"
        state = self.harness.sql("SELECT state FROM runner.vm WHERE id = %s", (row.id,))[0]["state"]
        self.flushed.append((row.id, state))

    async def pending(self, context: Any, row: VmRow) -> bool:
        self.asked.append(row.id)
        return self.keep

    def retire(self, **changes: Any) -> Retire:
        hook = RetireHook("test.hook", self.flush, self.pending)
        return Retire("ctx", [hook], **changes)


def test_stop_and_delete_run_the_hooks_while_the_vm_still_runs(harness: Harness) -> None:
    harness.add_golden()
    harness.settings = settings(pool_size=0)
    hooks = Hooks(harness)

    async def body(manager: VmManager) -> Any:
        manager.retire = hooks.retire()
        row = await manager.ensure_vm(ORG, WG_A)
        stopped = await manager.stop_vm(row.id)
        again = await manager.ensure_vm(ORG, WG_A)
        deleted = await manager.delete_workgroup(WG_A)
        return row, stopped, again, deleted

    row, stopped, again, deleted = harness.run(body)
    assert stopped is not None
    assert stopped.state == "stopped"
    # every VM of the workgroup (ADR-075: there may be several) is deleted
    assert [item.state for item in deleted] == ["deleted"]
    # each time before the VM changed: the export still reaches a running guest
    assert hooks.flushed == [(row.id, "running"), (again.id, "running")]


def test_deleting_a_stopped_vm_runs_no_hook(harness: Harness) -> None:
    harness.add_golden()
    harness.settings = settings(pool_size=0)
    stop_vm_of(harness)
    hooks = Hooks(harness)

    async def body(manager: VmManager) -> Any:
        manager.retire = hooks.retire()
        return await manager.delete_workgroup(WG_A)

    assert [item.state for item in harness.run(body)] == ["deleted"]
    assert hooks.flushed == []


def test_a_stopped_vm_a_hook_needs_is_kept_instead_of_replaced(harness: Harness) -> None:
    """A stopped VM of an older golden that a retire hook still needs is not replaced; a new task does not restart it
    either but gets a VM of the newest golden (ADR-075 addendum 8). Once nothing is due, the next start replaces it."""
    harness.add_golden()
    harness.settings = settings(pool_size=0)
    stopped = stop_vm_of(harness)
    harness.sql("UPDATE runner.golden SET state = 'retired'")
    harness.add_golden("g2", minute=5)
    keeping = Hooks(harness, keep=True)

    async def kept(manager: VmManager) -> Any:
        manager.retire = keeping.retire()
        return await manager.ensure_vm(ORG, WG_A)

    row = harness.run(kept)
    assert (row.id != stopped.id, row.golden_version) == (True, "g2")
    assert keeping.asked == [stopped.id]
    assert {item["id"]: item["state"] for item in harness.live()} == {stopped.id: "stopped", row.id: "running"}
    # nothing due any more: the next start replaces it (the VM of the new task has no room left)
    releasing = Hooks(harness)

    async def full(_row: Any) -> Room:
        return Room(False, 3072, 430, 1.075)

    async def replaced(manager: VmManager) -> Any:
        manager.retire = releasing.retire()
        manager.env.session_room = full
        return await manager.ensure_vm(ORG, WG_A)

    fresh = harness.run(replaced)
    assert fresh.id not in (stopped.id, row.id)
    assert fresh.golden_version == "g2"
    assert stopped.id not in {item["id"] for item in harness.live()}


def test_failing_and_slow_hooks_never_block_the_vm(harness: Harness) -> None:
    harness.add_golden()
    harness.settings = settings(pool_size=0)
    logs: list[tuple[str, dict[str, Any]]] = []

    async def boom(_context: Any, _row: VmRow) -> None:
        raise RuntimeError("boom")

    async def slow(_context: Any, _row: VmRow) -> None:
        await asyncio.sleep(30)

    async def broken_pending(_context: Any, _row: VmRow) -> bool:
        raise RuntimeError("boom")

    async def body(manager: VmManager) -> Any:
        hooks = [RetireHook("a.boom", boom, broken_pending), RetireHook("b.slow", slow, broken_pending)]
        manager.retire = Retire("ctx", hooks, lambda name, fields: logs.append((name, fields)), wait_s=0.05)
        row = await manager.ensure_vm(ORG, WG_A)
        stopped = await manager.stop_vm(row.id)
        assert stopped is not None
        return row, await manager.retire.pending(stopped)

    row, pending = harness.run(body)
    assert pending is False
    names = [name for name, _ in logs]
    assert ("vm.retire_failed", {"vm_id": row.id, "hook": "a.boom", "error": "RuntimeError"}) in logs
    assert ("vm.retire_timeout", {"vm_id": row.id, "hooks": 1}) in logs
    assert names.count("vm.retire_failed") == 3  # the flush, then both pending answers


def test_without_hooks_nothing_runs() -> None:
    async def body() -> bool:
        retire = Retire()
        await retire.flush(None)  # type: ignore[arg-type]
        return await retire.pending(None)  # type: ignore[arg-type]

    assert asyncio.run(body()) is False
    assert "contexts.checkpoint" in [hook.name for hook in retire_hooks()]

    async def failing(_context: Any, _row: Any) -> bool:
        raise RuntimeError("boom")

    async def no_flush(_context: Any, _row: Any) -> None:
        return None

    quiet = Retire("ctx", [RetireHook("a.hook", no_flush, failing)])  # the default log drops the line
    assert asyncio.run(quiet.pending(SimpleNamespace(id="vm"))) is False  # type: ignore[arg-type]


def test_a_binding_hold_holds_whatever_another_hook_answers() -> None:
    """ADR-320 section 4: a hook with `binds` holds a session that another hook vouches for, before or after it."""

    async def no_flush(_context: Any, _row: Any) -> None:
        return None

    async def keeps(_context: Any, _row: Any) -> bool:
        return False

    async def vouch(_context: Any, _row: Any, session_ids: list[str]) -> dict[str, str | None]:
        return dict.fromkeys(session_ids)

    async def other(_context: Any, _row: Any, session_ids: list[str]) -> dict[str, str | None]:
        return dict.fromkeys(session_ids, "checkpoint_due")

    async def hold(_context: Any, _row: Any, _session_ids: list[str]) -> dict[str, str | None]:
        return {"s1": "checkpoint_missing", "s2": None}

    hooks = [
        RetireHook("a.vouch", no_flush, keeps, vouch),
        RetireHook("b.hold", no_flush, keeps, hold, binds=True),
        RetireHook("c.vouch", no_flush, keeps, vouch),
        RetireHook("d.other", no_flush, keeps, other),
    ]
    row: Any = SimpleNamespace(id="vm")
    found = asyncio.run(Retire("ctx", hooks).checkpoints(row, ["s1", "s2", "s3"]))
    assert found == {"s1": "checkpoint_missing", "s2": None, "s3": None}
    # without `binds` the same answer is only the first reason named, and a vouch wins
    loose = [hooks[0], dataclasses.replace(hooks[1], binds=False)]
    found = asyncio.run(Retire("ctx", loose).checkpoints(row, ["s1", "s2"]))
    assert found == {"s1": None, "s2": None}


GOOD = (
    "from agent_runner.vm.extensions import RetireHook\n"
    "async def flush(context, row):\n    return None\n"
    "async def pending(context, row):\n    return False\n"
)


@pytest.mark.parametrize(
    ("files", "code"),
    [
        ({"a/vm_retire.py": "RETIRE_HOOKS = 'x'\n"}, "registry_invalid"),
        ({"a/vm_retire.py": "RETIRE_HOOKS = [1]\n"}, "registry_invalid"),
        ({"a/vm_retire.py": GOOD + "RETIRE_HOOKS = [RetireHook('Bad Name', flush, pending)]\n"}, "registry_invalid"),
        ({"a/vm_retire.py": GOOD + "RETIRE_HOOKS = [RetireHook('x', 1, pending)]\n"}, "registry_invalid"),
        ({"a/vm_retire.py": GOOD + "RETIRE_HOOKS = [RetireHook('x', flush, 1)]\n"}, "registry_invalid"),
        ({"a/vm_retire.py": GOOD + "RETIRE_HOOKS = [RetireHook('x', flush, pending, binds=1)]\n"}, "registry_invalid"),
        (
            {"a/vm_retire.py": GOOD + "RETIRE_HOOKS = [RetireHook('x', flush, pending)] * 2\n"},
            "registry_duplicate",
        ),
    ],
)
def test_invalid_registrations(area_package: Callable[[dict[str, str]], str], files: dict[str, str], code: str) -> None:
    package = area_package(files)
    with pytest.raises(RunnerError) as caught:
        retire_hooks(package)
    assert caught.value.code == code


def test_a_valid_registration(area_package: Callable[[dict[str, str]], str]) -> None:
    package = area_package({"a/vm_retire.py": GOOD + "RETIRE_HOOKS = [RetireHook('a.hook', flush, pending)]\n"})
    assert [hook.name for hook in retire_hooks(package)] == ["a.hook"]
