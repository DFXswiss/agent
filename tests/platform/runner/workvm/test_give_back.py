"""U-RUN-workvm: the disk of a suspended session's work VM is given back (13-work-vm.md section 7): only a VM that held
nothing its session's workspace lacks when it was stopped goes, once the checkpoint is complete, and the next call after
the resume gets a new VM with the workspace; whatever is unsaved or cannot be read keeps the VM."""

from __future__ import annotations

import hashlib
from collections.abc import Callable
from datetime import timedelta
from pathlib import Path
from typing import Any

import psycopg
import pytest

from agent_runner.github import snapshot
from agent_runner.store.migrate import migrate
from agent_runner.workvm import records, sync, unsaved
from agent_runner.workvm.jobs import ShellResult
from agent_runner.workvm.manager import WorkVms
from agent_runner.workvm.records import WorkVm

from .kit import CHILD, ORG, SESSION, START, TASK, WG, World, pack_tar, session

CLEAN = ShellResult(0, b"", False)
FILES = {"a.txt": b"one", "run.sh": b"#!/bin/sh\n"}


@pytest.fixture
def world(runner_dsn: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> World:
    assert migrate(runner_dsn).status == "applied"
    created = World(dsn=runner_dsn, tmp=tmp_path)
    created.workspace, created.executable = dict(FILES), {"run.sh"}
    created.scripts["make"] = (b"done\n", "exited", 0)
    created.outside = CLEAN
    created.helper.pack = pack_tar(FILES, ["node_modules/"], ["run.sh"])

    async def guest_for(env: Any, local: Any) -> Any:
        return created.guest()

    monkeypatch.setattr(snapshot, "guest_for", guest_for)
    return created


def state(world: World, value: str, session_id: str = SESSION, *, parent: str | None = None) -> None:
    with psycopg.connect(world.dsn, autocommit=True) as conn:
        conn.execute(
            "INSERT INTO runner.session (id, task_id, org_id, wg_id, state, depth, parent_id, created_at)"
            " VALUES (%s, %s, %s, %s, %s, %s, %s, %s) ON CONFLICT (id) DO UPDATE SET state = excluded.state",
            (session_id, TASK, ORG, WG, value, 0 if parent is None else 1, parent, START),
        )


async def worked(world: World, vms: WorkVms) -> WorkVm:
    """The session's task VM after a command, its workspace mirrored into it."""
    state(world, "working")
    await vms.call(None, session(), "workvm_exec", {"cpus": 1, "command": "make"})
    [vm] = await records.live(vms.deps.db)
    return vm


async def paused(world: World, vms: WorkVms) -> None:
    state(world, "suspended")
    assert len(await vms.pause(session(), reason="session_paused", when_idle=True)) == 1


def test_the_vm_of_a_suspended_session_is_given_back_and_a_resume_gets_a_new_one(world: World) -> None:
    async def body(vms: WorkVms) -> None:
        first = await worked(world, vms)
        await paused(world, vms)
        assert await vms.give_back_pass() == [first.id]
        assert world.checkpoint_asked == [[SESSION]]
        assert world.instances == {}  # its disk is gone from the device
        assert await records.disks(vms.deps.db) == []  # and from the promise
        assert await records.delete_reason(vms.deps.db, first.id) == "session_paused"
        assert (first.id in vms.nothing_unsaved, await vms.give_back_pass()) == (False, [])

        state(world, "working")  # the resume
        applied = len(world.helper.applied)
        result = await vms.call(None, session(), "workvm_exec", {"cpus": 1, "command": "make"})
        assert (result["state"], result["exit_code"]) == ("exited", 0)
        [second] = await records.live(vms.deps.db)
        assert second.id != first.id
        assert len(world.helper.applied) == applied + 1
        assert result["synced"]["files"] == len(FILES)  # the whole workspace, not what changed since the old VM

    world.run(body)
    ended = [(e["state"], e["reason"]) for _i, kind, e in world.events if kind == "workvm.state"]
    assert ("stopped", "session_paused") in ended
    assert ("deleted", "session_paused") in ended


def test_a_vm_stopped_idle_before_its_session_was_suspended_is_given_back(world: World) -> None:
    """The usual order: the VM stands idle and stops, then the session is suspended. While the session is only idle -
    it may wait for a test run or a review - its VM stays."""

    async def body(vms: WorkVms) -> None:
        vm = await worked(world, vms)
        state(world, "idle")
        world.now += timedelta(seconds=world.settings.idle_seconds + 1)
        assert await vms.idle_pass() == [vm.id]
        assert await vms.give_back_pass() == []
        assert world.checkpoint_asked == []
        state(world, "suspended")
        assert await vms.give_back_pass() == [vm.id]

    world.run(body)


def test_without_a_complete_checkpoint_the_vm_stays_until_there_is_one(world: World) -> None:
    async def body(vms: WorkVms) -> None:
        vm = await worked(world, vms)
        await paused(world, vms)
        world.checkpointed = False
        assert await vms.give_back_pass() == []
        world.checkpointed = True
        assert await vms.give_back_pass() == [vm.id]

    world.run(body)


def _pack(files: dict[str, bytes], excluded: tuple[str, ...] = (), executable: tuple[str, ...] = ("run.sh",)) -> Any:
    def change(world: World) -> None:
        world.helper.pack = pack_tar(files, excluded, executable)

    return change


def _outside(result: ShellResult) -> Any:
    def change(world: World) -> None:
        world.outside = result

    return change


def _no_modes(world: World) -> None:
    world.helper.pack = pack_tar(FILES)


def _pack_fails(world: World) -> None:
    world.helper_fail["pack"] = ShellResult(255, b"", False)


def _no_archive(world: World) -> None:
    world.helper.pack = b"no archive"


@pytest.mark.parametrize(
    ("change", "cause"),
    [
        (_pack(FILES | {"new.txt": b"written in the VM"}), "changed_files"),
        (_pack(FILES | {"a.txt": b"edited in the VM"}), "changed_files"),
        (_pack(FILES, executable=("a.txt", "run.sh")), "changed_files"),
        (_pack({"run.sh": FILES["run.sh"]}), "deleted_files"),
        (_pack(FILES, ("clone/.git/",)), "git_directory"),
        (_outside(ShellResult(0, b"/root/report.md\n", False)), "outside_workspace"),
        (_outside(ShellResult(1, b"", False)), "unreadable"),
        (_no_modes, "unreadable"),
        (_pack_fails, "unreadable"),
        (_no_archive, "unreadable"),
    ],
)
def test_unsaved_work_keeps_the_vm_and_a_resume_starts_it_again(
    world: World, change: Callable[[World], None], cause: str
) -> None:
    async def body(vms: WorkVms) -> None:
        vm = await worked(world, vms)
        change(world)
        await paused(world, vms)
        assert await vms.give_back_pass() == []
        state(world, "working")
        await vms.call(None, session(), "workvm_exec", {"cpus": 1, "command": "make"})
        [same] = await records.live(vms.deps.db)
        assert (same.id, same.state) == (vm.id, "running")

    world.run(body)
    assert any(line.endswith(f"reason=session_paused unsaved={cause}") for line in world.logs)


def test_files_brought_back_from_the_vm_are_saved(world: World) -> None:
    """A build result the session took with `workvm_sync` `from_vm` is in its workspace, although no mirror pushed it;
    the same file changed again afterwards is unsaved."""
    out = {"report.txt": b"result"}

    async def body(vms: WorkVms) -> None:
        vm = await worked(world, vms)
        world.helper.pack = pack_tar(out, executable=[])
        await vms.call(None, session(), "workvm_sync", {"direction": "from_vm", "path": "out"})
        assert vms.brought[vm.id] == {"out/report.txt": hashlib.sha256(b"result").hexdigest()}
        _pack(FILES | {"out/report.txt": b"result, changed"})(world)
        assert await vms._unsaved(vm) == "changed_files"
        _pack(FILES | {"out/report.txt": b"result"})(world)
        await paused(world, vms)
        assert await vms.give_back_pass() == [vm.id]
        assert vms.brought == {}

    world.run(body)


def test_a_resume_forgets_that_nothing_was_unsaved(world: World) -> None:
    """What the session writes after a resume is looked for at the next stop, never taken from the look before."""

    async def body(vms: WorkVms) -> None:
        vm = await worked(world, vms)
        await paused(world, vms)
        assert vm.id in vms.nothing_unsaved
        state(world, "working")
        await vms.call(None, session(), "workvm_exec", {"cpus": 1, "command": "make"})
        assert vm.id not in vms.nothing_unsaved
        world.outside = ShellResult(0, b"/root/pr/file\n", False)
        await paused(world, vms)
        assert await vms.give_back_pass() == []

    world.run(body)


def test_a_vm_in_use_again_is_never_deleted(world: World) -> None:
    """The session came back between the look of the pass and the deletion: a call in progress, a resume in flight or a
    VM that runs again keeps it - looked at under the VM's lock."""

    async def body(vms: WorkVms) -> None:
        vm = await worked(world, vms)
        await paused(world, vms)
        [stopped] = await records.live(vms.deps.db, "stopped")
        vms.calls[vm.id] += 1
        assert await vms.delete(stopped, reason="session_paused", only_saved=True) is False
        vms.calls[vm.id] -= 1
        with vms._resuming(vm.id):
            assert await vms.delete(stopped, reason="session_paused", only_saved=True) is False
        assert await vms._resume(stopped) is not None
        assert await vms.delete(stopped, reason="session_paused", only_saved=True) is False
        [kept] = await records.live(vms.deps.db)
        assert kept.state == "running"

    world.run(body)


def test_only_suspended_sessions_of_the_task_give_the_vm_back(world: World) -> None:
    """A subagent that still works keeps the task VM; a subagent's own VM stays, since it has no checkpoint of its
    own; while the volume of the slot homes is away nothing is deleted."""

    async def body(vms: WorkVms) -> None:
        vm = await worked(world, vms)
        await paused_with_child(vms)
        assert await vms.give_back_pass() == []
        state(world, "suspended", CHILD, parent=SESSION)
        world.volume = False
        assert await vms.give_back_pass() == []
        world.volume = True
        assert await vms.give_back_pass() == [vm.id]
        assert world.checkpoint_asked == [[SESSION]]  # the subagent works in no task VM

    async def paused_with_child(vms: WorkVms) -> None:
        state(world, "suspended")
        state(world, "working", CHILD, parent=SESSION)
        [vm] = await records.live(vms.deps.db)
        assert await vms.stop(vm, reason="session_paused")

    world.run(body)


def test_the_own_vm_of_a_subagent_waits_for_its_own_checkpoint(world: World) -> None:
    async def body(vms: WorkVms) -> None:
        child = session(CHILD, parent_id=SESSION)
        state(world, "suspended")
        state(world, "suspended", CHILD, parent=SESSION)
        await vms.request(child, {"cpus": 1, "scope": "session"})
        world.helper.pack = pack_tar({}, executable=[])
        [vm] = await records.live(vms.deps.db)
        assert await vms.stop(vm, reason="session_paused")
        world.checkpointed = False  # `checkpoint_holds` names `checkpoint_missing` for a subagent
        assert await vms.give_back_pass() == []
        assert world.checkpoint_asked == [[CHILD]]

    world.run(body)


def test_the_look_outside_the_workspace_names_every_tree_it_leaves_out() -> None:
    argv = unsaved.outside_argv()
    assert argv[:7] == ["sudo", "-n", "find", "/", "/var/tmp", "(", "-path"]
    assert argv.count("-path") == len(unsaved.SYSTEM_TREES)
    assert argv[-4:] == ["-cnewer", unsaved.MARK, "-print", "-quit"]
    assert not {"/root", "/home", "/tmp", "/opt", "/srv"} & set(unsaved.SYSTEM_TREES)


def test_a_mirrored_file_the_vm_ignores_is_no_deletion() -> None:
    pack = sync.Packed({}, ["dist/", ".env"], frozenset())
    assert unsaved.in_workspace(pack, {"dist/app.js": "a", ".env": "b"}, {}) is None
    assert unsaved.in_workspace(pack, {"src/app.js": "a"}, {}) == "deleted_files"
