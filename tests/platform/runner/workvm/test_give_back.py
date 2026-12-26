"""U-RUN-workvm: the disk of a suspended session's work VM is given back (13-work-vm.md section 7): only a VM that held
nothing its session's workspace lacks when it was stopped goes, once the checkpoint is complete, and the next call after
the resume gets a new VM with the workspace; whatever is unsaved or cannot be read keeps the VM."""

from __future__ import annotations

import asyncio
import dataclasses
import hashlib
import subprocess
import sys
import time
import uuid
from collections.abc import Callable
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

import psycopg
import pytest

from agent_runner.contexts import store as context_store
from agent_runner.github import snapshot
from agent_runner.store.migrate import migrate
from agent_runner.workvm import reconcile, records, sync, unsaved
from agent_runner.workvm.jobs import ShellResult
from agent_runner.workvm.manager import WorkVms
from agent_runner.workvm.records import WorkVm
from agent_runner.workvm.service import checkpointed_of

from .kit import CHILD, ORG, SESSION, START, TASK, VM_ID, WG, World, pack_tar, session
from .test_placed_source import HubSide, recorded, wire
from .test_remote_calls_stream import PLACEMENT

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
    session_vm(created, VM_ID)
    return created


def state(world: World, value: str, session_id: str = SESSION, *, parent: str | None = None) -> None:
    with psycopg.connect(world.dsn, autocommit=True) as conn:
        conn.execute(
            "INSERT INTO runner.session (id, task_id, org_id, wg_id, vm_id, state, depth, parent_id, created_at)"
            " VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s) ON CONFLICT (id) DO UPDATE SET state = excluded.state",
            (session_id, TASK, ORG, WG, VM_ID, value, 0 if parent is None else 1, parent, START),
        )


def session_vm(world: World, vm_id: str, value: str = "running") -> None:
    with psycopg.connect(world.dsn, autocommit=True) as conn:
        conn.execute(
            "INSERT INTO runner.vm (id, lima_name, golden_version, state, control_token_hash, cpus, memory_mib)"
            " VALUES (%s, %s, 'g-test', %s, 'x', 2, 4096) ON CONFLICT (id) DO UPDATE SET state = excluded.state",
            (vm_id, vm_id, value),
        )


async def checkpoint(vms: WorkVms, at: datetime) -> None:
    """A complete checkpoint of the session taken at `at`, as `contexts.checkpoint` records it."""
    manifest = {"object": str(uuid.uuid4()), "task": TASK, "session": SESSION, "org": ORG, "wg": WG}
    async with vms.deps.db.connection() as conn:
        await context_store.mark_due(conn, session_id=SESSION, task_id=TASK, org_id=ORG, wg_id=WG, at=at)
        due = await context_store.current(conn, SESSION)
        assert due is not None
        await context_store.insert_object(
            conn, manifest=manifest, sig="s", source="local", state="sealed", size=1, at=at
        )
        await context_store.taken(conn, SESSION, due_seq=due.due_seq, sha256="a" * 64, workspace="git", at=at)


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


def _first(result: ShellResult) -> Any:
    def change(world: World) -> None:
        world.first_look = result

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
        (_first(ShellResult(0, b"/workspace/tmp/clone/.git\n", False)), "git_directory"),
        (_first(ShellResult(0, b"/sys/fs/cgroup/workvm-jobs.slice/workvm-job-j-1.service\n", False)), "in_use"),
        (_first(ShellResult(1, b"", False)), "unreadable"),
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
        assert vms.baselines[vm.id].brought == {"out/report.txt": hashlib.sha256(b"result").hexdigest()}
        _pack(FILES | {"out/report.txt": b"result, changed"})(world)
        assert await vms._unsaved(vm) == "changed_files"
        _pack(FILES | {"out/report.txt": b"result"})(world)
        await paused(world, vms)
        assert await vms.give_back_pass() == [vm.id]
        assert vms.baselines == {}

    world.run(body)


