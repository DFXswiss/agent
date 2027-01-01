"""U-RUN-volume (ADR-776 section 4): before a work VM takes anything of its task, the runner opens the task volume in
it (`WorkVms.open_volume`, `workvm-job crypt`) with a key derived from the task's key and the VM; a VM of an older
image is used as before and logged, a refused opening writes nothing."""

from __future__ import annotations

import asyncio
import time
from dataclasses import replace
from datetime import timedelta
from pathlib import Path
from types import SimpleNamespace
from typing import Any, cast

import pytest

from agent_runner import taskkeys
from agent_runner.github import snapshot
from agent_runner.guestlink.errors import GuestRefused
from agent_runner.operations.extensions import OperationFailed
from agent_runner.operations.pipeline import RETRY_AFTER_MAX_S
from agent_runner.store.migrate import migrate
from agent_runner.taskwipe import folders
from agent_runner.vm.lima import EXIT_TIMEOUT
from agent_runner.workvm import jobs, journal, records, remote
from agent_runner.workvm import manager as manager_module
from agent_runner.workvm.jobs import ShellResult, WorkVmError
from agent_runner.workvm.journal import SLOW
from agent_runner.workvm.manager import (
    NO_ID,
    VOLUME_FAILED,
    VOLUME_UNANSWERED,
    CallFailed,
    TaskVolumes,
    Unheard,
    WorkVms,
)
from agent_runner.workvm.shell import EXIT_REFUSED

from .kit import TASK, World, pack_tar, session


def here(vm_id: str) -> str:
    """How a message names a VM of this device, which has no name in the kit's organization."""
    return f"the work VM {vm_id} on this device"


