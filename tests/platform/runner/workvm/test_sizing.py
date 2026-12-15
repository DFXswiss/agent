"""The work VM size comes from the script (13-work-vm.md section 2.1, ADR-390): the implicit start of `workvm_exec`,
`workvm.request` with a `command` and `test.run` read the resource declaration of the script before they choose the
VM; a smaller VM of the scope is replaced unless it is in use; every job records the declared need, the size and the
reason, and says so when nothing was declared. Against a migrated store, a fake Lima, a fake job helper and a fake
guest (`kit.py`)."""

from __future__ import annotations

import asyncio
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from agent_runner.github import snapshot
from agent_runner.guestlink.errors import GuestRefused
from agent_runner.operations.extensions import OperationContext, OperationFailed
from agent_runner.store.migrate import migrate
from agent_runner.subagents import guest_features
from agent_runner.workvm import manager as manager_module
from agent_runner.workvm import records, resources
from agent_runner.workvm.manager import CallFailed, WorkVms
from agent_runner.workvm.testrun import Store
from agent_runner.workvm.testrun import TestRuns as Runs

from .kit import VM_ID, World, session

DECLARED = b"#!/bin/bash\n# agent-resources: cpus=8 memory=16GiB\nset -e\n"
LARGE_BODY: dict[str, Any] = {
    "declared": {"cpus": 8, "memory_mib": 16384, "disk_gib": None, "sources": ["ci.sh:2"]},
    "cpus": 8,
    "reason": "declared",
    "message": "Resource declaration ci.sh:2: cpus=8 memory=16GiB - 8 CPU / 16 GiB.",
}
NONE_BODY = {
    "declared": None,
    "cpus": 4,
    "reason": "requested",
    "message": "No resource declaration - 4 CPU / 8 GiB.",
}
ENLARGED = (
    "Resource declaration ci.sh:2: cpus=8 memory=16GiB - the 4 CPU work VM was too small;"
    " a 8 CPU / 16 GiB VM is used instead."
)