def test_a_newer_mirror_replaces_what_was_brought_back(world: World) -> None:
    """The session brings a file back, edits it and mirrors the edit; a job writes the old content again: the VM then
    holds a file the workspace no longer has. What the last mirror pushed and a file brought back replaced is no
    saved content either."""

    async def body(vms: WorkVms) -> None:
        vm = await worked(world, vms)
        world.helper.pack = pack_tar({"a.txt": b"brought"}, executable=[])
        await vms.call(None, session(), "workvm_sync", {"direction": "from_vm", "path": "out"})
        _pack(FILES | {"out/a.txt": b"brought"})(world)
        assert await vms._unsaved(vm) is None
        baseline = vms.baselines[vm.id]
        baseline.bring(SESSION, VM_ID, {"a.txt": hashlib.sha256(b"newer").hexdigest()}, world.now)
        assert await vms._unsaved(vm) == "changed_files"  # `a.txt` as pushed before, not as brought back since
        world.workspace = FILES | {"out/a.txt": b"edited"}
        await vms.call(None, session(), "workvm_exec", {"cpus": 1, "command": "make"})
        assert await vms._unsaved(vm) == "changed_files"  # `out/a.txt` as brought back, not as mirrored since
        _pack(FILES | {"out/a.txt": b"edited"})(world)
        assert await vms._unsaved(vm) is None

    world.run(body)


def test_what_only_an_ended_session_holds_keeps_the_vm(world: World) -> None:
    async def body(vms: WorkVms) -> None:
        vm = await worked(world, vms)
        vms.baselines[vm.id].bring(CHILD, VM_ID, {}, world.now)
        await paused(world, vms)
        assert vm.id in vms.nothing_unsaved
        assert await vms.give_back_pass() == []
        del vms.baselines[vm.id].holders[CHILD]
        assert await vms.give_back_pass() == [vm.id]

    world.run(body)


def test_a_vm_in_use_or_without_an_answer_is_not_looked_through(world: World, monkeypatch: pytest.MonkeyPatch) -> None:
    """A call begun before the stop may still write; a silent VM or one whose task volume is not open would hold the
    stop up; a look that takes too long ends."""

    async def body(vms: WorkVms) -> None:
        vm = await worked(world, vms)
        assert await vms._unsaved(vm) is None
        vms.calls[vm.id] += 1
        assert await vms._unsaved(vm) == "in_use"
        vms.calls[vm.id] -= 1
        vms.silent[vm.id] = START
        assert await vms._unsaved(vm) == "unreadable"
        del vms.silent[vm.id]
        vms.volumes.opened.discard(vm.id)
        assert await vms._unsaved(vm) == "unreadable"

        async def slow(_vm: WorkVm) -> str | None:
            await asyncio.sleep(30)
            return None

        vms.volumes.opened.add(vm.id)
        monkeypatch.setattr(vms, "_look_through", slow)
        monkeypatch.setattr(unsaved, "LOOK_SECONDS", 0.01)
        assert await vms._unsaved(vm) == "unreadable"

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


def test_the_own_vm_of_a_subagent_stays(world: World) -> None:
    """Its workspace is in no checkpoint, whatever `checkpoint_holds` answers for it: no turn is recorded for it."""

    async def body(vms: WorkVms) -> None:
        child = session(CHILD, parent_id=SESSION)
        state(world, "suspended")
        state(world, "working", CHILD, parent=SESSION)
        await vms.call(None, child, "workvm_exec", {"cpus": 1, "command": "make"})
        [vm] = await records.live(vms.deps.db)
        assert vm.session_id == CHILD
        state(world, "suspended", CHILD, parent=SESSION)
        assert await vms.stop(vm, reason="session_paused")
        assert vm.id in vms.nothing_unsaved
        assert await vms.give_back_pass() == []
        assert world.checkpoint_asked == []

    world.run(body)


def test_a_vm_the_hub_placed_here_ends_with_its_placement(world: World) -> None:
    """Its session's device holds the workspace: no look here could tell what is unsaved."""

    async def body(vms: WorkVms) -> None:
        vm = await worked(world, vms)
        with psycopg.connect(world.dsn, autocommit=True) as conn:
            conn.execute("UPDATE runner.workvm SET scope = 'placed', session_id = %s", (SESSION,))
        state(world, "suspended")
        assert await vms.stop(vm, reason="idle")
        assert await vms.give_back_pass() == []

    world.run(body)
    assert any(line.endswith("reason=idle unsaved=owned") for line in world.logs)