@pytest.fixture
def world(runner_dsn: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> World:
    assert migrate(runner_dsn).status == "applied"
    created = World(dsn=runner_dsn, tmp=tmp_path)

    async def guest_for(env: Any, local: Any) -> Any:
        return created.guest()

    monkeypatch.setattr(snapshot, "guest_for", guest_for)
    return created


def test_the_task_volume_opens_with_a_key_of_the_task_and_the_vm_before_every_writing_call(world: World) -> None:
    world.workspace = {"a.txt": b"one"}
    world.scripts["make test"] = (b"done\n", "exited", 0)

    async def body(vms: WorkVms) -> str:
        made = await vms.request(session(), {"cpus": 4})
        assert len(world.volumes) == 1  # opened when the VM was obtained, before the first mirror
        await vms.call(None, session(), "workvm_exec", {"cpus": 4, "command": "make test"})
        assert len(world.volumes) == 2  # again before the call that writes (idempotent in the VM)
        await vms.call(None, session(), "workvm_status", {})
        assert len(world.volumes) == 2  # a call that writes nothing opens nothing
        return str(made["workvm_id"])

    vm_id = world.run(body)
    task_key = taskkeys.current().key(TASK, create=False)
    assert task_key is not None
    assert {opened for opened, _size, _key in world.volumes} == {vm_id}
    assert {size for _vm, size, _key in world.volumes} == {60}  # the VM's disk: 15 GiB per core
    assert {key for _vm, _size, key in world.volumes} == {folders.volume_key(task_key, vm_id)}
    assert folders.volume_key(task_key, vm_id) != folders.volume_key(task_key, vm_id + "x")


def test_a_vm_of_an_older_image_is_used_as_before_and_logged_once(world: World) -> None:
    world.helper_fail["crypt"] = ShellResult(jobs.UNKNOWN_COMMAND, b"", False)
    world.scripts["make test"] = (b"done\n", "exited", 0)

    async def body(vms: WorkVms) -> dict[str, Any]:
        await vms.request(session(), {"cpus": 4})
        return await vms.call(None, session(), "workvm_exec", {"cpus": 4, "command": "make test"})

    assert world.run(body)["exit_code"] == 0
    assert sum("volume_unsupported" in line for line in world.logs) == 1
    assert [call for call in world.shell_calls if call[1] == "crypt"][1:] == []  # never asked again


def test_a_refused_opening_writes_nothing(world: World) -> None:
    world.workspace = {"a.txt": b"one"}

    async def body(vms: WorkVms) -> None:
        await vms.request(session(), {"cpus": 4})
        world.helper_fail["crypt"] = ShellResult(jobs.CRYPT_FAILED, b"", False)
        with pytest.raises(CallFailed) as refused:
            await vms.call(None, session(), "workvm_exec", {"cpus": 4, "command": "make test"})
        [vm] = await records.live(vms.deps.db)
        assert (refused.value.error, refused.value.message) == ("unavailable", VOLUME_FAILED.format(where=here(vm.id)))

    world.run(body)
    assert world.started == []  # no job, no mirror after the refusal
    assert any("volume_failed" in line for line in world.logs)


@pytest.mark.parametrize("silent", [EXIT_TIMEOUT, EXIT_REFUSED, remote.LOST])
def test_a_vm_that_does_not_answer_is_not_called_a_broken_volume(world: World, silent: int) -> None:
    """The production case of 2026-12-30: no call reached the VM, and the session read that its volume was broken."""

    async def body(vms: WorkVms) -> None:
        await vms.request(session(), {"cpus": 4})
        world.helper_fail["crypt"] = ShellResult(silent, b"", False)
        with pytest.raises(CallFailed) as refused:
            await vms.call(None, session(), "workvm_exec", {"cpus": 4, "command": "make test"})
        [vm] = await records.live(vms.deps.db)
        expected = VOLUME_UNANSWERED.format(where=here(vm.id))
        assert (refused.value.error, refused.value.message) == ("unavailable", expected)

    world.run(body)
    assert world.started == []
    assert any("volume_failed" in line and line.endswith(f" code={silent}") for line in world.logs)


@pytest.mark.parametrize(
    ("code", "message", "again"),
    [
        (jobs.CRYPT_FAILED, VOLUME_FAILED, False),
        (EXIT_TIMEOUT, VOLUME_UNANSWERED, True),
        (EXIT_REFUSED, VOLUME_UNANSWERED, True),
        (remote.LOST, VOLUME_UNANSWERED, True),
    ],
)
def test_a_volume_that_does_not_open_when_the_vm_is_obtained_tears_the_vm_down(
    world: World, code: int, message: str, again: bool
) -> None:
    """The operation's error says one thing: `retryable` and the message agree, and the pipeline repeats nothing by
    itself, because the wait it is given is above its bound."""
    world.helper_fail["crypt"] = ShellResult(code, b"", False)

    async def body(vms: WorkVms) -> list[str]:
        with pytest.raises(OperationFailed) as refused:
            await vms.request(session(), {"cpus": 4})
        failed = refused.value
        async with vms.deps.db.connection() as conn:
            rows = await (await conn.execute("SELECT id, state, delete_reason FROM runner.workvm")).fetchall()
        [(vm_id, *_ended)] = rows
        assert (failed.code, failed.message) == ("workvm_unavailable", message.format(where=here(str(vm_id))))
        assert (failed.cause, failed.retryable) == ("volume_failed", again)
        assert ("Try again in 5 minutes" in str(failed.message)) is again
        assert failed.retry_after is None if not again else (failed.retry_after or 0.0) > RETRY_AFTER_MAX_S
        return [f"{state} {reason}" for _id, state, reason in rows]

    assert world.run(body) == ["deleted failed"]  # never left assigned to its scope
    assert world.started == []
    assert any("volume_failed" in line for line in world.logs)


def test_a_resumed_vm_opens_its_volume_again_before_any_tool_reads_it(world: World, tmp_path: Path) -> None:
    """After a stop the bind mounts are gone: the first call of any tool, the status and a pack open the volume again
    (`volume_ready`), once per start; a refusal there is the closed answer of each."""
    world.scripts["make test"] = (b"done\n", "exited", 0)

    async def body(vms: WorkVms) -> None:
        started = await vms.call(None, session(), "workvm_exec", {"cpus": 4, "command": "make test"})
        [row] = await records.live(vms.deps.db)
        assert await vms.stop(row, reason="session_paused")
        opened = len(world.volumes)
        await vms.call(None, session(), "workvm_output", {"job_id": started["job_id"]})  # starts it again
        assert len(world.volumes) == opened + 1
        await vms.call(None, session(), "workvm_output", {"job_id": started["job_id"]})
        assert len(world.volumes) == opened + 1  # once per start
        vms.volumes.opened.clear()  # a restarted runner does not know whether the VM restarted meanwhile
        await vms.call(None, session(), "workvm_status", {})
        assert len(world.volumes) == opened + 2
        vms.volumes.opened.clear()
        world.helper.pack = pack_tar({"index.html": b"<html>"})
        await vms.pack_into(session(), "deploy/build", tmp_path / "dir.tar")
        assert len(world.volumes) == opened + 3
        vms.volumes.opened.clear()
        world.helper_fail["crypt"] = ShellResult(jobs.CRYPT_FAILED, b"", False)
        with pytest.raises(CallFailed) as refused:
            await vms.call(None, session(), "workvm_output", {"job_id": started["job_id"]})
        assert refused.value.message == VOLUME_FAILED.format(where=here(row.id))
        with pytest.raises(WorkVmError) as closed:
            await vms.pack_into(session(), "deploy/build", tmp_path / "dir.tar")
        assert closed.value.code == "workvm_volume_failed"
        listed = len([call for call in world.shell_calls if call[1] == "list"])
        with pytest.raises(CallFailed) as unread:  # as for every other tool, never an empty list
            await vms.call(None, session(), "workvm_status", {})
        assert (unread.value.error, unread.value.message) == ("unavailable", VOLUME_FAILED.format(where=here(row.id)))
        assert len([call for call in world.shell_calls if call[1] == "list"]) == listed

    world.run(body)


def hanging(vms: WorkVms, monkeypatch: pytest.MonkeyPatch) -> list[float]:
    """The VM takes the opening of its volume and never answers it; the time each opening was given."""
    kit, given = vms.deps.shell_for, list[float]()

    def shell_for(vm: records.WorkVm) -> Any:
        async def call(argv: Any, **options: Any) -> Any:
            if list(argv[3:4]) == ["crypt"]:
                given.append(float(options["timeout"]))
                await asyncio.Event().wait()
            return await kit(vm)(argv, **options)

        return call

    monkeypatch.setattr(vms.deps, "shell_for", shell_for)
    return given


@pytest.mark.parametrize("tool", ["workvm_status", "workvm_exec"])
def test_a_volume_that_never_answers_is_named_while_the_guest_still_waits(
    world: World, monkeypatch: pytest.MonkeyPatch, tool: str
) -> None:
    """The guest waits 33 s at most. The call gives up in time for it (here after 0.4 s) and names VM and device."""
    monkeypatch.setattr(manager_module, "VOLUME_LEAST", 0.1)
    monkeypatch.setattr(manager_module, "VOLUME_GRACE", 0.1)
    monkeypatch.setattr(manager_module, "GUEST_MAX", 3.3 + (manager_module.LIST_SECONDS if "status" in tool else 0.0))

    async def body(vms: WorkVms) -> None:
        await vms.request(session(), {"cpus": 4})
        [vm] = await records.live(vms.deps.db)
        given = hanging(vms, monkeypatch)
        vms.volumes.opened.clear()
        arguments = {"cpus": 4, "command": "make test"} if tool == "workvm_exec" else {}
        for _ in range(2):  # the guest heard the first one, so the second call asks the VM anew
            began = time.monotonic()
            with pytest.raises(CallFailed) as refused:
                await vms.call(None, session(), tool, arguments)
            assert time.monotonic() - began < 3.3
            assert refused.value.error == "unavailable"
            assert refused.value.message == VOLUME_UNANSWERED.format(where=here(vm.id))
        assert len(given) == 2
        assert all(0.1 <= seconds <= 0.3 for seconds in given)

    world.run(body)
    assert world.started == []


def test_a_volume_failure_the_guest_no_longer_waited_for_is_told_to_the_next_call(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The guest of a call with `wait_seconds` 0 waits 5 s, less than the volume gets. It hears nothing of the call, and
    its next one says why, once and without a word to the VM. The journal answers both, because only it knows what
    arrived; the first call fails in the second the journal keeps for the answer's way (Review 1 of #4660)."""
    monkeypatch.setattr(manager_module, "VOLUME_LEAST", 0.5)
    monkeypatch.setattr(manager_module, "VOLUME_GRACE", 0.1)
    monkeypatch.setattr(journal, "GUEST_MARGIN", 0.8)
    monkeypatch.setattr(journal, "DELIVERY_S", 0.5)
    run = {"cpus": 4, "command": "make test", "wait_seconds": 0}

    async def body(vms: WorkVms) -> None:
        await vms.request(session(), {"cpus": 4})
        [vm] = await records.live(vms.deps.db)
        monkeypatch.setattr(manager_module, "GUEST_MARGIN", manager_module.ANSWER_RESERVE)  # the volume gets 0.5 s
        given, said = hanging(vms, monkeypatch), VOLUME_UNANSWERED.format(where=here(vm.id))
        assert await answered(vms, "workvm_exec", run) == ("timeout", SLOW)
        assert (vms.volumes.unheard[vm.id].message, len(given)) == (said, 1)
        assert await answered(vms, "workvm_exec", run) == ("unavailable", said)  # it arrived, so it is told once
        assert (vms.volumes.unheard, len(given)) == ({}, 1)
        assert await answered(vms, "workvm_exec", run) == ("timeout", SLOW)
        assert (vm.id in vms.volumes.unheard, len(given)) == (True, 2)
        assert await vms.delete(vm, reason="released")
        assert (vms.volumes.unheard, vms.volumes.since, vms.volumes.ended) == ({}, {}, {})

    world.run(body)
    assert world.started == []


async def answered(vms: WorkVms, tool: str, arguments: dict[str, Any], *errors: BaseException) -> tuple[str, str]:
    """The tool error the journal gives the guest of one call, once its work ended too; the guest answers the attempts
    to deliver it with `errors` first."""
    sent, left = list[dict[str, Any]](), list(errors)

    class Guest:
        async def __aenter__(self) -> Guest:
            return self

        async def __aexit__(self, *_exc: object) -> None:
            return None

        async def answer_pending(self, _pending_id: str, answer: dict[str, Any]) -> None:
            sent.append(answer)
            if left:
                raise left.pop(0)

    async def client(_vm: object) -> Guest:
        return Guest()

    env = SimpleNamespace(context=SimpleNamespace(), client=client, log=lambda _line: None)
    calls = journal.Calls(vms)
    calls.spawn(env, cast(Any, None), session(), pending_id="p", tool=tool, arguments=arguments)
    while calls.tasks:
        await asyncio.gather(*calls.tasks)
    return sent[-1]["error"]["error"], sent[-1]["error"]["message"]


def test_a_status_whose_answer_arrived_leaves_nothing_for_the_next_call(world: World) -> None:
    """Review 2 of #4660: after a slow lookup the failure arrived and was kept as well, because the time for the job
    list counted as if the guest had gone."""

    async def body(vms: WorkVms) -> None:
        await vms.request(session(), {"cpus": 4})
        [vm] = await records.live(vms.deps.db)
        vms.volumes.opened.clear()
        world.helper_fail["crypt"] = ShellResult(jobs.CRYPT_FAILED, b"", False)
        said = VOLUME_FAILED.format(where=here(vm.id))
        assert await answered(vms, "workvm_status", {}) == ("unavailable", said)
        assert vms.volumes.unheard == {}
        late = GuestRefused("pending", 404, "not_found")
        assert await answered(vms, "workvm_status", {}, late) == ("unavailable", said)
        kept = vms.volumes.unheard[vm.id]
        assert kept.message == said
        world.helper_fail.clear()
        assert await answered(vms, "workvm_status", {}, late) == ("unavailable", said)
        assert vms.volumes.unheard[vm.id] == kept  # told again, not for longer, and as old as it was
        vms.volumes.unheard[vm.id] = replace(kept, failed=kept.failed - manager_module.UNCLAIMED_SECONDS)
        assert (await vms.call(None, session(), "workvm_status", {}))["workvm"] is not None  # too old
        assert vms.volumes.unheard == {}

    world.run(body)


RUN = {"cpus": 4, "command": "make test"}
LATE = GuestRefused("pending", 404, "not_found")
"""The guest gave up on its call before the answer came."""


async def restarted(vms: WorkVms) -> WorkVms:
    """The work VMs of the next process of the runner, on the same store and devices."""
    await asyncio.gather(*vms.reports.saves)
    return WorkVms(vms.deps)


async def stored(vms: WorkVms) -> list[tuple[Any, ...]]:
    """What the runner's store keeps for the next call, once the writes in flight ended."""
    await asyncio.gather(*vms.reports.saves)
    async with vms.deps.db.connection() as conn:
        cursor = await conn.execute("SELECT workvm_id, kind, message, failed_at FROM runner.workvm_unheard")
        return list(await cursor.fetchall())


async def failed_late(world: World, vms: WorkVms) -> tuple[records.WorkVm, tuple[str, str]]:
    """A VM whose volume did not open for a call that was over by then, and opens again; the call's answer."""
    await vms.request(session(), {"cpus": 4})
    [vm] = await records.live(vms.deps.db)
    world.helper_fail["crypt"] = ShellResult(jobs.CRYPT_FAILED, b"", False)
    said = ("unavailable", VOLUME_FAILED.format(where=here(vm.id)))
    assert await answered(vms, "workvm_exec", RUN, LATE) == said
    world.helper_fail.clear()
    return vm, said


def test_a_volume_failure_no_session_got_is_told_once_after_a_restart(world: World) -> None:
    """The next process tells it before it opens the volume, a third one tells nothing more: the volume opens."""

    async def body(vms: WorkVms) -> None:
        vm, said = await failed_late(world, vms)
        [(workvm_id, kind, message, failed_at)] = await stored(vms)
        assert (workvm_id, kind, message) == (vm.id, "volume", said[1])
        assert timedelta(0) <= world.now - failed_at < timedelta(seconds=30)
        second, opened = await restarted(vms), len(world.volumes)
        assert await answered(second, "workvm_exec", RUN) == said
        assert (len(world.volumes), await stored(second)) == (opened, [])
        third = await restarted(second)
        await third.call(None, session(), "workvm_exec", RUN)
        assert len(world.volumes) == opened + 1

    world.run(body)
    assert len(world.started) == 1
    assert not any("unheard_store_failed" in line for line in world.logs)


def test_the_time_of_a_kept_failure_goes_on_over_a_restart(world: World) -> None:
    """Told by the next process and lost on its way again it is no younger, and after 120 s nobody hears it."""

    async def body(vms: WorkVms) -> None:
        _vm, said = await failed_late(world, vms)
        [before] = await stored(vms)
        second = await restarted(vms)
        world.now += timedelta(seconds=60)
        assert await answered(second, "workvm_exec", RUN, LATE) == said
        [after] = await stored(second)
        assert after[:3] == before[:3]
        assert abs(after[3] - before[3]) < timedelta(seconds=30)
        world.now += timedelta(seconds=61)
        third = await restarted(second)
        await third.call(None, session(), "workvm_exec", RUN)
        assert await stored(third) == []

    world.run(body)
    assert len(world.started) == 1


@pytest.mark.parametrize("by", ["opening", "request", "stop", "deletion"])
def test_a_volume_that_opened_again_leaves_nothing_for_the_next_process(world: World, by: str) -> None:
    """A kept failure never refuses a call of a VM that works again, also when the runner restarts after that."""

    async def body(vms: WorkVms) -> None:
        vm, _said = await failed_late(world, vms)
        assert len(await stored(vms)) == 1
        if by == "opening":
            await vms.open_volume(vm, TASK)
        elif by == "deletion":
            assert await vms.delete(vm, reason="released")
        else:
            if by == "stop":
                assert await vms.stop(vm, reason="session_paused")
            await vms.request(session(), {"cpus": 4})
        assert await stored(vms) == []
        fresh = await restarted(vms)
        await fresh.call(None, session(), "workvm_exec", RUN)

    world.run(body)
    assert len(world.started) == 1


def test_an_opening_of_the_next_process_counts_before_it_read_what_was_left(world: World) -> None:
    """The volume opened again in the next process before that read the store: the row says nothing any more."""

    async def body(vms: WorkVms) -> None:
        vm, _said = await failed_late(world, vms)
        fresh = await restarted(vms)
        fresh.volumes.open(vm.id, time.monotonic())
        await fresh.call(None, session(), "workvm_exec", RUN)
        assert await stored(fresh) == []

    world.run(body)
    assert len(world.started) == 1


def test_a_deletion_before_the_first_read_of_the_store_leaves_nothing(world: World) -> None:
    """Review 2 of #4909: the deletion forgot the VM, and the first read after it took its failure back."""

    async def body(vms: WorkVms) -> None:
        vm, _said = await failed_late(world, vms)
        assert len(await stored(vms)) == 1
        fresh = await restarted(vms)
        assert await fresh.delete(vm, reason="released")
        assert (await stored(fresh), fresh.volumes.unheard) == ([], {})

    world.run(body)
    assert not any("unheard_store_failed" in line for line in world.logs)


@pytest.mark.parametrize("kind", ["volume", "resume"])
def test_a_deletion_during_the_first_read_of_the_store_leaves_nothing(
    world: World, monkeypatch: pytest.MonkeyPatch, kind: str
) -> None:
    """Review 2 of #4944: the read had fetched the failure of the living VM and took it into the memory after the
    deletion forgot the VM, so memory and store agreed on it."""
    monkeypatch.setattr(manager_module, "DEVICE_SECONDS", 30.0)  # the held read must not run out of time

    async def body(vms: WorkVms) -> None:
        await vms.request(session(), {"cpus": 4})
        [vm] = await records.live(vms.deps.db)
        await records.unheard_write(vms.deps.db, [], {(vm.id, kind): ("late", world.now)})
        fresh, kit = await restarted(vms), records.unheard_read
        fetched, release = asyncio.Event(), asyncio.Event()
        seen: list[tuple[str, str]] = []

        async def held(db: Any, **times: Any) -> Any:
            rows = await kit(db, **times)
            seen.extend(rows)
            fetched.set()
            await release.wait()
            return rows

        monkeypatch.setattr(records, "unheard_read", held)
        reading = asyncio.create_task(fresh.reports.save())
        await fetched.wait()
        assert seen == [(vm.id, kind)]
        assert await fresh.delete(vm, reason="released")
        release.set()
        await reading
        assert (await stored(fresh), fresh.volumes.unheard, fresh.resumes.unheard) == ([], {}, {})
        assert fresh.reports.removed == set()

    world.run(body)
    assert not any("unheard_store_failed" in line for line in world.logs)


def test_first_reads_that_fail_keep_no_deleted_vm(world: World, monkeypatch: pytest.MonkeyPatch) -> None:
    """Review 2 of #5113: while the store gave no answer, every deletion stayed in the memory. The next read that
    answers finds the VM deleted."""
    monkeypatch.setattr(manager_module, "DEVICE_SECONDS", 30.0)  # as above

    async def body(vms: WorkVms) -> None:
        vm, _said = await failed_late(world, vms)
        fresh, kit = await restarted(vms), records.unheard_read
        begun, release = asyncio.Event(), asyncio.Event()

        async def broken(*_args: Any, **_times: Any) -> Any:
            begun.set()
            await release.wait()
            raise ConnectionError("no store")

        monkeypatch.setattr(records, "unheard_read", broken)
        reading = asyncio.create_task(fresh.reports.save())
        await begun.wait()
        assert await fresh.delete(vm, reason="released")
        assert fresh.reports.removed == {vm.id}
        release.set()
        await reading
        assert len(await stored(fresh)) == 1
        assert fresh.reports.removed == set()
        fresh.reports.remove(vm.id)  # no read runs: the next one begins after the deletion
        assert fresh.reports.removed == set()
        await stored(fresh)
        monkeypatch.setattr(records, "unheard_read", kit)
        await fresh.reports.save()
        assert (await stored(fresh), fresh.volumes.unheard) == ([], {})

    world.run(body)
    assert any("unheard_store_failed error=ConnectionError" in line for line in world.logs)


@pytest.mark.parametrize("fails", ["once", "whole-call"])
def test_a_first_read_of_the_store_that_fails_is_tried_again(
    world: World, monkeypatch: pytest.MonkeyPatch, fails: str
) -> None:
    """Review 2 of #4909: the call goes on. The next try within it still finds the failure; when none does, the volume
    opens, and a later read drops the failure from before that."""

    async def body(vms: WorkVms) -> None:
        _vm, said = await failed_late(world, vms)
        fresh, kit = await restarted(vms), records.unheard_read

        async def broken(*_args: Any, **_options: Any) -> Any:
            if fails == "once":
                monkeypatch.setattr(records, "unheard_read", kit)
            raise ConnectionError("no store")

        monkeypatch.setattr(records, "unheard_read", broken)
        if fails == "once":
            assert await answered(fresh, "workvm_exec", RUN) == said
        else:
            await fresh.call(None, session(), "workvm_exec", RUN)
            assert len(await stored(fresh)) == 1
            monkeypatch.setattr(records, "unheard_read", kit)
            await fresh.call(None, session(), "workvm_exec", RUN)
        assert (await stored(fresh), fresh.volumes.unheard) == ([], {})

    world.run(body)
    assert len(world.started) == (0 if fails == "once" else 2)
    assert any("unheard_store_failed error=ConnectionError" in line for line in world.logs)


@pytest.mark.parametrize("write", ["in-flight", "slow", "committed-then-lost"])
def test_a_volume_that_opens_while_its_failure_is_written_leaves_nothing(
    world: World, monkeypatch: pytest.MonkeyPatch, write: str
) -> None:
    """Review 1 of #4909: the row was not known to be in the store yet, or its write ended without a clear outcome, so
    the opening that dropped the failure deleted nothing, and the next process refused a VM that works."""

    async def body(vms: WorkVms) -> None:
        kit, begun, release = records.unheard_write, asyncio.Event(), asyncio.Event()

        async def first(db: Any, gone: Any, kept: Any) -> None:
            monkeypatch.setattr(records, "unheard_write", kit)  # only the first write is special
            begun.set()
            if write == "in-flight":
                await release.wait()
            await kit(db, gone, kept)
            if write == "slow":  # until its time is up
                await asyncio.Event().wait()
            if write == "committed-then-lost":
                raise ConnectionError("no answer to the commit")

        monkeypatch.setattr(records, "unheard_write", first)
        vm, _said = await failed_late(world, vms)
        await begun.wait()
        if write == "committed-then-lost":
            assert len(await stored(vms)) == 1
        await vms.open_volume(vm, TASK)
        assert vms.volumes.unheard == {}
        release.set()
        assert await stored(vms) == []
        fresh = await restarted(vms)
        await fresh.call(None, session(), "workvm_exec", RUN)

    world.run(body)
    assert len(world.started) == 1
    assert any("unheard_store_failed" in line for line in world.logs) is (write != "in-flight")


def test_a_store_that_fails_costs_no_call_its_answer(world: World, monkeypatch: pytest.MonkeyPatch) -> None:
    async def fails(*_args: Any, **_options: Any) -> None:
        raise ConnectionError("no store")

    async def body(vms: WorkVms) -> None:
        with monkeypatch.context() as patched:
            patched.setattr(records, "unheard_write", fails)
            vm, said = await failed_late(world, vms)
            assert await stored(vms) == []
            assert vms.volumes.unheard[vm.id].message == said[1]
        assert any("unheard_store_failed error=ConnectionError" in line for line in world.logs)
        await vms.reports.save()  # the next one brings the store to what the memory keeps
        assert len(await stored(vms)) == 1
        assert await answered(vms, "workvm_exec", RUN) == said
        assert await stored(vms) == []

    world.run(body)


def test_only_the_newest_failure_of_a_volume_waits_for_the_next_call(monkeypatch: pytest.MonkeyPatch) -> None:
    """Review 1 of #4712: a failure the session heard left an older one for its next call, and an old one told again
    counted as new, so it outlived an opening that succeeded meanwhile."""
    now = 1000.0
    monkeypatch.setattr(manager_module, "time", SimpleNamespace(monotonic=lambda: now))
    volumes = TaskVolumes()
    old = Unheard("old", 1.0, volumes.fails("vm", 1.0))
    volumes.keep("vm", old)
    assert volumes.unheard == {"vm": old}
    now = 1001.0
    volumes.fails("vm", 0.5)  # heard: it began before the old one and failed after it
    assert volumes.unheard == {}
    volumes.keep("vm", old)  # an answer that failed only now
    assert volumes.unheard == {}
    now = 1002.0
    lost = Unheard("lost", 3.0, volumes.fails("vm", 3.0))
    now = 1003.0
    volumes.open("vm", 2.0)  # began before the try that failed, and succeeded after it: the volume is open
    volumes.keep("vm", lost)
    assert volumes.unheard == {}
    volumes.open("vm", 4.0)
    now = 1004.0
    kept = Unheard("kept", 5.0, volumes.fails("vm", 5.0))
    volumes.keep("vm", kept)
    volumes.fails("vm", 3.5)  # outdated itself
    assert volumes.unheard == {"vm": kept}


def test_a_failure_of_an_opening_from_before_a_successful_one_changes_nothing(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Review 1 of #4660: a hanging opening gave up after a later one succeeded, and the next call was refused although
    the volume was open."""

    async def body(vms: WorkVms) -> None:
        await vms.request(session(), {"cpus": 4})
        [vm] = await records.live(vms.deps.db)
        kit, first = vms.deps.shell_for, asyncio.Event()
        asked, given_up = list[str](), asyncio.Event()

        def shell_for(row: records.WorkVm) -> Any:
            async def call(argv: Any, **options: Any) -> Any:
                if list(argv[3:4]) == ["crypt"]:
                    asked.append("crypt")
                    if len(asked) == 1:
                        first.set()
                        await given_up.wait()
                        return ShellResult(EXIT_TIMEOUT, b"", False)
                return await kit(row)(argv, **options)

            return call

        monkeypatch.setattr(vms.deps, "shell_for", shell_for)
        run = {"cpus": 4, "command": "make test"}
        hangs = asyncio.create_task(answered(vms, "workvm_exec", run, GuestRefused("pending", 404, "not_found")))
        await first.wait()
        await vms.call(None, session(), "workvm_exec", run)
        given_up.set()
        assert (await hangs)[0] == "unavailable"
        assert (vm.id in vms.volumes.opened, vms.volumes.unheard) == (True, {})
        await vms.call(None, session(), "workvm_status", {})
        assert len(asked) == 2

    world.run(body)


def test_a_name_of_the_device_that_never_comes_costs_no_failure_its_code(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Review 2 of #4660: the store that names the device did not answer, and the call lost its answer and its code."""
    assert manager_module.DEVICE_SECONDS < manager_module.VOLUME_GRACE
    monkeypatch.setattr(manager_module, "DEVICE_SECONDS", 0.05)

    async def never(_org_id: str) -> str | None:
        await asyncio.Event().wait()
        return None

    async def body(vms: WorkVms) -> None:
        await vms.request(session(), {"cpus": 4})
        [vm] = await records.live(vms.deps.db)
        monkeypatch.setattr(vms.deps, "device_name", never)
        world.helper_fail["crypt"] = ShellResult(jobs.CRYPT_FAILED, b"", False)
        with pytest.raises(CallFailed) as refused:
            await vms.call(None, session(), "workvm_exec", {"cpus": 4, "command": "make test"})
        assert refused.value.message == VOLUME_FAILED.format(where=here(vm.id))

    world.run(body)


@pytest.mark.parametrize("stopped", [True, False])
@pytest.mark.parametrize(("code", "again"), [(jobs.CRYPT_FAILED, False), (EXIT_TIMEOUT, True)])
def test_a_request_for_a_vm_that_exists_says_that_its_volume_does_not_open(
    world: World, stopped: bool, code: int, again: bool
) -> None:
    """Review 2 of #4639: `workvm.request` answered that the VM runs. The VM stays: the task's files are on it."""

    async def body(vms: WorkVms) -> None:
        made = await vms.request(session(), {"cpus": 4})
        [vm] = await records.live(vms.deps.db)
        if stopped:
            assert await vms.stop(vm, reason="session_paused")
        else:
            vms.volumes.opened.clear()  # a restarted runner
        world.helper_fail["crypt"] = ShellResult(code, b"", False)
        with pytest.raises(OperationFailed) as refused:
            await vms.request(session(), {"cpus": 4})
        said = VOLUME_UNANSWERED if again else VOLUME_FAILED
        assert (refused.value.code, refused.value.cause) == ("workvm_unavailable", "volume_failed")
        assert (refused.value.message, refused.value.retryable) == (said.format(where=here(vm.id)), again)
        assert [(row.id, row.state) for row in await records.live(vms.deps.db)] == [(vm.id, "running")]
        world.helper_fail.clear()
        found = await vms.request(session(), {"cpus": 4})
        assert (found["workvm_id"], found["created"]) == (made["workvm_id"], False)

    world.run(body)


def test_a_volume_that_failed_a_later_call_is_asked_again_by_a_request(world: World) -> None:
    """Review 1 of #4660: the opening of an earlier call still counted, so the request answered that the VM runs."""

    async def body(vms: WorkVms) -> None:
        await vms.request(session(), {"cpus": 4})
        [vm] = await records.live(vms.deps.db)
        assert vm.id in vms.volumes.opened
        world.helper_fail["crypt"] = ShellResult(jobs.CRYPT_FAILED, b"", False)
        with pytest.raises(CallFailed):
            await vms.call(None, session(), "workvm_exec", {"cpus": 4, "command": "make test"})
        with pytest.raises(OperationFailed) as refused:
            await vms.request(session(), {"cpus": 4})
        assert refused.value.message == VOLUME_FAILED.format(where=here(vm.id))

    world.run(body)


@pytest.mark.parametrize("by", ["request", "resume"])
def test_a_kept_volume_failure_does_not_outlive_a_later_opening(world: World, by: str) -> None:
    """Review 1 of #4660: a request that found the volume open, and a stop and start of the VM, left the old message
    for the next call, which was refused although nothing was wrong any more."""

    async def body(vms: WorkVms) -> None:
        await vms.request(session(), {"cpus": 4})
        [vm] = await records.live(vms.deps.db)
        vms.volumes.unheard[vm.id] = Unheard("old", time.monotonic(), time.monotonic())
        if by == "request":
            await vms.request(session(), {"cpus": 4})
        else:
            assert await vms.stop(vm, reason="session_paused")
        await vms.call(None, session(), "workvm_exec", {"cpus": 4, "command": "make test"})
        assert vms.volumes.unheard == {}

    world.run(body)
    assert len(world.started) == 1


def test_a_deleted_vm_leaves_what_the_process_knew_of_its_volume(world: World) -> None:
    async def body(vms: WorkVms) -> None:
        await vms.request(session(), {"cpus": 4})
        [opened] = await records.live(vms.deps.db)
        assert opened.id in vms.volumes.opened
        assert await vms.delete(opened, reason="released")
        assert opened.id not in vms.volumes.opened
        world.helper_fail["crypt"] = ShellResult(jobs.UNKNOWN_COMMAND, b"", False)  # an older image
        await vms.request(session(), {"cpus": 4})
        [plain] = await records.live(vms.deps.db)
        assert plain.id in vms.volumes.plain
        assert await vms.delete(plain, reason="released")
        assert plain.id not in vms.volumes.plain

    world.run(body)


def test_a_vm_of_no_task_opens_no_volume(world: World) -> None:
    async def body(vms: WorkVms) -> None:
        made = await vms.request(session(), {"cpus": 4})
        vm = await records.get(vms.deps.db, str(made["workvm_id"]))
        assert vm is not None
        world.volumes.clear()
        await vms.open_volume(vm, NO_ID)

    world.run(body)
    assert world.volumes == []