@pytest.fixture
def world(runner_dsn: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> World:
    assert migrate(runner_dsn).status == "applied"
    created = World(dsn=runner_dsn, tmp=tmp_path)
    created.workspace = {"ci.sh": DECLARED}
    created.scripts.update({"bash ci.sh": (b"ok\n", "exited", 0), "jest": (b"ok\n", "exited", 0)})

    async def guest_for(env: Any, local: Any) -> Any:
        return created.guest()

    monkeypatch.setattr(snapshot, "guest_for", guest_for)
    return created


async def guest(vms: WorkVms, version: str = "0.25.0") -> None:
    """The workgroup VM of `session()` on a golden with guest `version` (`guest_features.current_guest`)."""
    async with vms.deps.db.connection() as conn:
        await conn.execute(
            "INSERT INTO runner.golden (version, lima_name, claude_version, guest_version, image_digest, state)"
            " VALUES ('g-test', 'golden-test', '2.1.330', %s, 'sha256:x', 'ready')",
            (version,),
        )
        await conn.execute(
            "INSERT INTO runner.vm (id, lima_name, golden_version, state, control_token_hash, cpus, memory_mib)"
            " VALUES (%s, 'wp-t-vm', 'g-test', 'running', 'x', 2, 4096)",
            (VM_ID,),
        )


async def sized_guest(vms: WorkVms) -> None:
    """The workgroup VM of `session()` on a golden whose guest names cores (`guest_features.VM_CPUS`, ADR-1085)."""
    await guest(vms, "1.0.0")
    async with vms.deps.db.connection() as conn:
        await conn.execute("UPDATE runner.golden SET guest_changes = %s", ([guest_features.VM_CPUS.name],))


def run(command: str, **more: Any) -> dict[str, Any]:
    return {"command": command, "sync": "none", **more}


def live(world: World) -> list[Any]:
    return world.run(lambda vms: records.live(vms.deps.db))


def states(world: World) -> list[tuple[str, int, str | None]]:
    return [(body["state"], body["cpus"], body["reason"]) for _, kind, body in world.events if kind == "workvm.state"]


def run_events(world: World) -> list[dict[str, Any]]:
    return [body for _, kind, body in world.events if kind == "workvm.run"]


# -- workvm_exec -------------------------------------------------------------------------------------------------------


def test_an_implicit_start_takes_the_size_the_script_declares(world: World) -> None:
    async def body(vms: WorkVms) -> dict[str, Any]:
        await guest(vms)
        return await vms.call(None, session(), "workvm_exec", run("bash ci.sh"))

    result = world.run(body)
    assert result["resources"] == LARGE_BODY
    [vm] = live(world)
    assert (vm.size, vm.cpus, vm.memory_mib, vm.implicit) == (None, 8, 16384, True)
    assert states(world) == [("starting", 8, None), ("created", 8, None)]
    assert [event["resources"] for event in run_events(world)] == [LARGE_BODY, LARGE_BODY]
    assert world.reads == [(".", ["ci.sh"])]
    assert world.heads == [resources.READ_LIMIT]  # only the bytes a declaration is read from, not a whole binary
    assert world.exports == []  # the declaration is read apart from the mirror
    assert any(line.endswith('cpus=8 reason=declared declared="cpus=8 memory=16GiB"') for line in world.logs)


M5_BODY: dict[str, Any] = {
    "declared": {"cpus": 16, "memory_mib": 49152, "disk_gib": None, "sources": ["ci.sh:2"]},
    "cpus": 16,
    "reason": "declared",
    "message": "Resource declaration ci.sh:2: cpus=16 memory=48GiB - 16 CPU / 48 GiB.",
}


@pytest.mark.parametrize("path", ["call", "request"])
def test_a_declaration_on_an_m5_device_is_recorded_with_the_ram_of_m5(world: World, path: str) -> None:
    """Review 1 of #1085 (ADR-1085 D15): on a device of class M5 a declaration `cpus=16` stands for the 48 GiB of its
    row, not the 32 GiB of 2 GiB per core - in the answer, the job's `resources` and their message, whether the VM is
    obtained by a call (`_call`) or by `workvm.request` (`request`)."""
    world.workspace = {"ci.sh": b"#!/bin/bash\n# agent-resources: cpus=16\nset -e\n"}
    world.settings = manager_module.Settings(**{**world.settings.__dict__, "vm_class": "M5", "max_cpus": 16})

    async def body(vms: WorkVms) -> dict[str, Any]:
        await guest(vms)
        if path == "call":
            return await vms.call(None, session(), "workvm_exec", run("bash ci.sh"))
        return await vms.request(session(), {"command": "bash ci.sh"})

    result = world.run(body)
    assert result["resources"] == M5_BODY
    [vm] = live(world)
    assert (vm.cpus, vm.memory_mib) == (16, 49152)


def test_without_a_declaration_standard_is_used_and_said(world: World) -> None:
    async def body(vms: WorkVms) -> dict[str, Any]:
        await guest(vms)
        return await vms.call(None, session(), "workvm_exec", run("jest", cpus=4))

    result = world.run(body)
    assert result["resources"] == NONE_BODY
    [vm] = live(world)
    assert vm.cpus == 4
    assert run_events(world)[-1]["resources"] == NONE_BODY
    assert any(line.endswith("cpus=4 reason=requested declared=null") for line in world.logs)


def test_a_guest_before_the_contract_gets_no_resources_but_the_job_records_them(world: World) -> None:
    async def body(vms: WorkVms) -> dict[str, Any]:
        await guest(vms, "0.24.0")
        return await vms.call(None, session(), "workvm_exec", run("bash ci.sh"))

    result = world.run(body)
    assert "resources" not in result
    assert run_events(world)[-1]["resources"] == LARGE_BODY


@pytest.mark.parametrize(
    ("script", "message"),
    [
        (
            b"# agent-resources: cpus=8 memory=1GB\n",
            "Invalid resource declaration in ci.sh:1: memory needs the unit MiB or GiB (memory=16GiB)",
        ),
        (
            b"# agent-resources: cpus=12\n",
            "This work VM size is above the limit of the device. The resource declaration ci.sh:1 (cpus=12"
            " memory=24GiB) needs 12 CPU / 24 GiB, more than the largest work VM of the device, 8 CPU / 16 GiB.",
        ),
    ],
)
def test_an_invalid_or_too_large_declaration_is_refused_before_any_vm(
    world: World, script: bytes, message: str
) -> None:
    world.workspace = {"ci.sh": script}

    async def body(vms: WorkVms) -> CallFailed:
        with pytest.raises(CallFailed) as caught:
            await vms.call(None, session(), "workvm_exec", run("bash ci.sh"))
        return caught.value

    failed = world.run(body)
    assert (failed.error, failed.message) == ("params_invalid", message)
    assert live(world) == []
    assert world.started == []


def test_a_smaller_idle_vm_is_replaced_and_the_job_says_it_was_enlarged(world: World) -> None:
    async def body(vms: WorkVms) -> tuple[dict[str, Any], dict[str, Any]]:
        await guest(vms)
        first = await vms.call(None, session(), "workvm_exec", run("jest", cpus=4))
        second = await vms.call(None, session(), "workvm_exec", run("bash ci.sh"))
        return first, second

    first, second = world.run(body)
    assert first["resources"] == NONE_BODY
    assert second["resources"] == {**LARGE_BODY, "reason": "enlarged", "message": ENLARGED}
    # the new VM's /workspace is empty: its first job gets the workspace although it asked for `sync: none`
    assert "synced" not in first
    assert "synced" in second
    assert world.exports == ["."]
    [vm] = live(world)
    assert vm.cpus == 8
    assert ("deleted", 4, "resized") in states(world)
    assert any(line.startswith("runner.workvm resizing") and "needed=8" in line for line in world.logs)
    # a larger VM serves a job that needs less: a VM never shrinks
    world.run(lambda vms: vms.call(None, session(), "workvm_exec", run("jest", cpus=4)))
    assert run_events(world)[-1]["resources"]["message"] == "No resource declaration - 8 CPU / 16 GiB."
    assert [vm.cpus for vm in live(world)] == [8]
    assert world.exports == ["."]  # a later job with `sync: none` is not mirrored


def test_a_vm_a_request_replaced_mirrors_the_workspace_for_its_first_job(world: World) -> None:
    """`workvm.request` replaces a smaller VM: the first job on the new VM says `enlarged` and gets the workspace
    although it asks for `sync: none`; a later job does not."""

    async def body(vms: WorkVms) -> list[dict[str, Any]]:
        await guest(vms)
        await vms.request(session(), {"cpus": 4})
        await vms.request(session(), {"cpus": 8})
        first = await vms.call(None, session(), "workvm_exec", run("jest", cpus=4))
        later = await vms.call(None, session(), "workvm_exec", run("jest", cpus=4))
        return [first, later]

    first, later = world.run(body)
    assert first["resources"]["reason"] == "enlarged"
    assert "synced" in first
    assert later["resources"]["reason"] == "requested"
    assert "synced" not in later
    assert world.exports == ["."]


def test_a_smaller_vm_lima_did_not_delete_holds_the_scope_and_the_call_says_so(world: World) -> None:
    """A deletion Lima did not finish leaves the row `deleting` for the sweep: no larger VM starts beside it."""

    async def body(vms: WorkVms) -> CallFailed:
        await guest(vms)
        await vms.call(None, session(), "workvm_exec", run("jest", cpus=4))
        world.fail.add("delete")
        with pytest.raises(CallFailed) as caught:
            await vms.call(None, session(), "workvm_exec", run("bash ci.sh"))
        return caught.value

    failed = world.run(body)
    assert failed.error == "unavailable"
    assert failed.message.startswith(LARGE_BODY["message"] + " The work VM wvm-")
    assert "could not be removed yet" in failed.message
    assert [(vm.state, vm.cpus) for vm in live(world)] == [("deleting", 4)]


def test_a_larger_start_takes_the_mark_of_the_start_it_cancels(world: World, monkeypatch: pytest.MonkeyPatch) -> None:
    """The start that replaced a smaller VM is cancelled for a larger one: the larger start keeps `enlarged`."""
    monkeypatch.setattr(manager_module, "START_JOIN_SECONDS", 0.05)
    gate = Gate()

    async def body(vms: WorkVms) -> tuple[dict[str, int], dict[str, Any]]:
        await guest(vms)
        vms.deps.base_for = gate.base_for
        vms.deps.sleep = poll
        browse = await vms.call(None, session(), "workvm_browse", {"cpus": 4, "url": "https://example.test/"})
        vms.enlarged[browse["workvm_id"]] = 4  # as if this start replaced a smaller VM
        answer = await vms.call(None, session(), "workvm_exec", run("bash ci.sh"))
        marks = dict(vms.enlarged)
        gate.event.set()
        for start in list(vms.starting.values()):
            await asyncio.wait({start.task})
        return marks, answer

    marks, answer = world.run(body)
    assert marks == {answer["workvm_id"]: 4}
    assert answer["resources"]["reason"] == "enlarged"


def test_the_mark_stays_when_the_first_job_does_not_start(world: World) -> None:
    """The mirror of the first job on a replacement VM fails: the mark stays, so the next job is mirrored and says
    `enlarged`."""

    async def body(vms: WorkVms) -> tuple[CallFailed, dict[str, Any], dict[str, int], dict[str, int]]:
        await guest(vms)
        await vms.request(session(), {"cpus": 4})
        await vms.request(session(), {"cpus": 8})
        world.export_error = GuestRefused("files", 400, "size_exceeded")
        with pytest.raises(CallFailed) as caught:
            await vms.call(None, session(), "workvm_exec", run("jest", cpus=4))
        marks = dict(vms.enlarged)
        world.export_error = None
        retried = await vms.call(None, session(), "workvm_exec", run("jest", cpus=4))
        return caught.value, retried, marks, dict(vms.enlarged)

    failed, retried, marks, after = world.run(body)
    assert failed.error == "unavailable"
    assert list(marks.values()) == [4]
    assert retried["resources"]["reason"] == "enlarged"
    assert "synced" in retried
    assert after == {}


@pytest.mark.parametrize("taken_meanwhile", [False, True])
def test_a_first_job_whose_mirror_outlasts_the_call_starts_on_that_mirror(
    world: World, monkeypatch: pytest.MonkeyPatch, taken_meanwhile: bool
) -> None:
    """HOT-60 with ADR-390: the forced mirror of the first job on a replacement VM outlasts the call. The call answers
    `MIRRORING`, starts nothing and keeps the mark; its repetition (`sync: none`) starts once, on that mirror - also
    when another session's job took the mark meanwhile (review of HOT-60: the repetition then found no mark and ran on
    a /workspace the mirror was still filling)."""
    monkeypatch.setattr(manager_module, "GUEST_MARGIN", 0.0)
    monkeypatch.setattr(manager_module, "ANSWER_RESERVE", 0.0)

    async def body(vms: WorkVms) -> tuple[CallFailed, dict[str, int], dict[str, Any], int, dict[str, int]]:
        await guest(vms)
        await vms.request(session(), {"cpus": 4})
        replaced = await vms.request(session(), {"cpus": 8})
        gate = asyncio.Event()
        mirrors: list[str] = []

        async def slow_push(env: Any, vm: Any, local: Any, root: str) -> dict[str, int]:
            mirrors.append(root)
            await gate.wait()
            return {"files": 1, "bytes": 1, "deleted": 0}

        monkeypatch.setattr(vms, "push", slow_push)
        with pytest.raises(CallFailed) as caught:
            await vms.call(None, session(), "workvm_exec", run("jest", wait_seconds=0.2))
        marks = dict(vms.enlarged)
        if taken_meanwhile:  # another session's first job took the mark and started
            vms.enlarged.pop(replaced["workvm_id"], None)
        asyncio.get_running_loop().call_later(0.05, gate.set)
        again = await vms.call(None, session(), "workvm_exec", run("jest", wait_seconds=0.2))
        return caught.value, marks, again, len(mirrors), dict(vms.enlarged)

    failed, marks, again, mirrors, after = world.run(body)
    assert (failed.error, failed.message) == ("unavailable", manager_module.MIRRORING)
    assert list(marks.values()) == [4]  # nothing started: the mark stays for the repetition
    assert again["synced"] == {"files": 1, "bytes": 1, "deleted": 0}  # it started on the mirror of its first call
    assert mirrors == 1
    assert [spec["command"] for spec in world.started] == ["jest"]
    assert again["resources"]["reason"] == ("requested" if taken_meanwhile else "enlarged")
    assert after == {}


def test_a_main_sessions_own_vm_is_replaced_beside_the_task_vm(world: World) -> None:
    """A main session with its own VM and a task VM: only its own VM is replaced, by a session VM; the task VM stays."""

    async def body(vms: WorkVms) -> dict[str, Any]:
        await guest(vms)
        await vms.request(session(), {"cpus": 4})
        await vms.request(session(), {"cpus": 4, "scope": "session"})
        return await vms.call(None, session(), "workvm_exec", run("bash ci.sh"))

    result = world.run(body)
    assert result["resources"]["reason"] == "enlarged"
    assert sorted((vm.scope, vm.cpus) for vm in live(world)) == [("session", 8), ("task", 4)]


def test_a_repeated_call_joins_the_own_replacement_and_keeps_the_task_vm(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The own VM's larger replacement waits in the capacity queue, so it has no row yet: a repeated call joins it and
    does not replace the task VM."""
    monkeypatch.setattr(manager_module, "START_JOIN_SECONDS", 0.05)

    async def body(vms: WorkVms) -> tuple[list[dict[str, Any]], list[tuple[str, int]]]:
        await guest(vms)
        await vms.request(session(), {"cpus": 4})
        await vms.request(session(), {"cpus": 4, "scope": "session"})
        vms.deps.sleep = poll
        world.free_mib = 1024  # the large replacement does not fit: it waits in the queue without a row
        answers = [await vms.call(None, session(), "workvm_exec", run("bash ci.sh"))]
        answers.append(await vms.call(None, session(), "workvm_exec", run("bash ci.sh")))
        waiting = sorted((vm.scope, vm.cpus) for vm in await records.live(vms.deps.db))
        world.free_mib = 1_000_000
        for start in list(vms.starting.values()):
            await asyncio.wait({start.task})
        return answers, waiting

    (first, second), waiting = world.run(body)
    assert (first["state"], second["state"]) == ("starting", "starting")
    assert first["workvm_id"] == second["workvm_id"]
    assert waiting == [("task", 4)]  # the replacement had no row when the second call came
    assert sorted((vm.scope, vm.cpus) for vm in live(world)) == [("session", 8), ("task", 4)]


def test_a_failed_own_replacement_is_answered_and_keeps_the_task_vm(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The own VM's larger replacement fails while no call waits: the next call answers that failure, once, and does
    not fall back to (or replace) the task VM."""
    monkeypatch.setattr(manager_module, "START_JOIN_SECONDS", 0.05)
    gate = Gate()

    async def body(vms: WorkVms) -> tuple[dict[str, Any], CallFailed]:
        await guest(vms)
        await vms.request(session(), {"cpus": 4})
        await vms.request(session(), {"cpus": 4, "scope": "session"})

        async def broken(slot: int, image: str) -> str:
            await gate.base_for(slot, image)
            raise RuntimeError("clone failed")

        vms.deps.base_for = broken
        vms.deps.sleep = poll
        first = await vms.call(None, session(), "workvm_exec", run("bash ci.sh"))
        gate.event.set()
        for start in list(vms.starting.values()):
            await asyncio.wait({start.task})
        with pytest.raises(CallFailed) as caught:
            await vms.call(None, session(), "workvm_exec", run("bash ci.sh"))
        return first, caught.value

    first, failed = world.run(body)
    assert first["state"] == "starting"
    assert failed.error == "unavailable"
    assert failed.message.startswith("No work VM could be obtained")
    assert [(vm.scope, vm.cpus) for vm in live(world)] == [("task", 4)]


async def fail_own_replacement(vms: WorkVms, gate: Gate) -> Any:
    """A main session with a task VM and its own VM (both standard) whose larger replacement failed while no call
    waited: the failure is kept. Returns the clone of the store (`base_for`) from before."""
    await guest(vms)
    await vms.request(session(), {"cpus": 4})
    await vms.request(session(), {"cpus": 4, "scope": "session"})
    original = vms.deps.base_for

    async def broken(slot: int, image: str) -> str:
        await gate.base_for(slot, image)
        raise RuntimeError("clone failed")

    vms.deps.base_for = broken
    vms.deps.sleep = poll
    assert (await vms.call(None, session(), "workvm_exec", run("bash ci.sh")))["state"] == "starting"
    gate.event.set()
    for start in list(vms.starting.values()):
        await asyncio.wait({start.task})
    return original


def test_the_session_stays_in_its_own_scope_after_the_failure_was_answered(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Review 2 of #441: once the failure was answered, the next call starts the own replacement again; it never falls
    back to the task VM and never replaces it."""
    monkeypatch.setattr(manager_module, "START_JOIN_SECONDS", 0.05)

    async def body(vms: WorkVms) -> None:
        vms.deps.base_for = await fail_own_replacement(vms, Gate())
        with pytest.raises(CallFailed):
            await vms.call(None, session(), "workvm_exec", run("bash ci.sh"))
        await vms.call(None, session(), "workvm_exec", run("bash ci.sh"))
        for start in list(vms.starting.values()):
            await asyncio.wait({start.task})

    world.run(body)
    assert sorted((vm.scope, vm.cpus) for vm in live(world)) == [("session", 8), ("task", 4)]
    [task_vm] = [vm for vm in live(world) if vm.scope == "task"]
    assert not any(f"resizing workvm_id={task_vm.id}" in line for line in world.logs)


def test_every_tool_and_the_status_look_at_the_own_scope_until_the_task_vm_is_requested(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Review 2 of #441: while the own replacement's failure is kept, `workvm_status` shows what the other tools see
    (no VM), not the task VM; a request of the task VM ends the own scope and its kept failure."""
    monkeypatch.setattr(manager_module, "START_JOIN_SECONDS", 0.05)

    async def body(vms: WorkVms) -> tuple[dict[str, Any], CallFailed, dict[str, Any], dict[str, Any]]:
        await fail_own_replacement(vms, Gate())
        status = await vms.call(None, session(), "workvm_status", {})
        with pytest.raises(CallFailed) as caught:
            await vms.call(None, session(), "workvm_sync", {"direction": "to_vm"})
        task_vm = await vms.request(session(), {"cpus": 4})
        await vms.call(None, session(), "workvm_sync", {"direction": "to_vm"})  # it reaches the task VM again
        assert vms.start_failed == {}
        assert vms.own_scope == set()
        return status, caught.value, task_vm, await vms.call(None, session(), "workvm_status", {})

    status, failed, task_vm, after = world.run(body)
    assert status == {"workvm": None, "jobs": []}
    assert failed.error == "not_found"
    assert task_vm["created"] is False
    assert (after["workvm"]["workvm_id"], after["workvm"]["scope"]) == (task_vm["workvm_id"], "task")


def test_requesting_the_task_vm_cancels_the_own_replacement_in_flight(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Review 2 of #452: the task VM is requested while the own replacement still starts; that start is cancelled, so
    it keeps no failure and the session works in the task VM at once."""
    monkeypatch.setattr(manager_module, "START_JOIN_SECONDS", 0.05)
    gate = Gate()

    async def body(vms: WorkVms) -> tuple[dict[str, Any], dict[str, Any], dict[str, Any]]:
        await guest(vms)
        await vms.request(session(), {"cpus": 4})
        await vms.request(session(), {"cpus": 4, "scope": "session"})

        async def broken(slot: int, image: str) -> str:
            await gate.base_for(slot, image)
            raise RuntimeError("clone failed")

        vms.deps.base_for = broken
        vms.deps.sleep = poll
        assert (await vms.call(None, session(), "workvm_exec", run("bash ci.sh")))["state"] == "starting"
        task_vm = await vms.request(session(), {"cpus": 4})
        gate.event.set()
        assert vms.starting == {}
        assert vms.start_failed == {}
        status = await vms.call(None, session(), "workvm_status", {})
        return task_vm, status, await vms.call(None, session(), "workvm_exec", run("jest", cpus=4))

    task_vm, status, job = world.run(body)
    assert status["workvm"]["workvm_id"] == task_vm["workvm_id"]
    assert job.get("exit_code") == 0  # the job ran (in the only live VM, the task VM)
    assert [(vm.scope, vm.cpus) for vm in live(world)] == [("task", 4)]
    assert states(world)[-1] == ("deleted", 8, "released")  # the own start given up, not failed


async def own_standard_start(vms: WorkVms, monkeypatch: pytest.MonkeyPatch) -> tuple[asyncio.Event, str]:
    """After a failed own replacement (answered once), a standard own start in flight that never finishes its clone;
    the teardown of a cancelled start waits for the returned event. Returns it and the start's ID."""
    await fail_own_replacement(vms, Gate())
    with pytest.raises(CallFailed):
        await vms.call(None, session(), "workvm_exec", run("jest", cpus=4))
    vms.deps.base_for = Gate().base_for
    hold = asyncio.Event()
    end_start = vms._end_start

    async def held(shape: Any, *, reason: str = "failed") -> None:
        await hold.wait()
        await end_start(shape, reason=reason)

    monkeypatch.setattr(vms, "_end_start", held)
    starting = await vms.call(None, session(), "workvm_exec", run("jest", cpus=4))
    assert (starting["state"], starting["resources"]["cpus"]) == ("starting", 4)
    return hold, starting["workvm_id"]


async def until_cancelling(vms: WorkVms) -> None:
    while not any(start.task.cancelling() for start in vms.starting.values()):
        await asyncio.sleep(0.01)


def test_a_larger_call_after_the_release_answers_the_cancellation(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Review 2 of #461: the own start is being released when a call needing a larger VM arrives; that call answers the
    cancellation and starts no own VM again."""
    monkeypatch.setattr(manager_module, "START_JOIN_SECONDS", 0.05)

    async def body(vms: WorkVms) -> tuple[dict[str, Any], CallFailed, str]:
        hold, standard = await own_standard_start(vms, monkeypatch)
        releasing = asyncio.create_task(vms.release(session(), {"scope": "session"}))
        await until_cancelling(vms)
        larger = asyncio.create_task(vms.call(None, session(), "workvm_exec", run("bash ci.sh")))
        await asyncio.sleep(0.05)
        hold.set()
        released = await releasing
        with pytest.raises(CallFailed) as caught:
            await larger
        assert vms.starting == {}
        assert vms.own_scope == set()
        return released, caught.value, standard

    released, failed, standard = world.run(body)
    assert released == {"released": True, "workvm_id": standard}
    assert (failed.error, failed.message) == ("unavailable", manager_module.START_CANCELLED)
    assert [(vm.scope, vm.cpus) for vm in live(world)] == [("task", 4)]
    assert states(world)[-1] == ("deleted", 4, "released")


@pytest.mark.parametrize("ending", ["session_ended", "close_task"])
def test_a_larger_call_after_the_session_or_task_ended_starts_nothing(
    world: World, monkeypatch: pytest.MonkeyPatch, ending: str
) -> None:
    """Review 1 of #461 at 87e91dc6: a session end or task close is cancelling the own start when a call needing a
    larger VM arrives; that call answers the cancellation and starts no VM for the ended session or closed task."""
    monkeypatch.setattr(manager_module, "START_JOIN_SECONDS", 0.05)

    async def body(vms: WorkVms) -> CallFailed:
        hold, _ = await own_standard_start(vms, monkeypatch)
        closing: asyncio.Task[Any]
        if ending == "session_ended":
            closing = asyncio.create_task(vms.session_ended(session()))
        else:
            closing = asyncio.create_task(vms.close_task(session().task_id))
        await until_cancelling(vms)
        larger = asyncio.create_task(vms.call(None, session(), "workvm_exec", run("bash ci.sh")))
        await asyncio.sleep(0.05)
        hold.set()
        await closing
        with pytest.raises(CallFailed) as caught:
            await larger
        assert vms.starting == {}
        return caught.value

    failed = world.run(body)
    assert (failed.error, failed.message) == ("unavailable", manager_module.START_CANCELLED)
    assert [vm for vm in live(world) if vm.scope == "session"] == []
    assert ("created", 8, None) not in states(world)


def test_cancelling_a_scope_without_a_start_cancels_nothing(world: World) -> None:
    """`_cancel_starts` of a scope with no start in flight waits for nothing and names no start."""

    async def body(vms: WorkVms) -> list[Any]:
        return list(await vms._cancel_starts([("task", "no-such-task")]))

    assert world.run(body) == []


def test_a_release_during_a_resize_also_ends_the_larger_start(world: World, monkeypatch: pytest.MonkeyPatch) -> None:
    """Review 2 of #461: a call needing a larger VM is resizing the own start when the session releases its own VM;
    the larger start the call begins goes as well (before its countdown began), the resized one keeps `resized`, and
    release names the start it cancelled itself."""
    monkeypatch.setattr(manager_module, "START_JOIN_SECONDS", 0.05)

    async def body(vms: WorkVms) -> tuple[dict[str, Any], CallFailed, str]:
        hold, standard = await own_standard_start(vms, monkeypatch)
        larger = asyncio.create_task(vms.call(None, session(), "workvm_exec", run("bash ci.sh")))
        await until_cancelling(vms)
        releasing = asyncio.create_task(vms.release(session(), {"scope": "session"}))
        await asyncio.sleep(0.05)
        hold.set()
        released = await releasing
        with pytest.raises(CallFailed) as caught:
            await larger
        assert vms.starting == {}
        assert vms.own_scope == set()
        return released, caught.value, standard

    released, failed, standard = world.run(body)
    assert (failed.error, failed.message) == ("unavailable", manager_module.START_CANCELLED)
    assert [(vm.scope, vm.cpus) for vm in live(world)] == [("task", 4)]
    assert states(world)[-1] == ("deleted", 4, "resized")  # the larger start went before its countdown began
    assert released["released"] is True
    assert released["workvm_id"] != standard
    larger = released["workvm_id"]
    assert f"runner.workvm implicit_start_failed workvm_id={larger} scope=session error=cancelled" in world.logs


def test_releasing_the_own_vm_while_it_starts_cancels_it_and_says_released(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Review 1 of #461: `workvm.release` of the own scope while its replacement still starts cancels that start (no
    failure is kept), answers `released` with its ID, records the teardown as `released`, and the session works in the
    task VM again."""
    monkeypatch.setattr(manager_module, "START_JOIN_SECONDS", 0.05)
    gate = Gate()

    async def body(vms: WorkVms) -> tuple[dict[str, Any], dict[str, Any], dict[str, Any], dict[str, Any], str]:
        await guest(vms)
        task_vm = await vms.request(session(), {"cpus": 4})
        await vms.request(session(), {"cpus": 4, "scope": "session"})

        async def broken(slot: int, image: str) -> str:
            await gate.base_for(slot, image)
            raise RuntimeError("clone failed")

        vms.deps.base_for = broken
        vms.deps.sleep = poll
        starting = await vms.call(None, session(), "workvm_exec", run("bash ci.sh"))
        released = await vms.release(session(), {"scope": "session"})
        gate.event.set()
        assert vms.starting == {}
        assert vms.start_failed == {}
        assert vms.own_scope == set()
        status = await vms.call(None, session(), "workvm_status", {})
        job = await vms.call(None, session(), "workvm_exec", run("jest", cpus=4))
        return starting, released, status, job, task_vm["workvm_id"]

    starting, released, status, job, task_vm_id = world.run(body)
    assert starting["state"] == "starting"
    assert released == {"released": True, "workvm_id": starting["workvm_id"]}
    assert status["workvm"]["workvm_id"] == task_vm_id
    assert job.get("exit_code") == 0
    assert [(vm.scope, vm.cpus) for vm in live(world)] == [("task", 4)]
    assert states(world)[-1] == ("deleted", 8, "released")


def test_an_own_scope_ends_with_its_session(world: World, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(manager_module, "START_JOIN_SECONDS", 0.05)

    async def body(vms: WorkVms) -> set[str]:
        await fail_own_replacement(vms, Gate())
        await vms.session_ended(session())
        return vms.own_scope

    assert world.run(body) == set()


def test_two_concurrent_first_jobs_take_the_mark_once(world: World) -> None:
    """Review 2 of #441: of two first jobs on a replacement VM that run at once, only one records `enlarged` and gets
    the forced mirror; the other one is not the first job."""

    async def body(vms: WorkVms) -> tuple[list[dict[str, Any]], dict[str, int], set[str]]:
        await guest(vms)
        await vms.request(session(), {"cpus": 4})
        await vms.request(session(), {"cpus": 8})
        answers = await asyncio.gather(
            vms.call(None, session(), "workvm_exec", run("jest", cpus=4)),
            vms.call(None, session(), "workvm_exec", run("jest", cpus=4)),
        )
        return list(answers), dict(vms.enlarged), set(vms.claimed)

    answers, marks, claimed = world.run(body)
    assert sorted(answer["resources"]["reason"] for answer in answers) == ["enlarged", "requested"]
    assert sorted("synced" in answer for answer in answers) == [False, True]
    assert world.exports == ["."]
    assert (marks, claimed) == ({}, set())


def test_the_replacing_call_records_enlarged_only_through_the_mark(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Review 1 of #452: the call that replaced the own VM joins its start like a concurrent call; when that one claims
    the mark first, the replacing call's job is not the first one either (no second `enlarged`, no second mirror)."""
    gate = Gate()

    async def body(vms: WorkVms) -> list[dict[str, Any]]:
        await guest(vms)
        await vms.request(session(), {"cpus": 4})
        await vms.request(session(), {"cpus": 4, "scope": "session"})
        vms.deps.base_for = gate.base_for
        vms.deps.sleep = poll
        ensure = vms.ensure_running

        async def slow(vm: Any) -> Any:  # the replacing call "A" reaches its job after the other call
            task = asyncio.current_task()
            if task is not None and task.get_name() == "A":
                await asyncio.sleep(0.3)
            return await ensure(vm)

        monkeypatch.setattr(vms, "ensure_running", slow)
        replacing = asyncio.create_task(vms.call(None, session(), "workvm_exec", run("bash ci.sh")), name="A")
        while not vms.starting:
            await asyncio.sleep(0.01)
        other = asyncio.create_task(vms.call(None, session(), "workvm_exec", run("jest", cpus=4)), name="B")
        await asyncio.sleep(0.2)
        gate.event.set()
        return list(await asyncio.gather(replacing, other))

    replacing, other = world.run(body)
    assert (replacing["resources"]["reason"], other["resources"]["reason"]) == ("declared", "enlarged")
    assert ("synced" in replacing, "synced" in other) == (False, True)
    assert world.exports == ["."]


def test_releasing_the_own_vm_ends_the_own_scope(world: World) -> None:
    """Review 1 of #452: a main session that releases its replaced own VM works in the task VM again."""

    async def body(vms: WorkVms) -> tuple[dict[str, Any], set[str]]:
        await guest(vms)
        await vms.request(session(), {"cpus": 4})
        await vms.request(session(), {"cpus": 4, "scope": "session"})
        await vms.call(None, session(), "workvm_exec", run("bash ci.sh"))
        own_scope = set(vms.own_scope)
        await vms.release(session(), {"scope": "session"})
        status = await vms.call(None, session(), "workvm_status", {})
        await vms.call(None, session(), "workvm_exec", run("jest", cpus=4))
        return status, own_scope

    status, own_scope = world.run(body)
    assert own_scope == {session().id}
    assert status["workvm"]["scope"] == "task"
    assert [(vm.scope, vm.cpus) for vm in live(world)] == [("task", 4)]


def test_a_smaller_vm_already_deleted_by_another_call_lets_the_replacement_go_on(world: World) -> None:
    """`delete` answers False because another call removed the VM first: nothing holds the scope, so `_replace`
    does not refuse."""

    async def body(vms: WorkVms) -> None:
        await guest(vms)
        await vms.call(None, session(), "workvm_exec", run("jest", cpus=4))
        [small] = await records.live(vms.deps.db)
        await vms.delete(small, reason="released")
        choice = vms.size_for(resources.parse("cpus=8 memory=16GiB", "ci.sh", 2))
        assert choice is not None
        await vms._replace(small, choice)

    world.run(body)
    assert live(world) == []


def test_a_main_sessions_own_vm_is_replaced_by_an_own_vm(world: World) -> None:
    """A main session that works in its own session VM keeps working in its own one, not in the task VM."""

    async def body(vms: WorkVms) -> dict[str, Any]:
        await guest(vms)
        await vms.request(session(), {"cpus": 4, "scope": "session"})
        return await vms.call(None, session(), "workvm_exec", run("bash ci.sh"))

    result = world.run(body)
    assert result["resources"]["reason"] == "enlarged"
    [vm] = live(world)
    assert (vm.scope, vm.session_id, vm.cpus) == ("session", session().id, 8)


def test_a_second_call_joins_the_own_start_of_a_main_session(world: World, monkeypatch: pytest.MonkeyPatch) -> None:
    """The own session VM's replacement starts cold: a second call joins that start, it begins no task VM."""
    monkeypatch.setattr(manager_module, "START_JOIN_SECONDS", 0.05)
    gate = Gate()

    async def body(vms: WorkVms) -> list[dict[str, Any]]:
        await guest(vms)
        await vms.request(session(), {"cpus": 4, "scope": "session"})
        vms.deps.base_for = gate.base_for
        answers = [await vms.call(None, session(), "workvm_exec", run("bash ci.sh"))]
        answers.append(await vms.call(None, session(), "workvm_browse", {"cpus": 4, "url": "https://example.test/"}))
        gate.event.set()
        for start in list(vms.starting.values()):
            await asyncio.wait({start.task})
        return answers

    first, second = world.run(body)
    assert (first["state"], second["state"]) == ("starting", "starting")
    assert first["workvm_id"] == second["workvm_id"]
    [vm] = live(world)
    assert (vm.id, vm.scope, vm.cpus) == (first["workvm_id"], "session", 8)


def test_the_declaration_of_an_older_guest_is_read_without_head(world: World) -> None:
    """A guest before 0.25.0 refuses `head` (its schema does not know it): the files are read again in full."""
    world.old_guest = GuestRefused("files_export", 400, "request_invalid")

    async def body(vms: WorkVms) -> dict[str, Any]:
        await guest(vms)
        return await vms.call(None, session(), "workvm_exec", run("bash ci.sh"))

    result = world.run(body)
    assert result["resources"] == LARGE_BODY
    assert world.heads == [resources.READ_LIMIT, None]


def test_a_vm_in_use_is_never_marked_deleting(world: World, monkeypatch: pytest.MonkeyPatch) -> None:
    """The busy check runs under the VM's lock before the VM is marked: a running job keeps it as it was."""
    marked: list[str] = []
    update = records.update

    async def recorded(db: Any, workvm_id: str, **fields: Any) -> Any:
        if fields.get("state") == "deleting":
            marked.append(workvm_id)
        return await update(db, workvm_id, **fields)

    monkeypatch.setattr(records, "update", recorded)

    async def body(vms: WorkVms) -> None:
        await guest(vms)
        await vms.call(None, session(), "workvm_exec", run("sleep 600", wait_seconds=0, cpus=4))  # stays running
        with pytest.raises(CallFailed):
            await vms.call(None, session(), "workvm_exec", run("bash ci.sh"))

    world.run(body)
    assert marked == []
    assert [vm.state for vm in live(world)] == ["running"]


def test_a_call_that_begins_while_the_vm_is_marked_keeps_it(world: World, monkeypatch: pytest.MonkeyPatch) -> None:
    """As `stop`: a call counted while the state changed saw the VM running, so it is not deleted."""
    update = records.update
    holder: dict[str, WorkVms] = {}

    async def racing(db: Any, workvm_id: str, **fields: Any) -> Any:
        done = await update(db, workvm_id, **fields)
        if fields.get("state") == "deleting":
            holder["vms"].calls[workvm_id] += 1  # a call began meanwhile
        return done

    monkeypatch.setattr(records, "update", racing)

    async def body(vms: WorkVms) -> CallFailed:
        holder["vms"] = vms
        await guest(vms)
        await vms.call(None, session(), "workvm_exec", run("jest", cpus=4))
        with pytest.raises(CallFailed) as caught:
            await vms.call(None, session(), "workvm_exec", run("bash ci.sh"))
        return caught.value

    failed = world.run(body)
    assert failed.error == "unavailable"
    assert [(vm.state, vm.cpus) for vm in live(world)] == [("running", 4)]
    assert ("deleted", 4, "resized") not in states(world)


def test_a_smaller_vm_with_a_running_job_is_kept_and_the_call_says_why(world: World) -> None:
    async def body(vms: WorkVms) -> CallFailed:
        await guest(vms)
        await vms.call(None, session(), "workvm_exec", run("sleep 600", wait_seconds=0, cpus=4))  # stays running
        with pytest.raises(CallFailed) as caught:
            await vms.call(None, session(), "workvm_exec", run("bash ci.sh"))
        return caught.value

    failed = world.run(body)
    assert failed.error == "unavailable"
    assert failed.message.startswith(LARGE_BODY["message"] + " The work VM wvm-")
    assert "is smaller and still in use" in failed.message
    assert "replaced by a 8 CPU / 16 GiB one." in failed.message
    assert [vm.cpus for vm in live(world)] == [4]


def test_a_smaller_vm_with_a_call_in_progress_stays_as_it_was(world: World) -> None:
    """The check runs under the VM's lock before it is marked `deleting`: a call in progress keeps it as it was and
    nothing is deleted."""

    async def body(vms: WorkVms) -> tuple[CallFailed, str]:
        await guest(vms)
        await vms.call(None, session(), "workvm_exec", run("jest", cpus=4))
        [small] = await records.live(vms.deps.db)
        vms.calls[small.id] += 1  # another call of the scope is in progress
        with pytest.raises(CallFailed) as caught:
            await vms.call(None, session(), "workvm_exec", run("bash ci.sh"))
        current = await records.get(vms.deps.db, small.id)
        assert current is not None
        return caught.value, current.state

    failed, state = world.run(body)
    assert (failed.error, state) == ("unavailable", "running")
    assert "is smaller and still in use" in failed.message
    assert [vm.cpus for vm in live(world)] == [4]
    assert ("deleted", 4, "resized") not in states(world)


def test_a_smaller_vm_that_is_starting_is_not_replaced(world: World) -> None:
    async def body(vms: WorkVms) -> CallFailed:
        await guest(vms)
        small = (await vms.request(session(), {"cpus": 4}))["workvm_id"]
        await records.update(vms.deps.db, small, state="starting")  # started again by another call
        with pytest.raises(CallFailed) as caught:
            await vms.call(None, session(), "workvm_exec", run("bash ci.sh"))
        return caught.value

    failed = world.run(body)
    assert failed.error == "unavailable"
    assert "is smaller and still in use" in failed.message


def test_nothing_is_deleted_before_the_larger_vm_may_start(world: World) -> None:
    """Credit used up, or a size above the device's limit: the smaller VM stays with its disk."""

    async def body(vms: WorkVms) -> tuple[CallFailed, OperationFailed]:
        await guest(vms)
        await vms.call(None, session(), "workvm_exec", run("jest", cpus=4))
        world.exhausted.add(session().org_id)
        with pytest.raises(CallFailed) as call:
            await vms.call(None, session(), "workvm_exec", run("bash ci.sh"))
        world.exhausted.clear()
        with pytest.raises(OperationFailed) as request:
            await vms.request(session(), {"cpus": 12})
        return call.value, request.value

    call, request = world.run(body)
    assert (call.error, call.message) == ("unavailable", manager_module.NO_CREDIT)
    assert (request.code, request.message) == (
        "limit_exceeded",
        f"{manager_module.SIZE_LIMIT} It needs 12 CPU / 24 GiB, more than the largest work VM of the device,"
        " 8 CPU / 16 GiB.",
    )
    assert [vm.cpus for vm in live(world)] == [4]
    assert ("deleted", 4, "resized") not in states(world)


def test_a_smaller_stopped_vm_is_replaced_without_starting_it_again(world: World) -> None:
    async def body(vms: WorkVms) -> dict[str, Any]:
        await guest(vms)
        await vms.call(None, session(), "workvm_exec", run("jest", cpus=4))
        [small] = await records.live(vms.deps.db)
        assert await vms.stop(small, reason="idle")
        return await vms.call(None, session(), "workvm_exec", run("bash ci.sh"))

    result = world.run(body)
    assert result["resources"]["reason"] == "enlarged"
    assert [operation for operation, _slot in world.calls].count("start") == 2  # the two clones, no resume
    assert [vm.cpus for vm in live(world)] == [8]


class Gate:
    """Holds the clone of a cold start until it is opened."""

    def __init__(self) -> None:
        self.event = asyncio.Event()
        self.waiting = 0

    async def base_for(self, slot: int, image: str) -> str:
        self.waiting += 1
        await self.event.wait()
        return image


async def poll(_seconds: float) -> None:
    await asyncio.sleep(0.01)


def test_a_smaller_start_in_flight_is_started_again_larger(world: World, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(manager_module, "START_JOIN_SECONDS", 0.05)
    gate = Gate()

    async def body(vms: WorkVms) -> tuple[dict[str, Any], dict[str, Any]]:
        await guest(vms)
        vms.deps.base_for = gate.base_for
        vms.deps.sleep = poll
        browse = await vms.call(None, session(), "workvm_browse", {"cpus": 4, "url": "https://example.test/"})
        while gate.waiting == 0:
            await asyncio.sleep(0.01)
        answer = await vms.call(None, session(), "workvm_exec", run("bash ci.sh"))
        gate.event.set()
        for start in list(vms.starting.values()):
            await asyncio.wait({start.task})
        return browse, answer

    browse, answer = world.run(body)
    # a browser call runs no script: its start shows the cores it named
    assert (browse["resources"]["declared"], browse["resources"]["reason"]) == (None, "requested")
    assert answer["state"] == "starting"
    assert answer["resources"] == LARGE_BODY
    assert answer["workvm_id"] != browse["workvm_id"]
    [vm] = live(world)
    assert (vm.id, vm.cpus) == (answer["workvm_id"], 8)
    assert any(line.startswith("runner.workvm start_resized") for line in world.logs)
    # the cancelled smaller start ends `resized`, not `failed`
    assert ("deleted", 4, "resized") in states(world)
    assert ("deleted", 4, "failed") not in states(world)
    assert any(line.endswith("error=resized") for line in world.logs if "implicit_start_failed" in line)


def test_a_start_started_again_larger_keeps_its_place_in_the_queue(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    """2026-12-07: a smaller start that waits in the queue is cancelled for a larger one of its scope (ADR-390); the
    larger start continues the place of the smaller one instead of joining at the back, and no place is left once it
    got its VM."""
    monkeypatch.setattr(manager_module, "START_JOIN_SECONDS", 0.05)
    key = ("task", session().task_id)

    async def body(vms: WorkVms) -> list[Any]:
        await guest(vms)
        vms.deps.sleep = poll
        earlier = manager_module.Waiter("earlier")  # a request before it in the queue (a new VM)
        vms.queue.append(earlier)
        await vms.call(None, session(), "workvm_browse", {"cpus": 4, "url": "https://example.test/"})
        while vms.starting[key].ticket is None:  # the smaller start waits in the queue
            await asyncio.sleep(0.01)
        place = vms.places[key]
        await vms.call(None, session(), "workvm_exec", run("bash ci.sh"))
        while (larger := vms.starting[key]).ticket is None or larger.vm.cpus != 8:
            await asyncio.sleep(0.01)
        waiting = [(waiter.ticket == larger.ticket, waiter.since) for waiter in vms.queue]
        continued = vms.places[key] is place and place.kept_until is None
        vms.queue.remove(earlier)
        for start in list(vms.starting.values()):
            await asyncio.wait({start.task})
        return [waiting, place.since, continued, dict(vms.places)]

    waiting, since, continued, places = world.run(body)
    assert waiting == [(False, 0.0), (True, since)]  # behind the earlier request, with the first age of its place
    assert continued is True
    assert places == {}
    assert ("deleted", 4, "resized") in states(world)


def test_enlarged_is_kept_while_the_larger_vm_still_starts(world: World, monkeypatch: pytest.MonkeyPatch) -> None:
    """The replacement starts cold and the call answers `starting`: that answer and the first job on the new VM say
    `enlarged`, also when another tool reaches the new VM first; a later job says `declared`."""
    monkeypatch.setattr(manager_module, "START_JOIN_SECONDS", 0.05)
    gate = Gate()

    async def body(vms: WorkVms) -> list[dict[str, Any]]:
        await guest(vms)
        await vms.call(None, session(), "workvm_exec", run("jest", cpus=4))
        vms.deps.base_for = gate.base_for
        answers = [await vms.call(None, session(), "workvm_exec", run("bash ci.sh"))]
        gate.event.set()
        for start in list(vms.starting.values()):
            await asyncio.wait({start.task})
        await vms.call(None, session(), "workvm_browse", {"cpus": 4, "url": "https://example.test/"})
        answers.append(await vms.call(None, session(), "workvm_exec", run("bash ci.sh")))
        answers.append(await vms.call(None, session(), "workvm_exec", run("bash ci.sh")))
        return answers

    starting, first, later = world.run(body)
    assert starting["state"] == "starting"
    reasons = [answer["resources"]["reason"] for answer in (starting, first, later)]
    assert reasons == ["enlarged", "enlarged", "declared"]
    assert first["resources"]["message"] == ENLARGED


def test_the_enlarged_mark_goes_with_a_larger_start_that_ends(world: World, monkeypatch: pytest.MonkeyPatch) -> None:
    """A larger start that is cancelled or fails, or a replacement VM deleted before its first job, leaves no mark."""
    monkeypatch.setattr(manager_module, "START_JOIN_SECONDS", 0.05)
    gate = Gate()

    async def body(vms: WorkVms) -> list[dict[str, int]]:
        await guest(vms)
        await vms.call(None, session(), "workvm_exec", run("jest", cpus=4))
        vms.deps.base_for = gate.base_for
        await vms.call(None, session(), "workvm_exec", run("bash ci.sh"))
        marks = [dict(vms.enlarged)]
        await vms._cancel_starts(list(vms.starting))
        marks.append(dict(vms.enlarged))
        gate.event.set()
        return marks

    marked, cancelled = world.run(body)
    assert list(marked.values()) == [4]
    assert cancelled == {}


def test_the_enlarged_mark_goes_with_a_failed_start(world: World, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(manager_module, "START_JOIN_SECONDS", 0.05)
    gate = Gate()

    async def body(vms: WorkVms) -> list[dict[str, int]]:
        await guest(vms)
        await vms.call(None, session(), "workvm_exec", run("jest", cpus=4))

        async def broken(slot: int, image: str) -> str:
            await gate.base_for(slot, image)
            raise RuntimeError("clone failed")

        vms.deps.base_for = broken
        await vms.call(None, session(), "workvm_exec", run("bash ci.sh"))
        marks = [dict(vms.enlarged)]
        gate.event.set()
        for start in list(vms.starting.values()):
            await asyncio.wait({start.task})
        marks.append(dict(vms.enlarged))
        return marks

    marked, failed = world.run(body)
    assert list(marked.values()) == [4]
    assert failed == {}


def test_the_enlarged_mark_goes_with_its_deleted_vm(world: World, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(manager_module, "START_JOIN_SECONDS", 0.05)
    gate = Gate()

    async def body(vms: WorkVms) -> list[dict[str, int]]:
        await guest(vms)
        await vms.call(None, session(), "workvm_exec", run("jest", cpus=4))
        vms.deps.base_for = gate.base_for
        await vms.call(None, session(), "workvm_exec", run("bash ci.sh"))
        gate.event.set()
        for start in list(vms.starting.values()):
            await asyncio.wait({start.task})
        marks = [dict(vms.enlarged)]
        [vm] = [vm for vm in await records.live(vms.deps.db) if vm.cpus == 8]
        await vms.delete(vm, reason="released")
        marks.append(dict(vms.enlarged))
        return marks

    marked, deleted = world.run(body)
    assert list(marked.values()) == [4]
    assert deleted == {}


def test_the_starting_answer_of_an_older_guest_has_no_resources(world: World, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(manager_module, "START_JOIN_SECONDS", 0.05)
    gate = Gate()

    async def body(vms: WorkVms) -> dict[str, Any]:
        await guest(vms, "0.11.0")
        vms.deps.base_for = gate.base_for
        answer = await vms.call(None, session(), "workvm_exec", run("bash ci.sh"))
        gate.event.set()
        for start in list(vms.starting.values()):
            await asyncio.wait({start.task})
        return answer

    answer = world.run(body)
    assert answer["state"] == "starting"
    assert "resources" not in answer


def test_how_the_declaration_is_read(world: World) -> None:
    async def body(vms: WorkVms) -> list[Any]:
        await guest(vms)
        found: list[Any] = []
        # paths the guest never exports are not asked for
        found.append((await vms.call(None, session(), "workvm_exec", run(".git/hooks/x.sh", cpus=4)))["resources"])
        # a script the workspace does not have (built in the VM) has no declaration
        found.append((await vms.call(None, session(), "workvm_exec", run("bash missing.sh")))["resources"])
        # a path the guest refuses has no declaration
        world.read_error = GuestRefused("files_export", 400, "path_invalid")
        found.append((await vms.call(None, session(), "workvm_exec", run("bash ci.sh")))["resources"])
        # a guest that cannot be reached fails the call
        world.read_error = GuestRefused("files_export", 503, "unavailable")
        with pytest.raises(CallFailed) as caught:
            await vms.call(None, session(), "workvm_exec", run("bash ci.sh"))
        found.append(caught.value.error)
        return found

    assert world.run(body) == [NONE_BODY, NONE_BODY, NONE_BODY, "unavailable"]
    assert [paths for _directory, paths in world.reads] == [["missing.sh"], ["ci.sh"], ["ci.sh"]]


# -- workvm.request ----------------------------------------------------------------------------------------------------


def test_request_with_a_command_replaces_a_smaller_vm(world: World) -> None:
    async def body(vms: WorkVms) -> tuple[dict[str, Any], dict[str, Any], dict[str, Any]]:
        plain = await vms.request(session(), {"cpus": 4})
        sized = await vms.request(session(), {"command": "bash ci.sh", "cwd": "/workspace"}, env="env")
        again = await vms.request(session(), {"command": "jest", "cpus": 4}, env="env")
        return plain, sized, again

    plain, sized, again = world.run(body)
    assert "resources" not in plain  # a request without a command names no declaration
    assert (sized["created"], sized["cpus"]) == (True, 8)
    assert sized["resources"] == {**LARGE_BODY, "reason": "enlarged", "message": ENLARGED}
    assert (again["created"], again["cpus"]) == (False, 8)
    assert again["resources"]["message"] == "No resource declaration - 8 CPU / 16 GiB."
    assert ("deleted", 4, "resized") in states(world)


def test_request_of_a_larger_size_replaces_a_smaller_vm(world: World) -> None:
    async def body(vms: WorkVms) -> dict[str, Any]:
        await vms.request(session(), {"cpus": 4})
        return await vms.request(session(), {"cpus": 8})

    result = world.run(body)
    assert (result["created"], result["cpus"]) == (True, 8)
    assert [vm.cpus for vm in live(world)] == [8]


def test_request_refusals(world: World) -> None:
    async def body(vms: WorkVms) -> list[tuple[str, bool]]:
        await sized_guest(vms)  # the strict rule of a guest that can name cores (no former default size)
        found: list[tuple[str, bool]] = []
        world.workspace = {"ci.sh": b"# agent-resources: cpus=8 memory=8GiB\n"}
        for params in ({"command": "bash ci.sh"}, {"command": "jest"}, {}):
            with pytest.raises(OperationFailed) as caught:
                await vms.request(session(), params, env="env")
            found.append((caught.value.code, caught.value.retryable))
        world.workspace = {"ci.sh": b"# agent-resources: cpus=12\n"}
        with pytest.raises(OperationFailed) as caught:
            await vms.request(session(), {"command": "bash ci.sh"}, env="env")
        found.append((caught.value.code, caught.value.retryable))
        world.workspace = {"ci.sh": DECLARED}
        # a VM that is starting (or being removed) is not replaced
        small = (await vms.request(session(), {"cpus": 4}))["workvm_id"]
        await records.update(vms.deps.db, small, state="starting")
        with pytest.raises(OperationFailed) as caught:
            await vms.request(session(), {"command": "bash ci.sh"}, env="env")
        found.append((caught.value.code, caught.value.retryable))
        return found

    # a RAM that is not twice the cores, and neither cores nor a declaration: `vm_size_invalid`; 12 cores on a device
    # of at most 8: `limit_exceeded`; a VM in the middle of its start: retryable
    assert world.run(body) == [
        ("vm_size_invalid", False),
        ("vm_size_invalid", False),
        ("vm_size_invalid", False),
        ("limit_exceeded", False),
        ("limit_exceeded", True),
    ]


# -- test.run ----------------------------------------------------------------------------------------------------------


def runs_for(vms: WorkVms) -> Runs:
    return Runs(
        workvms=vms,
        store=Store(db=vms.deps.db, emit=vms.deps.emit, now=vms.deps.now, log=vms.deps.log),
        poll_seconds=0.0,
    )


def ctx(params: dict[str, Any]) -> OperationContext:
    op: Any = SimpleNamespace(id="0193000a-0000-7000-8000-0000000000f1", actor_id=None)
    return OperationContext(context=None, operation=op, session=session(), params=params, data={}, attempt=1, env="env")


@pytest.mark.parametrize(
    ("params", "cpus", "reason"),
    [
        ({"kind": "unit", "command": "bash ci.sh"}, 8, "declared"),
        ({"kind": "unit", "command": "bash ci.sh", "cpus": 8}, 8, "declared"),  # both name 8: the declaration
        ({"kind": "unit", "command": "bash ci.sh", "cpus": 4}, 8, "declared"),
        ({"kind": "unit", "command": "jest", "cpus": 8}, 8, "requested"),
        ({"kind": "unit", "command": "jest", "cpus": 4}, 4, "requested"),
    ],
)
def test_a_test_run_takes_the_size_its_script_declares(
    world: World, params: dict[str, Any], cpus: int, reason: str
) -> None:
    result = world.run(lambda vms: runs_for(vms).execute(ctx(params)))
    assert (result["resources"]["cpus"], result["resources"]["reason"]) == (cpus, reason)
    started, final = [body for _, kind, body in world.events if kind == "test.run"]
    assert started["cpus"] == final["cpus"] == cpus
    assert started["resources"] == final["resources"] == result["resources"]
    assert any(line.startswith("runner.testrun sized") and f"reason={reason}" in line for line in world.logs)


def test_a_test_run_with_an_invalid_declaration_runs_nothing(world: World) -> None:
    world.workspace = {"ci.sh": b"# agent-resources: cpus=8 memory=1GB\n"}

    async def body(vms: WorkVms) -> OperationFailed:
        with pytest.raises(OperationFailed) as caught:
            await runs_for(vms).execute(ctx({"cpus": 4, "kind": "unit", "command": "bash ci.sh"}))
        return caught.value

    failed = world.run(body)
    assert (failed.code, failed.message) == (
        "params_invalid",
        "Invalid resource declaration in ci.sh:1: memory needs the unit MiB or GiB (memory=16GiB)",
    )
    assert world.started == []


# -- older guests ------------------------------------------------------------------------------------------------------


def test_operation_answers_for_older_guests(world: World) -> None:
    answer = {"status": "succeeded", "result": {"run_id": "tr-1", "resources": NONE_BODY, "fork": "x"}}

    async def body(vms: WorkVms) -> list[dict[str, Any]]:
        found = [await guest_features.answer_for(vms.deps.db, VM_ID, answer)]  # an unknown VM: the oldest guest
        await guest(vms, "0.24.0")
        found.append(await guest_features.answer_for(vms.deps.db, VM_ID, answer))
        async with vms.deps.db.connection() as conn:
            await conn.execute("UPDATE runner.golden SET guest_version = '0.25.0'")
        found.append(await guest_features.answer_for(vms.deps.db, VM_ID, answer))
        return found

    oldest, older, current = world.run(body)
    assert oldest == {"status": "succeeded", "result": {"run_id": "tr-1"}}
    assert older == {"status": "succeeded", "result": {"run_id": "tr-1", "fork": "x"}}
    assert current == answer
    assert guest_features.without_resources({"status": "failed", "error": {"code": "x"}}) == {
        "status": "failed",
        "error": {"code": "x"},
    }


def test_a_refused_release_answers_older_guests_without_in_use(world: World) -> None:
    """`in_use` of `workvm.release` (contracts/changes/WORKVM-RELEASE-IN-USE.md): a guest without the change gets the
    refusal as `released: false` only (its contracts refuse the field); a guest with it gets the whole answer."""
    answer = {"status": "succeeded", "result": {"released": False, "workvm_id": "wvm-0123abcd", "in_use": True}}

    async def body(vms: WorkVms) -> list[dict[str, Any]]:
        await guest(vms, "0.40.0")
        found = [await guest_features.answer_for(vms.deps.db, VM_ID, answer)]
        async with vms.deps.db.connection() as conn:
            await conn.execute("UPDATE runner.golden SET guest_changes = %s", ([guest_features.RELEASE_IN_USE.name],))
        found.append(await guest_features.answer_for(vms.deps.db, VM_ID, answer))
        return found

    older, current = world.run(body)
    assert older == {"status": "succeeded", "result": {"released": False, "workvm_id": "wvm-0123abcd"}}
    assert current == answer
    assert guest_features.without_in_use({"status": "failed", "error": {"code": "x"}}) == {
        "status": "failed",
        "error": {"code": "x"},
    }


def test_a_booked_mac_answers_older_guests_with_the_task_scope(world: World) -> None:
    """The scope `workgroup` of a booked Mac (ADR-1106, contracts/changes/ADR-1106.md): a guest without the change gets
    the result of `mac.request` with the scope `task` it knows; a guest with it gets the whole answer."""
    answer = {"status": "succeeded", "result": {"mac_id": "mac-0000000a", "scope": "workgroup", "created": False}}

    async def body(vms: WorkVms) -> list[dict[str, Any]]:
        await guest(vms, "0.40.0")
        found = [await guest_features.answer_for(vms.deps.db, VM_ID, answer)]
        async with vms.deps.db.connection() as conn:
            await conn.execute("UPDATE runner.golden SET guest_changes = %s", ([guest_features.MAC_BOOKING.name],))
        found.append(await guest_features.answer_for(vms.deps.db, VM_ID, answer))
        return found

    older, current = world.run(body)
    assert older["result"] == {"mac_id": "mac-0000000a", "scope": "task", "created": False}
    assert current == answer
    for other in ({"status": "failed", "error": {"code": "x"}}, {"result": {"scope": "workgroup"}}):
        assert guest_features.task_scope(other) == other


def test_a_guest_with_every_change_gets_the_answer_unchanged(world: World) -> None:
    """`answer_for`: a guest that has every gated change (and an answer without a VM, `vm_id` None: the current guest)
    passes every gate - no field is taken away."""
    answer = {
        "status": "succeeded",
        "result": {
            "released": False,
            "workvm_id": "wvm-0123abcd",
            "in_use": True,
            "resources": NONE_BODY,
            "fork": "x",
            "commits": [{"sha": "a" * 40, "verification": {"verified": True, "reason": "valid"}}],
            "written": [],
        },
    }
    changes = [
        guest_features.VERIFICATION.name,
        guest_features.WAITING.name,
        guest_features.SHA256.name,
        guest_features.RELEASE_IN_USE.name,
        guest_features.APP_LOGINS.name,
        guest_features.MAC_BOOKING.name,
    ]

    async def body(vms: WorkVms) -> list[dict[str, Any]]:
        await guest(vms, "0.40.0")
        async with vms.deps.db.connection() as conn:
            await conn.execute("UPDATE runner.golden SET guest_changes = %s", (changes,))
        return [
            await guest_features.answer_for(vms.deps.db, VM_ID, answer),
            await guest_features.answer_for(vms.deps.db, None, answer),
        ]

    assert world.run(body) == [answer, answer]
