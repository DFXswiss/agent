"""U-RUN-workvm: the disk of a suspended session's work VM is given back (13-work-vm.md section 7): only a VM that held
nothing its session's workspace lacks when it was stopped goes, once the checkpoint is complete, and the next call after
the resume gets a new VM with the workspace; whatever is unsaved or cannot be read keeps the VM."""

from __future__ import annotations

import asyncio
import dataclasses
import hashlib
import shlex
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
def world(migrated_dsn: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> World:
    created = World(dsn=migrated_dsn, tmp=tmp_path)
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
    """The session is suspended and its VM stopped with its disk (`WorkVms.stop`). A pause of the session itself
    deletes the VM at once (`WorkVms.retire`, ADR-5782), so only a VM that was left stopped reaches this pass."""
    state(world, "suspended")
    [vm] = await records.live(vms.deps.db, "running")
    assert await vms.stop(vm, reason="session_paused")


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
    states = world.vm_states()  # from the runner's log: no event names it (ADR-3022)
    assert ("stopped", "session_paused") in states
    assert ("deleted", "session_paused") in states


def test_a_vm_that_stands_idle_is_deleted_before_its_session_is_suspended(world: World) -> None:
    """ADR-5782: the VM stands idle and is deleted, whatever its session does; nothing is left for the give-back
    pass, and no checkpoint is asked for."""

    async def body(vms: WorkVms) -> None:
        vm = await worked(world, vms)
        state(world, "idle")
        world.now += timedelta(seconds=world.settings.idle_seconds + 1)
        assert await vms.idle_pass() == [vm.id]
        assert (world.instances, await records.delete_reason(vms.deps.db, vm.id)) == ({}, "idle")
        state(world, "suspended")
        assert await vms.give_back_pass() == []
        assert world.checkpoint_asked == []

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
        (_first(ShellResult(0, b"/workspace/a\\b\n", False)), "odd_name"),
        (_pack(FILES, ("reports/",)), "left_out_files"),
        (_pack(FILES, ("AGENTS.md",)), "left_out_files"),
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


@pytest.mark.parametrize("path", ["out", "out/", "./out"])
def test_files_brought_back_from_the_vm_are_saved(world: World, path: str) -> None:
    """A build result the session took with `workvm_sync` `from_vm` is in its workspace, although no mirror pushed it;
    the same file changed again afterwards is unsaved."""
    out = {"report.txt": b"result"}

    async def body(vms: WorkVms) -> None:
        vm = await worked(world, vms)
        world.helper.pack = pack_tar(out, executable=[])
        await vms.call(None, session(), "workvm_sync", {"direction": "from_vm", "path": path})
        assert vms.baselines[vm.id].brought == {"out/report.txt": hashlib.sha256(b"result").hexdigest()}
        _pack(FILES | {"out/report.txt": b"result, changed"})(world)
        assert await vms._unsaved(vm) == "changed_files"
        _pack(FILES | {"out/report.txt": b"result"})(world)
        await paused(world, vms)
        assert await vms.give_back_pass() == [vm.id]
        assert vms.baselines == {}

    world.run(body)


def test_a_deletion_the_workspace_did_not_take_is_not_saved(world: World) -> None:
    """The session brought a change back, so its file differs from the mirror: the merge keeps it when the VM deletes it
    afterwards, and the deletion is in no workspace."""

    async def body(vms: WorkVms) -> None:
        world.workspace = FILES | {"out/a.txt": b"pushed", "out/b.txt": b"b"}
        vm = await worked(world, vms)
        for pack in ({"a.txt": b"changed", "b.txt": b"b"}, {"b.txt": b"b"}):
            world.helper.pack = pack_tar(pack, executable=[])
            world.workspace = {"out/a.txt": b"changed", "out/b.txt": b"b"}
            await vms.call(None, session(), "workvm_sync", {"direction": "from_vm", "path": "out"})
        assert vms.baselines[vm.id].gone == set()
        _pack(FILES | {"out/b.txt": b"b"})(world)
        assert await vms._unsaved(vm) == "deleted_files"

    world.run(body)


def test_a_deletion_brought_back_is_saved_and_the_same_file_written_again_is_not(world: World) -> None:
    out = {"keep.txt": b"k", "old.txt": b"o"}

    async def body(vms: WorkVms) -> None:
        world.workspace = FILES | {f"out/{name}": data for name, data in out.items()}
        vm = await worked(world, vms)
        _pack(FILES | {"out/keep.txt": b"k"})(world)
        assert await vms._unsaved(vm) == "deleted_files"
        world.helper.pack = pack_tar({"keep.txt": b"k"}, executable=[])
        world.workspace = dict(out)
        await vms.call(None, session(), "workvm_sync", {"direction": "from_vm", "path": "out"})
        assert vms.baselines[vm.id].gone == {"out/old.txt"}
        _pack(FILES | {f"out/{name}": data for name, data in out.items()})(world)
        assert await vms._unsaved(vm) == "changed_files"  # written again with its former content
        _pack(FILES | {"out/keep.txt": b"k"})(world)
        assert await vms._unsaved(vm) is None
        await paused(world, vms)
        assert await vms.give_back_pass() == [vm.id]

    world.run(body)


@pytest.mark.parametrize("restarted", [False, True])
def test_a_vm_whose_mirror_is_not_known_stays(world: World, restarted: bool) -> None:
    """What the whole workspace holds is unknown after a mirror of a part of it or a restart of the runner: also a VM
    whose mirrored files are all deleted stays, until the next whole mirror. A VM nothing was ever mirrored into holds
    nothing when it is empty."""

    async def body(vms: WorkVms) -> None:
        vm = await worked(world, vms)
        if restarted:
            vms.baselines.clear()
        else:
            await vms.call(None, session(), "workvm_sync", {"direction": "to_vm", "path": "out"})
        world.helper.pack = pack_tar({}, executable=[])
        assert await vms._unsaved(vm) == "unknown_mirror"
        await paused(world, vms)
        assert await vms.give_back_pass() == []
        with psycopg.connect(world.dsn, autocommit=True) as conn:
            conn.execute("DELETE FROM runner.workvm_mirror")
        assert await vms._held_files(vm) == {}

    world.run(body)


def test_mirrored_files_the_pack_leaves_out_are_compared_by_content(world: World) -> None:
    """A repository may hold files its own `.gitignore` names: they are mirrored, but no pack lists them."""
    sha = hashlib.sha256(b"built").hexdigest().encode()

    async def body(vms: WorkVms) -> None:
        world.workspace = FILES | {"app/dist/main.js": b"built"}
        vm = await worked(world, vms)
        _pack(FILES, ("app/dist/", "node_modules/"))(world)
        same = sha + b"  /workspace/app/dist/main.js\0"
        for listing, cause in (
            (same, None),
            (b"0" * 64 + b"  /workspace/app/dist/main.js\0", "left_out_files"),
            (same + sha + b"  /workspace/app/dist/report\0", "left_out_files"),
            (b"other  /workspace/app/dist/link\0", "left_out_files"),
        ):
            world.left = ShellResult(0, listing, False)
            assert await vms._unsaved(vm) == cause
        assert world.left_asked[-1] == ["/workspace/app/dist"]
        for failed in (ShellResult(1, b"", False), ShellResult(0, b"", True)):
            world.left = failed
            assert await vms._unsaved(vm) == "unreadable"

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
    """The session came back between the look of the pass and the deletion: a call in progress, a resume in flight, a
    VM that runs again or that was stopped again since keeps it - looked at under the VM's lock."""

    async def body(vms: WorkVms) -> None:
        vm = await worked(world, vms)
        await paused(world, vms)
        [stopped] = await records.live(vms.deps.db, "stopped")
        users: dict[str, str | None] = {SESSION: VM_ID}
        vms.calls[vm.id] += 1
        assert await vms.delete(stopped, reason="session_paused", saved_for=users) is False
        vms.calls[vm.id] -= 1
        with vms._resuming(vm.id):
            assert await vms.delete(stopped, reason="session_paused", saved_for=users) is False
        assert await vms._resume(stopped) is not None
        assert await vms.delete(stopped, reason="session_paused", saved_for=users) is False
        [kept] = await records.live(vms.deps.db)
        assert kept.state == "running"
        world.now += timedelta(seconds=1)
        vms.volumes.opened.add(vm.id)
        assert await vms.stop(kept, reason="session_paused")
        assert vm.id in vms.nothing_unsaved
        assert await vms.delete(stopped, reason="session_paused", saved_for=users) is False  # of the stop before
        assert await vms.give_back_pass() == [vm.id]

    world.run(body)


@pytest.mark.parametrize("parked", [False, True])
def test_a_session_that_came_back_without_a_call_keeps_its_vm(
    world: World, parked: bool, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The session resumes and is idle again while the pass still asks for its checkpoint: it may wait for a test run
    or a review, and nothing it did touched the VM."""

    async def body(vms: WorkVms) -> None:
        vm = await worked(world, vms)
        await paused(world, vms)

        async def resumed_meanwhile(_sessions: Any, _since: Any) -> bool:
            state(world, "idle")
            return True

        async def held_slot(_db: Any) -> set[int]:
            return {vm.slot}

        asked = vms.deps
        vms.deps = dataclasses.replace(asked, checkpointed=resumed_meanwhile)
        if parked:  # another VM holds its slot: it is deleted without the mark (`_delete_parked`)
            monkeypatch.setattr(records, "vm_slots", held_slot)
        assert await vms.give_back_pass() == []
        [kept] = await records.live(vms.deps.db)
        assert (kept.id, kept.state, vms.parked_deleting) == (vm.id, "stopped", set())
        vms.deps = asked
        state(world, "suspended")
        assert await vms.give_back_pass() == [vm.id]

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
        world.now += timedelta(seconds=world.settings.idle_seconds + 1)  # no sooner: its session is not known here
        assert await vms.stop(vm, reason="idle")
        assert await vms.give_back_pass() == []

    world.run(body)
    assert any(line.endswith("reason=idle unsaved=owned") for line in world.logs)


def test_without_credit_a_vm_of_this_device_and_one_on_another_device_end_without_a_look(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Without credit both end in one pass (ML-18). ADR-5782: neither is kept stopped, so nothing looks through the VM
    of this device for unsaved work, and what it holds goes with it."""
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
        assert (looked, vms.nothing_unsaved) == ([], set())
        assert await records.live(vms.deps.db) == []
        for gone in (vm, placed):
            assert await records.delete_reason(vms.deps.db, gone.id) == "credit_exhausted"
        state(world, "suspended")
        assert await vms.give_back_pass() == []

    world.run(body)
    assert [placement for placement, _ in hub.cancelled] == [PLACEMENT]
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
    placed = [f"{root}{part}" if part.startswith("/") and part != "/bin/sh" else part for part in argv[2:]]
    result = subprocess.run(placed, capture_output=True, check=True)
    return result.stdout.strip(b"\n\0").replace(str(root).encode(), b"")


def _write(root: Path, path: str) -> Path:
    (root / path).parent.mkdir(parents=True, exist_ok=True)
    (root / path).write_text("x")
    return root / path


@pytest.fixture
def tree(tmp_path: Path) -> Path:
    """A work VM's file system right after its task volume was opened, with what installs and services write later."""
    starts = ("/run/systemd/transient", "/run/user", "/usr/lib/systemd/system", "/usr/local/lib", "/var/spool")
    for start in (unsaved.CGROUPS, *starts):
        (tmp_path / start[1:]).mkdir(parents=True)
    (tmp_path / "proc/self").mkdir(parents=True)
    (tmp_path / "proc/self/cgroup").write_text("0::/user.slice/user-606.slice/session-5.scope\n")
    _write(tmp_path, "etc/systemd/system/image.service")
    _write(tmp_path, "etc/cron.daily/image")
    _write(tmp_path, "home/image.txt")
    (tmp_path / unsaved.MARK[1:]).mkdir(parents=True)
    time.sleep(0.05)  # the change time of a file has the granularity of the kernel's clock
    for left_out in (
        *("var/lib/fwupd/metadata/x", "sys/fs/cgroup/user.slice/user-606.slice/user@606.service/cgroup.procs"),
        *("root/.nuget/v3-cache/x", "etc/systemd/system/multi-user.target.wants/lima-guestagent.service"),
        *("etc/hosts", "etc/systemd/system/lima-guestagent.service", "usr/bin/tool", "usr/local/lib/python3/x.py"),
        *("mnt/lima-cidata/user-data", "workspace/a.txt", "workspace/node_modules/a\\b", "var/lib/dpkg/status"),
        *("root/.cache/repo/.git/config", "root/.cargo/registry/x", "root/.bashrc", "root/.bash_history"),
        *("root/.config/tool/settings", "root/.local/bin/tool", "home/lima/.npm/x", "tmp/node-compile-cache/x"),
        *("var/lib/docker/overlay2/a/.git/config", "var/lib/docker/volumes/metadata.db", "var/log/syslog"),
        *("run/systemd/transient/session-5.scope", "run/user/606/systemd/units/x", "root/.pub-cache/hosted/x/.git/x"),
        *("run/systemd/system/netplan-ovs-cleanup.service", "root/go/pkg/mod/x/x.go", "root/go/pkg/sumdb/x"),
        *("run/systemd/system/systemd-networkd-wait-online.service.d/10-netplan.conf", "root/.nuget/packages/x"),
        *("root/.ssh/authorized_keys", "root/.ssh/known_hosts", "root/.gnupg/trustdb.gpg", "root/.gnupg/crls.d/x"),
    ):
        _write(tmp_path, left_out)
    return tmp_path


USERS = ("user.slice/user-0.slice", "user.slice/user-1001.slice/user@1001.service/app.slice/x.service")
linux = pytest.mark.skipif(sys.platform != "linux", reason="the looks run in the Linux work VM, with GNU find")


@linux
@pytest.mark.parametrize(
    "left",
    [
        *(
            "root/report.md",
            "root/.env",
            "root/.projects/notes.txt",
            "tmp/out/log.txt",
            "var/tmp/x",
            "mnt/data",
            "srv/x",
        ),
        *("usr/src/x", "usr/local/src/r/x", "var/www/x", "var/lib/postgresql/16/main/base", "opt/x"),
        *("var/lib/docker/volumes/v1/_data/x", "var/lib/docker/containers/a/config.v2.json"),
        *("root/.ssh/id_ed25519", "root/.gnupg/private-keys-v1.d/A.key", "var/lib/git/r.git/HEAD"),
        *("root/.gnupg/secring.gpg", "root/.nuget/local/Example.1.0.0.nupkg"),
        *("root/.config/systemd/user/x.service", "root/.local/share/containers/storage/volumes/v/_data/x"),
    ],
)
def test_the_look_outside_the_workspace_finds_a_file(tree: Path, left: str) -> None:
    assert _found(unsaved.outside_argv(), tree) == b""
    _write(tree, left)
    assert _found(unsaved.outside_argv(), tree) == b"/" + left.encode()


@linux
@pytest.mark.parametrize("left", ["usr/local/lib/r", "usr/share/r", "etc/r", "root/.local/share/r", "root/.config/r"])
def test_the_look_outside_the_workspace_finds_a_repository_among_installed_files(tree: Path, left: str) -> None:
    (tree / left / ".git").mkdir(parents=True)
    assert _found(unsaved.outside_argv(), tree) == f"/{left}/.git".encode()


@linux
def test_the_first_look_finds_what_may_still_write_and_what_no_pack_names(tree: Path) -> None:
    assert _found(unsaved.first_argv(), tree) == b""
    for unit in (
        *("etc/systemd/system/mine.service", "usr/lib/systemd/system/postgresql.service", "etc/cron.d/mine"),
        *("etc/crontab", "etc/init.d/mine", "var/spool/cron/crontabs/root", "etc/systemd/user/mine.timer"),
        *("run/systemd/system/mine.service", "run/systemd/transient/run-r1.scope"),
        *("run/systemd/transient/run-r1.timer", "run/systemd/transient/session-c1.scope"),
        *("run/systemd/transient/session-6.scope", "run/systemd/transient/session-55.scope"),
        *("run/user/0/systemd/transient/run-r1.service", "etc/cron.d/netplan-backup", "etc/cron.d/workvm-mine"),
        *("etc/systemd/system/netplan-export.service", "run/systemd/system/netplan-mine.service"),
        *("etc/systemd/system/lima-mine.service", "etc/systemd/system/x.service.d/10-netplan.conf"),
    ):
        written = _write(tree, unit)
        assert unsaved.cause_of(_found(unsaved.first_argv(), tree)) == "in_use", unit
        written.unlink()
    for linked in ("etc/systemd/system/multi-user.target.wants/cron.service", "etc/cron.d/linked"):
        (tree / linked).parent.mkdir(parents=True, exist_ok=True)
        (tree / linked).symlink_to("/usr/bin/tool")
        assert unsaved.cause_of(_found(unsaved.first_argv(), tree)) == "in_use", linked
        (tree / linked).unlink()
    for running in ("workvm.slice/workvm-jobs.slice/workvm-job-j-1.service", "system.slice/docker-1.scope", *USERS):
        cgroup = tree / unsaved.CGROUPS[1:] / running
        cgroup.mkdir(parents=True)
        assert unsaved.cause_of(_found(unsaved.first_argv(), tree)) == "in_use"
        cgroup.rmdir()
    for name in ("a\\b", "a\tb", "\u00e4", "a\x7f"):
        odd = _write(tree, f"workspace/{name}")
        assert unsaved.cause_of(_found(unsaved.first_argv(), tree)) == "odd_name", name
        odd.unlink()
    _write(tree, "workspace/a [1] {b}~!.txt")
    assert _found(unsaved.first_argv(), tree) == b""
    (tree / "workspace/tmp/clone/.git").mkdir(parents=True)
    assert unsaved.cause_of(_found(unsaved.first_argv(), tree)) == "git_directory"


@linux
def test_the_listing_of_what_the_pack_left_out(tree: Path) -> None:
    sha = hashlib.sha256(b"x").hexdigest()
    _write(tree, "workspace/dist/a b.js")
    listing = _found(unsaved.left_argv(["dist", "a.txt"]), tree) + b"\0"
    assert sorted(listing.split(b"\0")[:-1]) == [
        f"{sha}  /workspace/a.txt".encode(),
        f"{sha}  /workspace/dist/a b.js".encode(),
    ]
    saved = {"dist/a b.js": sha, "a.txt": sha + sync.EXEC_SUFFIX}
    assert unsaved.left_as_mirrored(listing, saved)
    assert not unsaved.left_as_mirrored(listing, {"a.txt": sha})
    (tree / "workspace/dist/link").symlink_to("a b.js")
    assert not unsaved.left_as_mirrored(_found(unsaved.left_argv(["dist"]), tree) + b"\0", saved)


def test_the_looks_start_only_where_every_image_has_a_directory() -> None:
    """`find` fails for a start that does not exist, which would keep every VM; it takes an option only after them."""
    argv = unsaved.first_argv()
    assert argv[:8] == ["sudo", "-n", "env", "LC_ALL=C", "/bin/sh", "-c", unsaved.FIRST_LOOK, "/proc/self/cgroup"]
    assert argv[8 : argv.index("-ignore_readdir_race")] == [
        *("/sys/fs/cgroup", "/run/systemd", "/run/user", "/etc", "/usr/lib/systemd", "/usr/local/lib", "/var/spool"),
        "/workspace",
    ]
    assert unsaved.outside_argv()[5:7] == ["/", "-ignore_readdir_race"]
    assert unsaved.cause_of(b"") is None


def test_only_what_a_tool_makes_anew_is_left_out_of_the_comparison() -> None:
    def left(*names: str) -> list[str] | None:
        return unsaved.left_to_compare(sync.Packed({}, list(names), frozenset()), {"dist/app.js": "a", ".env": "b"})

    assert left("node_modules/", "src/__pycache__/", "x.egg-info/", ".venv/") == []
    assert left("dist/", ".env", "node_modules/") == ["dist", ".env"]
    for lost in ("build/", "coverage/", "dist/report.html", "link"):
        assert left(lost) is None, lost
    many = {f"{number:05}" + "a" * 200: "x" for number in range(500)}
    assert unsaved.left_to_compare(sync.Packed({}, list(many), frozenset()), many) is None  # too long a command
    short = {f"{number:010}": "x" for number in range(6000)}
    assert unsaved.left_to_compare(sync.Packed({}, list(short), frozenset()), short) is None  # each with its place
    fits = list(short)[:4000]
    assert unsaved.left_to_compare(sync.Packed({}, fits, frozenset()), short) == fits
    assert len(shlex.join(unsaved.left_argv(["a b" * 3] * 4000))) < 128 * 1024


def test_a_mirrored_file_the_vm_ignores_is_no_deletion() -> None:
    pack = sync.Packed({}, ["dist/", ".env"], frozenset())
    assert unsaved.in_workspace(pack, {"dist/app.js": "a", ".env": "b"}) is None
    assert unsaved.in_workspace(pack, {"src/app.js": "a"}) == "deleted_files"