def test_unsaved_work_keeps_a_vm_of_this_device_beside_one_on_another_device(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Without credit both stop in one pass (ML-18): the VM of this device is looked through and keeps its disk, the one
    on another device ends without that look."""
    hub = HubSide()
    looked: list[str] = []

    async def body(vms: WorkVms) -> None:
        vm = await worked(world, vms)
        wire(world, vms, hub)
        placed = await recorded(vms, scope="session", session_id=SESSION)
        look_through = vms._look_through

        async def look(current: WorkVm) -> str | None:
            looked.append(current.id)
            return await look_through(current)

        monkeypatch.setattr(vms, "_look_through", look)
        _pack(FILES | {"a.txt": b"edited in the VM"})(world)
        world.exhausted.add(ORG)
        assert sorted(await reconcile.credit_pass(vms)) == sorted([vm.id, placed.id])
        assert (looked, vms.nothing_unsaved) == ([vm.id], set())
        [kept] = await records.live(vms.deps.db)
        assert (kept.id, kept.state) == (vm.id, "stopped")
        assert await records.delete_reason(vms.deps.db, placed.id) == "credit_exhausted"
        state(world, "suspended")
        assert await vms.give_back_pass() == []

    world.run(body)
    assert hub.cancelled == [(PLACEMENT, "stopped")]
    assert any(line.endswith("reason=credit_exhausted unsaved=changed_files") for line in world.logs)


def test_only_a_checkpoint_after_the_last_exchange_of_files_gives_the_vm_back(world: World) -> None:
    """`service.checkpointed_of` with real rows: no checkpoint, one with nothing to save and one from before the last
    mirror keep the VM; the one after it gives it back."""

    async def body(vms: WorkVms) -> None:
        vms.deps = dataclasses.replace(vms.deps, checkpointed=checkpointed_of(vms.deps.db))
        with psycopg.connect(world.dsn, autocommit=True) as conn:
            conn.execute(
                "INSERT INTO runner.prompt_delivery (event_id, session_id, state) VALUES (%s, %s, 'accepted')",
                (str(uuid.uuid4()), SESSION),
            )
        vm = await worked(world, vms)
        await paused(world, vms)
        assert await vms.give_back_pass() == []
        await checkpoint(vms, world.now - timedelta(seconds=1))
        assert await vms.give_back_pass() == []
        for outcome, kept in (("nothing", True), ("git", False)):
            await checkpoint(vms, world.now + timedelta(seconds=1))
            with psycopg.connect(world.dsn, autocommit=True) as conn:
                conn.execute("UPDATE runner.context_session SET checkpoint_state = %s", (outcome,))
            assert await vms.give_back_pass() == ([] if kept else [vm.id])

    world.run(body)


@pytest.mark.parametrize("moved", [False, True])
def test_the_only_copy_of_a_lost_session_vm_stays(world: World, moved: bool) -> None:
    """The session VM is gone with files the session had mirrored but no checkpoint held: the work VM keeps them, also
    after a later complete checkpoint of the workspace on another session VM, until the session mirrors again."""

    async def body(vms: WorkVms) -> None:
        vms.deps = dataclasses.replace(vms.deps, checkpointed=checkpointed_of(vms.deps.db))
        vm = await worked(world, vms)
        await paused(world, vms)
        assert vm.id in vms.nothing_unsaved
        session_vm(world, VM_ID, "deleted")
        if moved:
            session_vm(world, "vm-0000000b")
            with psycopg.connect(world.dsn, autocommit=True) as conn:
                conn.execute("UPDATE runner.session SET vm_id = 'vm-0000000b'")
        await checkpoint(vms, world.now + timedelta(seconds=1))
        assert await vms.give_back_pass() == []
        if moved:
            state(world, "working")
            on_new = session(vm_id="vm-0000000b")
            await vms.call(None, on_new, "workvm_exec", {"cpus": 1, "command": "make"})
            await paused(world, vms)
            await checkpoint(vms, world.now + timedelta(seconds=2))
            assert await vms.give_back_pass() == [vm.id]

    world.run(body)


def test_a_workspace_that_moved_holds_no_more_what_it_held_before() -> None:
    baseline = unsaved.Baseline(SESSION, START, {SESSION: VM_ID})
    assert baseline.held_by({SESSION: VM_ID})
    baseline.bring(SESSION, "vm-0000000b", {}, START + timedelta(seconds=1))
    assert baseline.at == START + timedelta(seconds=1)
    assert not baseline.held_by({SESSION: VM_ID})
    assert not baseline.held_by({SESSION: "vm-0000000b"})
    assert not baseline.held_by({SESSION: None})


def _found(argv: list[str], root: Path) -> bytes:
    """What the look finds in the tree `root` in place of `/`, run by the real `find`."""
    placed = [f"{root}{part}" if part.startswith("/") else part for part in argv[2:]]
    result = subprocess.run(placed, capture_output=True, check=True)
    return result.stdout.strip().removeprefix(str(root).encode())


@pytest.mark.skipif(sys.platform != "linux", reason="the looks run in the Linux work VM, with GNU find")
def test_the_looks_find_in_a_real_tree_what_the_task_left(tmp_path: Path) -> None:
    def write(path: str) -> None:
        (tmp_path / path).parent.mkdir(parents=True, exist_ok=True)
        (tmp_path / path).write_text("x")

    for start in (unsaved.CGROUPS, "/run/systemd/transient", "/etc/systemd/system", "/var/spool/cron", "/var/tmp"):
        (tmp_path / start[1:]).mkdir(parents=True)
    write("etc/systemd/system/image.service")
    write("home/image.txt")
    (tmp_path / unsaved.MARK[1:]).mkdir(parents=True)
    time.sleep(0.05)  # the change time of a file has the granularity of the kernel's clock
    for left_out in ("etc/hosts", "usr/bin/tool", "mnt/lima-cidata/user-data", "root/.cache/x", "workspace/a.txt"):
        write(left_out)
    write("etc/systemd/system/lima-guestagent.service")
    assert _found(unsaved.first_argv(), tmp_path) == b""
    assert _found(unsaved.outside_argv(), tmp_path) == b""

    for left in ("root/report.md", "tmp/out/log.txt", "var/tmp/x", "mnt/data"):
        write(left)
        assert _found(unsaved.outside_argv(), tmp_path) == b"/" + left.encode()
        (tmp_path / left).unlink()

    unit = "etc/systemd/system/mine.service"
    write(unit)
    assert unsaved.cause_of(_found(unsaved.first_argv(), tmp_path)) == "in_use"
    (tmp_path / unit).unlink()
    for running in ("workvm.slice/workvm-jobs.slice/workvm-job-j-1.service", "system.slice/docker-1.scope"):
        cgroup = tmp_path / unsaved.CGROUPS[1:] / running
        cgroup.mkdir(parents=True)
        assert unsaved.cause_of(_found(unsaved.first_argv(), tmp_path)) == "in_use"
        cgroup.rmdir()
    (tmp_path / "workspace/tmp/clone/.git").mkdir(parents=True)
    assert unsaved.cause_of(_found(unsaved.first_argv(), tmp_path)) == "git_directory"


def test_the_first_look_names_what_runs_and_every_git_directory() -> None:
    argv = unsaved.first_argv()
    assert argv[:4] == ["sudo", "-n", "find", "/sys/fs/cgroup"]
    assert argv[7:9] == ["/workspace", "-ignore_readdir_race"]  # find takes the option only after the paths
    assert {"/sys/fs/cgroup/*/workvm-job-*.service", "/sys/fs/cgroup/*/docker-*.scope", ".git"} <= set(argv)
    assert unsaved.cause_of(b"") is None


def test_the_look_outside_the_workspace_names_every_tree_it_leaves_out() -> None:
    argv = unsaved.outside_argv()
    assert argv[:8] == ["sudo", "-n", "find", "/", "/var/tmp", "-ignore_readdir_race", "(", "-path"]
    assert argv.count("-path") == len(unsaved.SYSTEM_TREES)
    assert argv[-4:] == ["-cnewer", unsaved.MARK, "-print", "-quit"]
    assert not {"/root", "/home", "/tmp", "/opt", "/srv"} & set(unsaved.SYSTEM_TREES)


def test_a_mirrored_file_the_vm_ignores_is_no_deletion() -> None:
    pack = sync.Packed({}, ["dist/", ".env"], frozenset())
    assert unsaved.in_workspace(pack, {"dist/app.js": "a", ".env": "b"}) is None
    assert unsaved.in_workspace(pack, {"src/app.js": "a"}) == "deleted_files"
