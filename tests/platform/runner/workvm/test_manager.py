"""Work VM manager (docs/platform/spec/13-work-vm.md sections 2, 3 and 7) against a migrated store, a fake Lima, a
fake job helper and a fake guest."""

from __future__ import annotations

import asyncio
import contextlib
import errno
import io
import json
import tarfile
import time
from dataclasses import replace
from datetime import timedelta
from functools import partial
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import psycopg
import pytest
from psycopg.rows import dict_row

from agent_runner import vm_size
from agent_runner.admission import CI, DISK, Admission, Verdict
from agent_runner.errors import RunnerError
from agent_runner.github import snapshot
from agent_runner.guestlink.errors import GuestRefused, GuestUnreachable
from agent_runner.operations.extensions import OperationFailed
from agent_runner.vm.lima import LimaError
from agent_runner.workvm import firewall, image, jobs, records, resources, sync, testrun
from agent_runner.workvm import manager as manager_module
from agent_runner.workvm.jobs import ShellResult, WorkVmError
from agent_runner.workvm.manager import NO_ANSWER, NO_LEASE, NO_VM, CallFailed, Waiter, WorkVms, sizes_fit
from agent_runner.workvm.records import Pooled

from .kit import CHILD, ORG, SESSION, START, TASK, TASK_B, VM_ID, WG, Job, World, pack_tar, session


@pytest.fixture
def world(migrated_dsn: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> World:
    created = World(dsn=migrated_dsn, tmp=tmp_path)

    async def guest_for(env: Any, local: Any) -> Any:
        if env == "no-guest":
            raise snapshot.NoGuest
        return created.guest()

    monkeypatch.setattr(snapshot, "guest_for", guest_for)
    return created


def rows(world: World) -> list[dict[str, Any]]:
    with psycopg.connect(world.dsn, autocommit=True, row_factory=dict_row) as conn:
        return list(conn.execute("SELECT id, state, slot, scope, size FROM runner.workvm ORDER BY slot, id"))


async def request(vms: WorkVms, params: dict[str, Any] | None = None, local: Any = None) -> dict[str, Any]:
    """`workvm.request` of 4 cores unless `params` name the cores (every request names them, `vm_size`)."""
    return await vms.request(local or session(), {"cpus": 4, **(params or {})})


# -- request / release -----------------------------------------------------------------------------------------


def test_request_clones_starts_and_returns_the_vm(world: World) -> None:
    result = world.run(request)
    assert result["created"] is True
    assert result["state"] == "running"
    assert (result["scope"], result["cpus"], result["memory_mib"], result["disk_gib"]) == ("task", 4, 8192, 60)
    assert "size" not in result  # a new record names no size name (`vm_size`)
    assert result["workvm_id"].startswith("wvm-")
    assert result["ready_ms"] == 0
    [row] = rows(world)
    assert (row["state"], row["slot"]) == ("running", 0)
    [sets] = world.sets.values()
    first, second = firewall.resolvers()
    assert sets == [
        ".cpus=4",
        '.memory="8GiB"',
        '.disk="60GiB"',
        ".ssh.localPort=47200",
        f'.dns=["{first}","{second}"]',
    ]
    assert any(line.startswith("runner.workvm created") for line in world.logs)


def test_session_scope_gets_its_own_vm_and_its_commands_use_it(world: World) -> None:
    async def body(vms: WorkVms) -> tuple[Any, Any, Any]:
        task_vm = await request(vms)
        own = await request(vms, {"scope": "session", "cpus": 8}, session(CHILD))
        used = await records.for_session(vms.deps.db, task_id=TASK, session_id=CHILD)
        return task_vm, own, used

    task_vm, own, used = world.run(body)
    assert own["workvm_id"] != task_vm["workvm_id"]
    assert own["scope"] == "session"
    assert own["cpus"] == 8
    assert used is not None
    assert used.id == own["workvm_id"]
    assert [row["slot"] for row in rows(world)] == [0, 1]


@pytest.mark.parametrize(
    ("change", "code"),
    [
        ({"cpus": 12}, "limit_exceeded"),  # more cores than the device's `WORKVM_MAX_CPUS` (8)
        ({"cpus": 0}, "vm_size_invalid"),
        ({"cpus": 13}, "vm_size_invalid"),
        ({"cpus": None}, "vm_size_invalid"),
        ({"size": "standard"}, "vm_size_invalid"),
        ({"image": None}, "workvm_unavailable"),
        ({"boundary": False}, "workvm_unavailable"),
        ({"slots": 0}, "workvm_unavailable"),
    ],
)
def test_requests_that_cannot_be_served(world: World, change: dict[str, Any], code: str) -> None:
    params: dict[str, Any] = {key: change.pop(key) for key in ("cpus", "size") if key in change}
    if "slots" in change:
        world.settings = manager_module.Settings(**{**world.settings.__dict__, "slots": 0})
        change.clear()
    for key, value in change.items():
        setattr(world, key, value)
    with pytest.raises(OperationFailed) as caught:
        world.run(lambda vms: request(vms, params))
    assert caught.value.code == code
    assert caught.value.retryable is False


def test_a_failing_boundary_tells_the_session_the_real_reason(world: World) -> None:
    """HOT-57 point 3: without the boundary the sentence names it, says that an update brings it back within minutes
    and that the operator is alerted otherwise; a missing image keeps the general sentence (the volume has its own,
    `test_task_vm_release`)."""
    world.image = None
    with pytest.raises(OperationFailed) as caught:
        world.run(request)
    assert (caught.value.code, caught.value.message) == ("workvm_unavailable", manager_module.NOT_READY)
    world.image = "wp-t-wimg-1"
    world.boundary = False
    with pytest.raises(OperationFailed) as caught:
        world.run(request)
    assert (caught.value.code, caught.value.message) == ("workvm_unavailable", manager_module.NO_BOUNDARY)
    message = manager_module.NO_BOUNDARY
    assert "network boundary of the work VMs does not hold" in message
    assert "back by itself within minutes" in message
    assert "alerts the operator" in message
    assert "do not request one again in a loop" in message
    with pytest.raises(OperationFailed) as caught:
        world.run(lambda vms: vms.obtain_login("0193000a-0000-7000-8000-0000000000f1"))
    assert caught.value.message == manager_module.NO_BOUNDARY
    with pytest.raises(CallFailed) as failed:
        world.run(lambda vms: vms.call(None, session(), "workvm_exec", {"cpus": 4, "command": "true"}))
    assert failed.value.message == f"No work VM could be obtained: {manager_module.NO_BOUNDARY}"

    async def volume_missing(vms: WorkVms) -> tuple[str | None, str | None]:
        async def no() -> bool:
            return False

        vms.deps.volume_ok = no
        return await vms._availability()

    world.boundary = True
    assert world.run(volume_missing) == (None, "volume")


def test_concurrent_requests_each_keep_their_own_reason(world: World) -> None:
    """A request waiting for the boundary check while another one finds no image: each answers with its own reason
    (nothing is kept on the manager between the two)."""
    world.boundary = False

    async def body(vms: WorkVms) -> list[str | None]:
        gate = asyncio.Event()

        async def slow_boundary() -> bool:
            await gate.wait()
            return False

        vms.deps.boundary_ok = slow_boundary
        waiting = asyncio.ensure_future(vms._ready_image())
        await asyncio.sleep(0)
        no_slots = WorkVms(replace(vms.deps, settings=replace(vms.deps.settings, slots=0)))
        messages: list[str | None] = []
        try:
            await no_slots._ready_image()
        except OperationFailed as error:
            messages.append(error.message)
        gate.set()
        try:
            await waiting
        except OperationFailed as error:
            messages.append(error.message)
        return messages

    assert world.run(body) == [manager_module.NOT_READY, manager_module.NO_BOUNDARY]


def test_a_vm_of_a_retired_slot_is_never_taken_up_again(world: World) -> None:
    """HOT-57 point 5: an install with fewer slot accounts left a VM in a slot the device no longer has
    (`Settings.retired`). The runner can no longer act as that account (`workvm install` ended its processes and
    blocks it in the anchor): the restart marks the VM deleted without asking Lima, and no pass touches that slot."""

    async def body(vms: WorkVms) -> list[tuple[str, int]]:
        await request(vms)
        await request(vms, {}, session(CHILD, task_id=TASK_B))  # slot 1
        world.calls.clear()
        retired = replace(vms.deps.settings, slots=1, retired=frozenset({1}))
        fewer = WorkVms(replace(vms.deps, settings=retired))
        await fewer.reconcile()
        await fewer.sweep()
        return list(world.calls)

    calls = world.run(body)
    assert all(slot == 0 for _, slot in calls)
    assert ended(world) == [("running", None), ("deleted", "restart")]
    assert any("runner.workvm slot_retired workvm_id=" in line and line.endswith("slot=1") for line in world.logs)
    assert len(world.instances) == 2  # Lima of the retired account was not asked
    assert [reason for state, reason in world.vm_states() if state == "deleted"] == ["restart"]


def test_a_vm_of_a_slot_beyond_the_count_that_was_not_retired_stays_counted(world: World) -> None:
    """HOT-57: a daemon that started with fewer slots for another reason (an account lookup that failed at the start, a
    larger reserve without a new install) cannot ask Lima as that slot's account, but the VM may still run: it is kept
    `deleting` (its RAM and slot stay counted) instead of being marked deleted, and a daemon that has the slot again
    deletes it."""

    async def body(vms: WorkVms) -> list[tuple[str, int]]:
        await request(vms)
        await request(vms, {}, session(CHILD, task_id=TASK_B))  # slot 1
        world.calls.clear()
        fewer = WorkVms(replace(vms.deps, settings=replace(vms.deps.settings, slots=1)))
        await fewer.reconcile()
        await fewer.sweep()
        await fewer.sweep()
        calls = list(world.calls)
        assert sorted((row["slot"], row["state"]) for row in rows(world)) == [(0, "running"), (1, "deleting")]
        await WorkVms(vms.deps).sweep()  # all slots again
        return calls

    calls = world.run(body)
    assert all(slot == 0 for _, slot in calls)
    assert sum("runner.workvm slot_unavailable workvm_id=" in line for line in world.logs) == 1  # once, not per sweep
    assert sorted((row["slot"], row["state"]) for row in rows(world)) == [(0, "running"), (1, "deleted")]
    assert ("delete", 1) in world.calls


def test_a_vm_beyond_the_count_whose_step_fails_stays_left_over(world: World) -> None:
    """HOT-59: the leftover of a slot beyond the daemon's count whose step fails (here its deletion) stays in `left`,
    the step is logged as failed, and the reconciliation is not done; the VM of the slot it has is taken up."""

    async def body(vms: WorkVms) -> tuple[list[int], bool]:
        await request(vms)
        await request(vms, {}, session(CHILD, task_id=TASK_B))  # slot 1
        fewer = WorkVms(replace(vms.deps, settings=replace(vms.deps.settings, slots=1)))

        async def broken(vm: Any, **kwargs: Any) -> bool:
            raise RuntimeError("down")

        fewer.delete = broken  # type: ignore[method-assign]
        await fewer.reconcile()
        return [vm.slot for vm in fewer.left or ()], fewer.reconciled

    left, reconciled = world.run(body)
    assert (left, reconciled) == ([1], False)
    assert any(line.startswith("runner.workvm step_failed step=reconcile workvm_id=") for line in world.logs)
    assert sorted((row["slot"], row["state"]) for row in rows(world)) == [(0, "running"), (1, "running")]


def test_a_vm_of_a_slot_beyond_the_count_whose_step_failed_stays_left_over(world: World) -> None:
    """HOT-59/HOT-60 review: the take-up of a VM beyond the daemon's slot count fails - it stays the leftover and the
    reconciliation is not done, so the next round tries it again."""

    async def body(vms: WorkVms) -> tuple[bool, list[int]]:
        await request(vms)
        await request(vms, {}, session(CHILD, task_id=TASK_B))  # slot 1
        fewer = WorkVms(replace(vms.deps, settings=replace(vms.deps.settings, slots=1)))

        async def broken(_vm: Any, _statuses: Any, _held: Any, _evidence: Any) -> None:
            raise RuntimeError("once")

        fewer._take_up = broken  # type: ignore[method-assign,assignment]
        await fewer.reconcile()
        return fewer.reconciled, sorted(vm.slot for vm in fewer.left or [])

    assert world.run(body) == (False, [0, 1])
    assert sorted((row["slot"], row["state"]) for row in rows(world)) == [(0, "running"), (1, "running")]


def test_reconcile_lists_a_slot_once_for_all_its_vms(world: World) -> None:
    """A stopped VM and a running one share the only slot: Lima is asked for that slot once, both are taken up."""
    world.settings = replace(world.settings, slots=1)

    async def body(vms: WorkVms) -> None:
        first = await request(vms)
        vm = await records.get(vms.deps.db, first["workvm_id"])
        assert vm is not None
        await vms.stop(vm, reason="idle")
        await request(vms, {}, session(CHILD, task_id=TASK_B))
        world.fail_list = {0}  # each listing of the slot is logged as failed: count them
        await WorkVms(vms.deps).reconcile()

    world.run(body)
    # the left-over VMs once, the orphan sweep once
    assert sum("list_failed slot=0" in line for line in world.logs) == 2
    assert sorted((row["slot"], row["state"]) for row in rows(world)) == [(0, "running"), (0, "stopped")]


def test_the_slot_pass_never_lists_a_retired_slot(world: World) -> None:
    async def body(vms: WorkVms) -> list[tuple[str, int]]:
        await request(vms)
        await request(vms, {}, session(CHILD, task_id=TASK_B))  # slot 1
        world.calls.clear()
        world.fail_list = {0, 1}  # a listing of either slot is logged as failed
        await WorkVms(replace(vms.deps, settings=replace(vms.deps.settings, slots=1))).slot_pass()
        return list(world.calls)

    world.run(body)
    assert any("slot_check_failed slot=0" in line for line in world.logs)
    assert not any("slot_check_failed slot=1" in line for line in world.logs)


def test_a_pool_entry_of_a_retired_slot_is_dropped_without_lima(world: World) -> None:
    pooled(world, size=2)

    async def body(vms: WorkVms) -> int:
        await vms.pool_pass()
        await vms.pool_pass()
        assert sorted(entry.slot for entry in await records.pool(vms.deps.db)) == [0, 1]
        world.calls.clear()
        retired = replace(vms.deps.settings, slots=1, retired=frozenset({1}))
        await WorkVms(replace(vms.deps, settings=retired)).reconcile()
        return len(await records.pool(vms.deps.db))

    assert world.run(body) == 0
    assert ("delete", 1) not in world.calls
    assert ("delete", 0) in world.calls
    assert "runner.workvm pool_slot_retired slot=1" in world.logs


def test_a_pool_entry_of_a_slot_beyond_the_count_is_dropped_without_lima(world: World) -> None:
    pooled(world, size=2)

    async def body(vms: WorkVms) -> None:
        await vms.pool_pass()
        await vms.pool_pass()
        await WorkVms(replace(vms.deps, settings=replace(vms.deps.settings, slots=1))).reconcile()

    world.run(body)
    assert "runner.workvm pool_slot_unavailable slot=1" in world.logs


def test_no_fixed_number_per_task_organization_or_owner(world: World) -> None:
    """ADR-075 addendum 2: one owner and organization get as many VMs as the free resources admit."""
    world.settings = manager_module.Settings(**{**world.settings.__dict__, "slots": 6})

    async def body(vms: WorkVms) -> list[bool]:
        found = [(await request(vms, {}, session(task_id=TASK)))["created"]]
        found.append((await request(vms, {"scope": "session"}, session(CHILD, task_id=TASK)))["created"])
        for index in range(4):  # more than the former 4 per task, 8 per owner would allow together with these
            task = f"0193000a-0000-7000-8000-0000000001{index:02d}"
            found.append((await request(vms, {}, session(task[:-2] + "ff", task_id=task)))["created"])
        return found

    assert world.run(body) == [True] * 6


def test_a_request_waits_in_the_queue_until_capacity_is_free(world: World) -> None:
    world.free_mib = 0

    def free_after_two_polls(w: World) -> None:
        if len(w.sleeps) == 2:
            w.free_mib = 10_000

    world.on_sleep = free_after_two_polls
    result = world.run(request)
    assert result["created"] is True
    assert world.sleeps == [2.0, 2.0]
    assert result["ready_ms"] == 4000
    # Release 44: the request says once why it waits, with the numbers of the admission's refusal (then every 30 s)
    waits = [line for line in world.logs if "admission_wait" in line]
    assert len(waits) == 1
    assert " kind=work waited_s=0 reason=memory free_mib=0 need_mib=" in waits[0]


def test_a_waiting_request_names_its_turn_or_the_missing_slot() -> None:
    """The reason of a wait: its turn in the queue, or no slot, disk or RAM after the idle VMs gave way (no refusal of
    the admission)."""
    lines: list[str] = []
    vms: Any = SimpleNamespace(deps=SimpleNamespace(admission=Admission(), log=lines.append))
    waiter = Waiter("00000000000000ab")
    manager_module.WorkVms._log_wait(vms, waiter, False, 3.0)
    manager_module.WorkVms._log_wait(vms, waiter, True, 31.0)
    waiter.reason = DISK
    manager_module.WorkVms._log_wait(vms, waiter, True, 61.0)
    assert lines == [
        "runner.workvm admission_wait ticket=00000000000000ab kind=work waited_s=3 reason=queue",
        "runner.workvm admission_wait ticket=00000000000000ab kind=work waited_s=31 reason=slot",
        "runner.workvm admission_wait ticket=00000000000000ab kind=work waited_s=61 reason=disk",
    ]


def test_a_request_gives_up_after_the_queue_time(world: World) -> None:
    world.settings = manager_module.Settings(**{**world.settings.__dict__, "slots": 1})

    async def body(vms: WorkVms) -> None:
        first = await request(vms)
        vms.calls[first["workvm_id"]] += 1  # in use: it never gives its slot away
        await request(vms, {}, session(CHILD, task_id=TASK_B))

    with pytest.raises(OperationFailed) as caught:
        world.run(body)
    assert caught.value.code == "timeout"
    assert len(world.sleeps) == 5


def test_a_queued_request_waits_for_the_one_before_it(world: World) -> None:
    async def body(vms: WorkVms) -> int:
        earlier = Waiter("0" * 16)
        vms.queue.append(earlier)

        def leave(w: World) -> None:
            if earlier in vms.queue:
                vms.queue.remove(earlier)

        world.on_sleep = leave
        await request(vms)
        return len(world.sleeps)

    assert world.run(body) == 1


def test_a_taken_slot_is_a_retryable_failure(world: World, monkeypatch: pytest.MonkeyPatch) -> None:
    async def taken(db: Any, vm: Any) -> Any:
        raise RunnerError("workvm_exists")

    monkeypatch.setattr(records, "insert", taken)
    with pytest.raises(OperationFailed) as caught:
        world.run(request)
    assert caught.value.code == "timeout"
    assert caught.value.retryable is True


@pytest.mark.parametrize("failing", ["clone", "start"])
def test_a_vm_that_does_not_start_is_removed(world: World, failing: str) -> None:
    world.fail.add(failing)
    with pytest.raises(OperationFailed) as caught:
        world.run(request)
    assert caught.value.code == "upstream_error"
    assert caught.value.retryable is True
    assert [row["state"] for row in rows(world)] == ["deleted"]
    assert world.instances == {}
    assert any("start_failed" in line for line in world.logs)


def test_a_vm_whose_helper_never_answers_is_removed(world: World) -> None:
    world.helper_fail["list"] = ShellResult(255, b"", False)
    world.fail.add("delete")
    with pytest.raises(OperationFailed):
        world.run(request)
    assert [row["state"] for row in rows(world)] == ["deleting"]  # the sweep deletes it again (KOR-43)
    assert any("delete_failed" in line for line in world.logs)
    # the readiness probes back off to every 2 s (a `limactl shell` each, 2026-12-22): red before, every 0.5 s
    first = world.sleeps.index(0.5)
    polls = world.sleeps[first:]
    assert polls[:3] == [0.5, 1.0, 2.0]
    assert set(polls[3:]) == {2.0}
    assert sum(polls) >= manager_module.READY_TIMEOUT


def test_the_clone_resolves_through_cloudflare(world: World) -> None:
    world.run(request)
    [sets] = world.sets.values()
    first, second = firewall.resolvers()
    assert sets[-1] == f'.dns=["{first}","{second}"]'


def test_release_deletes_the_vm_of_the_scope(world: World) -> None:
    async def body(vms: WorkVms) -> tuple[Any, Any, Any]:
        nothing = await vms.release(session(), {})
        created = await request(vms)
        released = await vms.release(session(), {"scope": "task"})
        return nothing, created, released

    nothing, created, released = world.run(body)
    assert nothing == {"released": False}
    assert released == {"released": True, "workvm_id": created["workvm_id"]}
    assert [row["state"] for row in rows(world)] == ["deleted"]
    assert world.instances == {}
    session_release = world.run(lambda vms: vms.release(session(), {"scope": "session"}))
    assert session_release == {"released": False}


# -- lifecycle -------------------------------------------------------------------------------------------------


# -- tool calls ------------------------------------------------------------------------------------------------


def test_exec_mirrors_the_workspace_runs_and_returns_the_output(world: World) -> None:
    world.workspace = {"a.txt": b"one", "src/b.py": b"print(1)\n"}
    world.scripts["make test"] = (b"x" * 40000 + b"done\n", "exited", 0)

    async def body(vms: WorkVms) -> tuple[dict[str, Any], dict[str, Any], dict[str, Any]]:
        await request(vms)
        first = await vms.call(
            None,
            session(),
            "workvm_exec",
            {
                "cpus": 4,
                "command": "make test",
                "cwd": "/workspace/src",
                "env": [{"name": "CI", "value": "1"}],
                "stdin": "y\n",
                "timeout_seconds": 60,
            },
        )
        second = await vms.call(None, session(), "workvm_exec", {"cpus": 4, "command": "make test"})
        world.workspace = {"a.txt": b"two"}
        third = await vms.call(None, session(), "workvm_exec", {"cpus": 4, "command": "make test"})
        return first, second, third

    first, second, third = world.run(body)
    assert first["state"] == "exited"
    assert first["exit_code"] == 0
    assert first["command"] == "make test"
    assert first["output"].endswith("done\n")
    assert len(first["output"]) == 32768
    assert first["output_bytes"] == 40005
    assert first["output_start"] == 40005 - 32768
    assert first["synced"] == {"files": 2, "bytes": first["synced"]["bytes"], "deleted": 0}
    assert second["synced"]["files"] == 0
    assert second["synced"]["deleted"] == 0
    assert third["synced"]["files"] == 1
    assert third["synced"]["deleted"] == 1
    assert world.started[0] == {
        "command": "make test",
        "env": {"CI": "1"},
        "stdin": "y\n",
        "cwd": "/workspace/src",
        "timeout": "60",
    }
    assert world.started[1]["cwd"] == "/workspace"
    assert world.started[1]["timeout"] == "0"
    assert len(world.helper.applied) == 2  # nothing to send the second time


def guest_version(world: World, version: str) -> None:
    """The session's VM (`kit.VM_ID`) runs a guest of `version` (its golden record)."""
    with psycopg.connect(world.dsn, autocommit=True) as conn:
        conn.execute(
            "INSERT INTO runner.golden (version, lima_name, claude_version, guest_version, image_digest, state)"
            " VALUES ('g1', 'golden-g1', '1', %s, 'sha256:x', 'ready')",
            (version,),
        )
        conn.execute(
            "INSERT INTO runner.vm (id, lima_name, golden_version, state, control_token_hash, cpus, memory_mib)"
            " VALUES (%s, %s, 'g1', 'running', 'x', 1, 1024)",
            (VM_ID, VM_ID),
        )


def test_a_guest_before_the_known_export_gets_full_exports(world: World) -> None:
    guest_version(world, "0.7.0")
    world.workspace = {"a": b"1"}

    async def body(vms: WorkVms) -> None:
        await request(vms)
        await vms.call(None, session(), "workvm_exec", {"cpus": 4, "command": "true"})
        await vms.call(None, session(), "workvm_exec", {"cpus": 4, "command": "true"})

    world.run(body)
    assert world.known == [None, None]


def test_mirror_sends_only_changed_files_across_the_guest_link(world: World) -> None:
    """FIX-02: after the first mirror, the export names the mirrored files as known, so an unchanged workspace
    crosses the guest link as a manifest only and a changed file alone with its content."""
    guest_version(world, "0.12.0")
    world.workspace = {f"repo/f{index}.txt": b"x" * 16384 for index in range(20)}

    async def body(vms: WorkVms) -> list[dict[str, Any]]:
        await request(vms)
        first = await vms.call(None, session(), "workvm_exec", {"cpus": 4, "command": "true"})
        second = await vms.call(None, session(), "workvm_exec", {"cpus": 4, "command": "true"})
        world.workspace = {**world.workspace, "repo/f3.txt": b"changed"}
        third = await vms.call(None, session(), "workvm_exec", {"cpus": 4, "command": "true"})
        return [first["synced"], second["synced"], third["synced"]]

    synced = world.run(body)
    assert [item["files"] for item in synced] == [20, 0, 1]
    assert world.known == [None, 20, 20]
    full, unchanged, one = world.transferred
    assert full > 20 * 16384
    assert unchanged < full // 20  # the manifest, no content
    assert one < full // 20  # the manifest and the one changed file
    pushes = [line for line in world.logs if line.startswith("runner.workvm push ")]
    assert len(pushes) == 3
    assert f"session_id={SESSION}" in pushes[0]
    assert "files=0 bytes=0 deleted=0" in pushes[1]
    for line in pushes:
        assert {"transferred", "export_ms", "apply_ms", "total_ms"} <= {
            part.split("=", 1)[0] for part in line.split() if "=" in part
        }


@pytest.mark.parametrize("refusal", ["request_invalid", "size_exceeded"])
def test_mirror_through_a_guest_without_known_exports_everything(world: World, refusal: str) -> None:
    guest_version(world, "0.12.0")  # a golden record that claims more than the guest knows
    world.workspace = {"a": b"1", "b": b"2"}

    async def body(vms: WorkVms) -> list[int]:
        await request(vms)
        await vms.call(None, session(), "workvm_exec", {"cpus": 4, "command": "true"})
        world.old_guest = GuestRefused("files_export", 400 if refusal == "request_invalid" else 413, refusal)
        world.workspace = {"a": b"1", "b": b"3"}
        second = await vms.call(None, session(), "workvm_exec", {"cpus": 4, "command": "true"})
        return [second["synced"]["files"], second["synced"]["deleted"]]

    assert world.run(body) == [1, 0]
    assert world.known == [None, 2, None]  # refused with known, then the full export
    assert len(world.helper.applied) == 2


def test_an_export_that_leaves_out_a_needed_file_is_repeated_in_full(world: World) -> None:
    guest_version(world, "0.12.0")
    world.workspace = {"a": b"1", "b": b"2"}

    async def body(vms: WorkVms) -> dict[str, Any]:
        await request(vms)
        await vms.call(None, session(), "workvm_exec", {"cpus": 4, "command": "true"})
        world.workspace = {"a": b"1", "b": b"changed"}
        world.also_omit = ["b"]  # a guest that leaves out the changed file
        second = await vms.call(None, session(), "workvm_exec", {"cpus": 4, "command": "true"})
        return dict(second["synced"])

    assert world.run(body)["files"] == 1
    assert world.known == [None, 2, None]
    _root, pushed = world.helper.applied[-1]
    with tarfile.open(fileobj=io.BytesIO(pushed)) as archive:
        assert archive.extractfile("b").read() == b"changed"  # type: ignore[union-attr]


def test_push_export_refuses_an_export_without_the_needed_content(world: World, tmp_path: Path) -> None:
    from .kit import export_tar  # noqa: PLC0415

    exported = tmp_path / "partial.tar"
    exported.write_bytes(export_tar({"a": b"1"}, known=[], also_omit=["a"]))

    async def body(vms: WorkVms) -> str:
        await request(vms)
        vm = await vms._vm_of(session())
        assert vm is not None
        try:
            await vms.push_export(vm, session(), ".", exported)
        except WorkVmError as error:
            return error.code
        return "pushed"

    assert world.run(body) == "workvm_sync_failed"


def test_mirrors_of_one_session_run_one_after_the_other(world: World) -> None:
    """A repeated call while the first mirror still runs waits for it and then sends only what is left."""
    guest_version(world, "0.12.0")
    world.workspace = {"a": b"1", "b": b"2"}

    async def body(vms: WorkVms) -> list[int]:
        await request(vms)
        calls = [vms.call(None, session(), "workvm_sync", {"direction": "to_vm"}) for _ in range(2)]
        first, second = await asyncio.gather(*calls)
        return [first["files"], second["files"]]

    # whichever call takes the lock first mirrors both files; the other then finds nothing left to send
    assert sorted(world.run(body)) == [0, 2]
    assert world.known == [None, 2]
    assert len(world.helper.applied) == 1


def test_exec_without_sync_and_a_failing_start(world: World) -> None:
    async def body(vms: WorkVms) -> dict[str, Any]:
        await request(vms)
        result = await vms.call(None, session(), "workvm_exec", {"cpus": 4, "command": "true", "sync": "none"})
        world.helper_fail["start"] = ShellResult(1, b"", False)
        try:
            await vms.call(None, session(), "workvm_exec", {"cpus": 4, "command": "true", "sync": "none"})
        except CallFailed as failed:
            result["failed"] = failed.error
        return result

    result = world.run(body)
    assert "synced" not in result
    assert result["state"] == "running"
    assert result["failed"] == "unavailable"
    assert world.exports == []


def test_output_kill_and_status(world: World) -> None:
    world.scripts["serve"] = (b"line\n", "running", None)

    async def body(vms: WorkVms) -> tuple[Any, Any, Any, Any]:
        await request(vms)
        started = await vms.call(None, session(), "workvm_exec", {"cpus": 4, "command": "serve", "sync": "none"})
        job = started["job_id"]
        output = await vms.call(None, session(), "workvm_output", {"job_id": job, "offset": 2, "limit": 2})
        killed = await vms.call(None, session(), "workvm_kill", {"job_id": job, "signal": "KILL"})
        status = await vms.call(None, session(CHILD), "workvm_status", {})
        return started, output, killed, status

    started, output, killed, status = world.run(body)
    assert output["output"] == "ne"
    assert output["output_start"] == 2
    assert output["command"] == "serve"
    assert killed["state"] == "killed"
    assert killed["exit_code"] == 143
    assert status["workvm"]["state"] == "running"
    assert (status["workvm"]["cpus"], "size" in status["workvm"]) == (4, False)
    assert status["jobs"][0]["job_id"] == started["job_id"]
    assert status["jobs"][0]["started_at"] == "2023-11-14T22:13:20.000Z"


def test_unknown_jobs_and_invalid_answers(world: World) -> None:
    async def body(vms: WorkVms) -> list[str]:
        await request(vms)
        errors = []
        for arguments in ({"job_id": "j-000000000000"},):
            try:
                await vms.call(None, session(), "workvm_output", arguments)
            except CallFailed as failed:
                errors.append(failed.error)
        world.helper_fail["wait"] = ShellResult(0, b"garbage", False)
        try:
            await vms.call(None, session(), "workvm_output", {"job_id": "j-000000000000"})
        except CallFailed as failed:
            errors.append(failed.error)
        return errors

    assert world.run(body) == ["not_found", "unavailable"]


def test_sync_to_vm_of_a_path_and_from_vm(world: World) -> None:
    world.workspace = {"repos/o/r/a.py": b"old", "repos/o/r/keep.env": b"local", "other.txt": b"x"}

    async def body(vms: WorkVms) -> tuple[Any, Any, Any]:
        await request(vms)
        whole = await vms.call(None, session(), "workvm_sync", {"direction": "to_vm"})
        part = await vms.call(None, session(), "workvm_sync", {"direction": "to_vm", "path": "repos/o/r"})
        world.helper.pack = pack_tar({"a.py": b"new", "b.py": b"added"}, excluded=["keep.env"])
        back = await vms.call(None, session(), "workvm_sync", {"direction": "from_vm", "path": "repos/o/r"})
        return whole, part, back

    whole, part, back = world.run(body)
    assert whole == {
        "direction": "to_vm",
        "path": None,
        "files": 3,
        "bytes": whole["bytes"],
        "deleted": 0,
        "skipped": 0,
    }
    assert part["path"] == "repos/o/r"
    assert part["files"] == 2
    # HOT-60: applied below /workspace/repos/o/r with names relative to it, never /workspace/repos/o/r/repos/o/r/...
    root, pushed = world.helper.applied[-1]
    assert root == "repos/o/r"
    with tarfile.open(fileobj=io.BytesIO(pushed)) as archive:
        names = sorted(member.name for member in archive if member.isfile())
    assert names == [".workvm-deletions.json", "a.py", "keep.env"]
    assert back["direction"] == "from_vm"
    assert back["path"] == "repos/o/r"
    assert (back["files"], back["deleted"]) == (2, 0)
    assert back["skipped"] >= 1
    [(directory, data, replace)] = world.imports
    assert directory == "repos/o/r"
    assert replace is True
    with tarfile.open(fileobj=io.BytesIO(data)) as archive:
        contents = {m.name: archive.extractfile(m).read() for m in archive if m.isfile()}  # type: ignore[union-attr]
    assert contents == {"a.py": b"new", "b.py": b"added", "keep.env": b"local"}


def test_from_vm_into_a_new_directory_and_its_errors(world: World) -> None:
    async def body(vms: WorkVms) -> list[str]:
        await request(vms)
        world.helper.pack = pack_tar({"shot.png": b"\x89PNG"})
        world.export_error = GuestRefused("files", 404, "not_found")
        result = await vms.call(None, session(), "workvm_sync", {"direction": "from_vm", "path": "out"})
        assert result["files"] == 1
        errors = []
        for arguments, setup in (
            ({"direction": "from_vm"}, None),
            ({"direction": "from_vm", "path": "out"}, ("helper", ShellResult(1, b"", False))),
            ({"direction": "from_vm", "path": "out"}, ("truncated", ShellResult(0, b"", True))),
            ({"direction": "to_vm", "path": "bad"}, ("export", GuestRefused("files", 400, "path_invalid"))),
            ({"direction": "to_vm"}, ("export", GuestRefused("files", 400, "size_exceeded"))),
            ({"direction": "to_vm"}, ("export", GuestUnreachable("files"))),
            ({"direction": "from_vm", "path": "out"}, ("import", GuestRefused("files", 400, "path_invalid"))),
            ({"direction": "from_vm", "path": "out"}, ("import", GuestRefused("files", 413, "size_exceeded"))),
            ({"direction": "from_vm", "path": "out"}, ("import", GuestUnreachable("files"))),
        ):
            world.helper_fail.pop("pack", None)
            world.export_error = GuestRefused("files", 404, "not_found")
            world.import_error = None
            if setup is not None:
                kind, value = setup
                if kind in ("helper", "truncated"):
                    world.helper_fail["pack"] = value  # type: ignore[assignment]
                elif kind == "export":
                    world.export_error = value  # type: ignore[assignment]
                else:
                    world.import_error = value  # type: ignore[assignment]
            try:
                await vms.call(None, session(), "workvm_sync", arguments)
            except CallFailed as failed:
                errors.append(f"{failed.error}:{failed.message[:12]}")
        return errors

    assert world.run(body) == [
        "params_invalid:from_vm need",
        "unavailable:The work VM ",
        "unavailable:The work VM ",
        "params_invalid:The path is ",
        "unavailable:The files ar",
        "unavailable:The workspac",
        "params_invalid:The path is ",
        "unavailable:The files ar",
        "unavailable:The workspac",
    ]


def test_pack_into_writes_the_pack_of_a_directory_for_an_operation(world: World, tmp_path: Path) -> None:
    """`cloudflare.pages_deploy` takes the files of a directory of the session's VM (ADR-524): the helper's pack tar
    lands in the given file and nothing reaches the workspace; without a running VM, or when the helper fails or the
    pack is cut off, it is a closed `WorkVmError`."""
    out = tmp_path / "dir.tar"

    async def body(vms: WorkVms) -> list[tuple[str, str | None]]:
        errors = []
        try:
            await vms.pack_into(session(), "deploy/build", out)
        except WorkVmError as error:
            errors.append((error.code, error.name))
        await request(vms)
        world.helper.pack = pack_tar({"index.html": b"<html>"})
        await vms.pack_into(session(), "deploy/build", out)
        assert list(sync.read_pack(out).files) == ["index.html"]
        assert world.imports == []
        refused = ShellResult(jobs.PACK_TOO_LARGE, b"", False)  # the helper's own refusal of its entries or bytes
        for failed in (ShellResult(1, b"", False), ShellResult(0, b"", True), ShellResult(1, b"", True), refused):
            world.helper_fail["pack"] = failed
            try:
                await vms.pack_into(session(), "deploy/build", out)
            except WorkVmError as error:
                errors.append((error.code, error.name))
        return errors

    # a pack cut off at `SYNC_LIMIT` is `workvm_sync_too_large` (as in `sync`), also when the helper failed for the cut
    assert world.run(body) == [
        ("workvm_not_running", None),
        ("workvm_sync_failed", None),
        ("workvm_sync_too_large", "size_exceeded"),
        ("workvm_sync_too_large", "size_exceeded"),
        ("workvm_sync_too_large", "size_exceeded"),
    ]


def test_a_failing_apply_and_a_missing_guest(world: World) -> None:
    world.workspace = {"a": b"1"}

    async def body(vms: WorkVms) -> list[str]:
        await request(vms)
        errors = []
        world.helper_fail["apply"] = ShellResult(1, b"", False)
        try:
            await vms.call(None, session(), "workvm_sync", {"direction": "to_vm"})
        except CallFailed as failed:
            errors.append(failed.error)
        world.helper_fail.clear()
        for direction in ("to_vm", "from_vm"):
            world.helper.pack = pack_tar({})
            try:
                await vms.call("no-guest", session(), "workvm_sync", {"direction": direction, "path": "x"})
            except CallFailed as failed:
                errors.append(failed.error)
        return errors

    assert world.run(body) == ["unavailable", "unavailable", "unavailable"]


def test_a_job_missing_from_the_list_has_no_label(world: World) -> None:
    async def body(vms: WorkVms) -> str:
        created = await request(vms)
        vm = await records.get(vms.deps.db, created["workvm_id"])
        assert vm is not None
        world.helper.jobs["j-111111111111"] = Job(command="other")
        return await vms._label(vm, "j-000000000000")

    assert world.run(body) == ""


def test_a_second_request_returns_the_existing_vm(world: World) -> None:
    """A VM that is large enough is returned; a smaller one is replaced by one of the requested size (ADR-390), a VM
    never shrinks."""

    async def body(vms: WorkVms) -> tuple[dict[str, Any], dict[str, Any], dict[str, Any], str]:
        first = await request(vms)
        again = await request(vms)
        larger = await request(vms, {"cpus": 8})
        smaller = await request(vms, {"cpus": 4})
        await records.update(vms.deps.db, larger["workvm_id"], state="starting")
        try:
            await request(vms)
        except WorkVmError as error:
            return first, again, larger | {"kept": smaller["workvm_id"]}, error.code
        return first, again, larger, ""

    first, again, larger, code = world.run(body)
    assert again["created"] is False
    assert again["workvm_id"] == first["workvm_id"]
    assert again["cpus"] == 4
    assert (larger["created"], larger["cpus"]) == (True, 8)
    assert larger["workvm_id"] != first["workvm_id"]
    assert larger["kept"] == larger["workvm_id"]  # the larger VM serves a request for less
    assert code == "workvm_gone"


def test_ensure_running_accepts_only_running_vms(world: World) -> None:
    async def body(vms: WorkVms) -> list[str]:
        created = await request(vms)
        vm = await records.get(vms.deps.db, created["workvm_id"])
        assert vm is not None
        assert (await vms.ensure_running(vm)).state == "running"
        codes = []
        for state in ("starting", "deleted"):
            await records.update(vms.deps.db, vm.id, state=state)
            try:
                await vms.ensure_running(vm)
            except WorkVmError as error:
                codes.append(error.code)
        return codes

    assert world.run(body) == ["workvm_gone", "workvm_gone"]


def test_idle_pass_stops_only_idle_vms_without_running_jobs(world: World) -> None:
    """ADR-059 addendum 4: an idle VM is stopped (slot and RAM free, disk kept), never one with a running job."""

    async def body(vms: WorkVms) -> list[list[str]]:
        created = await request(vms)
        first = await vms.idle_pass()
        world.now += timedelta(seconds=601)
        world.scripts["sleep 100"] = (b"", "running", None)
        await vms.call(
            None, session(), "workvm_exec", {"cpus": 4, "command": "sleep 100", "sync": "none", "wait_seconds": 0}
        )
        world.now += timedelta(seconds=601)
        busy = await vms.idle_pass()
        world.helper.jobs.clear()
        world.helper_fail["list"] = ShellResult(1, b"", False)  # an unreadable job list counts as no job
        stopped = await vms.idle_pass()
        vm = await records.get(vms.deps.db, created["workvm_id"])
        assert vm is not None
        assert vm.state == "stopped"
        assert await records.used_slots(vms.deps.db) == set()
        return [first, busy, stopped]

    first, busy, stopped = world.run(body)
    assert first == []
    assert busy == []
    assert len(stopped) == 1
    assert world.vm_states() == [("created", None), ("stopped", "idle")]
    assert ("stop", 0) in world.calls
    assert not any(operation == "delete" for operation, _ in world.calls)
    assert sum("runner.workvm job_lost job_id=" in line for line in world.logs) == 1


def test_the_base_of_a_retired_image_is_deleted_unless_a_vm_still_names_it(world: World) -> None:
    """HOT-60 review: `image build` retires superseded work images, and the orphan pass deletes each slot's clone base
    of such an image (`image.base_suffix`); the base of an image a live VM still names stays, so does the current one.
    A failed delete is logged and tried again in the next pass; a base is never counted as an orphan."""
    old, busy = "wp-t-wimg-old", "wp-t-wimg-busy"
    bases = {name: "wp-t-" + image.base_suffix(name) for name in (old, busy, "wp-t-wimg-1")}

    async def body(vms: WorkVms) -> tuple[int, int]:
        await request(vms)
        vm = (await records.live(vms.deps.db))[0]
        await records.update(vms.deps.db, vm.id, image=busy)
        async with vms.deps.db.connection() as conn:
            for name in (old, busy):
                await conn.execute(
                    "INSERT INTO runner.workvm_image (name, state, built_at) VALUES (%s, 'retired', %s)", (name, START)
                )
        assert await records.retired_images(vms.deps.db) == [busy, old]
        world.fail = {"delete"}
        world.instances.update(dict.fromkeys(bases.values(), "Stopped"))
        world.slot_of.update(dict.fromkeys(bases.values(), vm.slot))  # a slot without a VM keeps no base at all
        failed = await vms._delete_orphans("sweep")
        assert bases[old] in world.instances
        world.fail = set()
        async with vms._base_lock(vm.slot):  # a clone of the slot in flight: the base goes after it
            sweep = asyncio.create_task(vms._delete_orphans("sweep"))
            await asyncio.sleep(0.2)
            assert not sweep.done()
            assert bases[old] in world.instances
        return failed, await sweep

    assert world.run(body) == (0, 0)
    assert bases[old] not in world.instances
    assert {bases[busy], bases["wp-t-wimg-1"]} <= set(world.instances)
    assert any(line.startswith("runner.workvm base_delete_failed slot=0 ") for line in world.logs)
    assert sum(line.startswith("runner.workvm base_deleted slot=") for line in world.logs) == 1
    assert not any("orphan_deleted" in line for line in world.logs)


def test_reconcile_takes_up_the_vms_of_the_sessions_and_deletes_only_orphans(world: World) -> None:
    """HOT-42: a restart of the runner keeps the work VMs of the sessions with their files and jobs."""

    async def body(vms: WorkVms) -> None:
        await request(vms)
        await request(vms, {}, session(CHILD, task_id=TASK_B))
        world.instances["wp-t-wvm-orphan"] = "Running"
        world.instances["wp-t-other"] = "Running"
        fresh = WorkVms(vms.deps)
        await fresh.reconcile()

    world.run(body)
    assert [row["state"] for row in rows(world)] == ["running", "running"]
    assert "wp-t-wvm-orphan" not in world.instances
    assert len(world.instances) == 3  # both VMs and the foreign instance
    assert any("orphan_deleted" in line for line in world.logs)
    assert sum("runner.workvm adopted workvm_id=" in line and "state=running" in line for line in world.logs) == 2
    assert not [state for state, _reason in world.vm_states() if state == "deleted"]


async def _call(vms: WorkVms, *, tool: str, arguments: dict[str, Any]) -> Any:
    return await vms.call(None, session(), tool, arguments)


def test_calls_without_a_vm(world: World) -> None:
    status = world.run(lambda vms: vms.call(None, session(), "workvm_status", {}))
    assert status == {"workvm": None, "jobs": []}
    for tool, arguments in (("workvm_output", {"job_id": "j-000000000000"}), ("workvm_sync", {"direction": "to_vm"})):
        with pytest.raises(CallFailed) as caught:
            world.run(partial(_call, tool=tool, arguments=arguments))
        assert (caught.value.error, caught.value.message) == ("not_found", NO_VM)


def test_exec_whose_mirror_outlasts_the_call_starts_nothing_and_the_mirror_goes_on(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    """HOT-60: the guest answered `timeout` while the mirror went on, and the command started afterwards unseen (a
    repetition ran it twice). Now the call answers in time that nothing started, and the mirror finishes for the
    next call."""
    monkeypatch.setattr(manager_module, "GUEST_MARGIN", 0.0)
    monkeypatch.setattr(manager_module, "ANSWER_RESERVE", 0.0)

    async def body(vms: WorkVms) -> tuple[CallFailed, int, int, int, list[str], dict[str, Any]]:
        created = await request(vms)
        release = asyncio.Event()
        mirrored: list[str] = []
        began: list[str] = []

        async def slow_push(env: Any, vm: Any, local: Any, root: str) -> dict[str, int]:
            began.append(root)
            await release.wait()
            mirrored.append(root)
            return {"files": 3, "bytes": 30, "deleted": 0}

        monkeypatch.setattr(vms, "push", slow_push)
        with pytest.raises(CallFailed) as caught:
            await vms.call(None, session(), "workvm_exec", {"cpus": 4, "command": "make test", "wait_seconds": 0.2})
        waiting = len(vms.mirrors.background)
        in_progress = vms.calls[created["workvm_id"]]  # the mirror keeps the VM from an idle stop
        with pytest.raises(CallFailed):  # a repetition during the mirror joins it, nothing is queued again
            await vms.call(None, session(), "workvm_exec", {"cpus": 4, "command": "make test", "wait_seconds": 0.2})
        started_mirrors = len(began)
        release.set()
        while vms.mirrors.background:
            await asyncio.sleep(0)
        again = await vms.call(None, session(), "workvm_exec", {"cpus": 4, "command": "make test", "wait_seconds": 0.2})
        return caught.value, waiting, in_progress, started_mirrors, mirrored, again

    failed, waiting, in_progress, started_mirrors, mirrored, again = world.run(body)
    assert (failed.error, failed.message) == ("unavailable", manager_module.MIRRORING)
    assert (waiting, in_progress, started_mirrors) == (1, 1, 1)
    # review of HOT-60: the repetition starts its command on the mirror that ended, no new export (which could outlast
    # every repetition)
    assert mirrored == ["."]
    assert [spec["command"] for spec in world.started] == ["make test"]  # only the repetition started it
    assert again["synced"] == {"files": 3, "bytes": 30, "deleted": 0}
    assert any(line.startswith("runner.workvm push_continues") for line in world.logs)


def test_a_cancelled_mirror_leaves_nothing_for_a_repetition(world: World, monkeypatch: pytest.MonkeyPatch) -> None:
    """A mirror cancelled after its call answered MIRRORING (the daemon stops): it counts as a call no more and keeps
    no result; the repetition mirrors anew."""
    monkeypatch.setattr(manager_module, "GUEST_MARGIN", 0.0)
    monkeypatch.setattr(manager_module, "ANSWER_RESERVE", 0.0)

    async def body(vms: WorkVms) -> tuple[int, int, int, int, int]:
        created = await request(vms)
        gate = asyncio.Event()
        count: list[str] = []

        async def push(env: Any, vm: Any, local: Any, root: str) -> dict[str, int]:
            count.append(root)
            if len(count) == 1:
                await gate.wait()
            return {"files": 1, "bytes": 1, "deleted": 0}

        monkeypatch.setattr(vms, "push", push)
        with pytest.raises(CallFailed):
            await vms.call(None, session(), "workvm_exec", {"cpus": 4, "command": "make test", "wait_seconds": 0.2})
        (mirror,) = vms.mirrors.background
        mirror.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await mirror
        await asyncio.sleep(0)  # its done callback
        after = (len(vms.mirrors.background), len(vms.mirrors.unclaimed), vms.calls[created["workvm_id"]])
        await vms.call(None, session(), "workvm_exec", {"cpus": 4, "command": "make test", "wait_seconds": 0.2})
        return *after, len(vms.mirrors.pushing), len(count)

    assert world.run(body) == (0, 0, 0, 0, 2)


def test_a_repetition_that_joins_a_mirror_starts_its_command_on_it(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Review of HOT-60: a repetition that waited for the running mirror then started a new full export of its own;
    when every export outlasts the budget, the command never started. Now it starts on the mirror it joined."""
    monkeypatch.setattr(manager_module, "GUEST_MARGIN", 0.0)
    monkeypatch.setattr(manager_module, "ANSWER_RESERVE", 0.0)

    async def body(vms: WorkVms) -> tuple[int, dict[str, Any]]:
        await request(vms)
        exports: list[str] = []

        async def export_of_0_3_s(env: Any, vm: Any, local: Any, root: str) -> dict[str, int]:
            exports.append(root)
            await asyncio.sleep(0.3)
            return {"files": 1, "bytes": 1, "deleted": 0}

        monkeypatch.setattr(vms, "push", export_of_0_3_s)
        with pytest.raises(CallFailed):  # a budget of 0.2 s: the first call answers MIRRORING
            await vms.call(None, session(), "workvm_exec", {"cpus": 4, "command": "make test", "wait_seconds": 0.2})
        again = await vms.call(None, session(), "workvm_exec", {"cpus": 4, "command": "make test", "wait_seconds": 0.2})
        return len(exports), again

    exports, again = world.run(body)
    assert exports == 1
    assert again["synced"] == {"files": 1, "bytes": 1, "deleted": 0}
    assert [spec["command"] for spec in world.started] == ["make test"]


@pytest.mark.parametrize(
    ("second", "keep_seconds", "exports"),
    [
        ("make test", 120.0, 1),  # the repetition takes the mirror that ended
        ("make lint", 120.0, 2),  # another command never runs on an older copy: a mirror of its own
        ("make test", 0.0, 2),  # too old: a mirror of its own
    ],
)
def test_only_a_recent_repetition_takes_a_mirror_that_ended(
    world: World, monkeypatch: pytest.MonkeyPatch, second: str, keep_seconds: float, exports: int
) -> None:
    """Review 2 of HOT-60: any later `workvm_exec` took the ended mirror for 300 s and ran on files older than the
    session's edits."""
    monkeypatch.setattr(manager_module, "GUEST_MARGIN", 0.0)
    monkeypatch.setattr(manager_module, "ANSWER_RESERVE", 0.0)
    monkeypatch.setattr(manager_module, "UNCLAIMED_SECONDS", keep_seconds)

    async def body(vms: WorkVms) -> tuple[int, int]:
        await request(vms)
        count: list[str] = []
        release = asyncio.Event()

        async def push(env: Any, vm: Any, local: Any, root: str) -> dict[str, int]:
            count.append(root)
            if len(count) == 1:
                await release.wait()
            await asyncio.sleep(0.01)
            return {"files": len(count), "bytes": 1, "deleted": 0}

        monkeypatch.setattr(vms, "push", push)
        with pytest.raises(CallFailed):
            await vms.call(None, session(), "workvm_exec", {"cpus": 4, "command": "make test", "wait_seconds": 0.2})
        release.set()
        while vms.mirrors.background:
            await asyncio.sleep(0)
        await asyncio.sleep(0.01)  # older than a keep time of 0
        await vms.call(None, session(), "workvm_exec", {"cpus": 4, "command": second, "wait_seconds": 0.2})
        return len(count), len(vms.mirrors.unclaimed)

    assert world.run(body) == (exports, 0)  # a taken or expired result is gone either way


def test_an_older_mirror_never_serves_another_command(world: World, monkeypatch: pytest.MonkeyPatch) -> None:
    """Review 2 of HOT-60 (follow-up): `make test` answered MIRRORING, `make lint` began a mirror of its own, the first
    mirror ended - a later `make lint` took the first mirror's result and ran without the session's edits."""
    monkeypatch.setattr(manager_module, "GUEST_MARGIN", 0.0)
    monkeypatch.setattr(manager_module, "ANSWER_RESERVE", 0.0)

    async def body(vms: WorkVms) -> int:
        await request(vms)
        first = asyncio.Event()
        count: list[str] = []

        async def push(env: Any, vm: Any, local: Any, root: str) -> dict[str, int]:
            count.append(root)
            if len(count) == 1:
                await first.wait()  # only the mirror of `make test` outlasts its call
            return {"files": len(count), "bytes": 1, "deleted": 0}

        monkeypatch.setattr(vms, "push", push)
        with pytest.raises(CallFailed):
            await vms.call(None, session(), "workvm_exec", {"cpus": 4, "command": "make test", "wait_seconds": 0.2})
        await vms.call(
            None, session(), "workvm_exec", {"cpus": 4, "command": "make lint", "wait_seconds": 0.2}
        )  # mirror 2
        first.set()  # the older mirror ends after the newer one
        while vms.mirrors.background:
            await asyncio.sleep(0)
        await vms.call(None, session(), "workvm_exec", {"cpus": 4, "command": "make lint", "wait_seconds": 0.2})
        await vms.call(None, session(), "workvm_exec", {"cpus": 4, "command": "make test", "wait_seconds": 0.2})
        return len(count)

    # every later call mirrors anew: the older result is not kept once a later mirror began
    assert world.run(body) == 4


def test_a_repetition_that_joins_a_running_mirror_drops_a_stale_result(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The join path removes an older unclaimed result, so no later call takes it."""
    monkeypatch.setattr(manager_module, "GUEST_MARGIN", 0.0)
    monkeypatch.setattr(manager_module, "ANSWER_RESERVE", 0.0)

    async def body(vms: WorkVms) -> int:
        created = await request(vms)
        key = (created["workvm_id"], SESSION)
        vms.mirrors.unclaimed[key] = ({"files": 9, "bytes": 9, "deleted": 0}, time.monotonic() - 1000, "make test")
        gate = asyncio.Event()

        async def push(env: Any, vm: Any, local: Any, root: str) -> dict[str, int]:
            await gate.wait()
            return {"files": 1, "bytes": 1, "deleted": 0}

        monkeypatch.setattr(vms, "push", push)
        with pytest.raises(CallFailed):
            await vms.call(None, session(), "workvm_exec", {"cpus": 4, "command": "make test", "wait_seconds": 0.2})
        vms.mirrors.unclaimed[key] = ({"files": 9, "bytes": 9, "deleted": 0}, time.monotonic(), "make test")
        asyncio.get_running_loop().call_later(0.05, gate.set)
        await vms.call(None, session(), "workvm_exec", {"cpus": 4, "command": "make test", "wait_seconds": 0.2})
        return len(vms.mirrors.unclaimed)

    assert world.run(body) == 0


def test_a_work_image_of_other_sources_raises_the_alarm_until_a_current_one_is_ready(world: World) -> None:
    """HOT-60: HOT-45 changed the image's sources, the work image of 2026-11-25 stayed in use, and nothing said so."""
    world.image = "wp-t-wimg-20261125-20f7d8"  # a name before HOT-60: no source tag
    world.image_tag = "0123456789ab"

    async def body(vms: WorkVms) -> tuple[int, int, int]:
        await vms.reconcile()  # the daemon's start names it
        first = (await vms.slot_state()).image_outdated
        second = (await vms.slot_state()).image_outdated
        await records.set_image(vms.deps.db, "wp-t-wimg-20261202-0123456789ab", "ready", START + timedelta(days=7))
        return first, second, (await vms.slot_state()).image_outdated

    assert world.run(body) == (1, 1, 0)
    alarms = [line for line in world.logs if line.startswith("runner.alert workvm_image_outdated")]
    assert alarms == [
        "runner.alert workvm_image_outdated image=wp-t-wimg-20261125-20f7d8 image_tag=none source_tag=0123456789ab:"
        " rebuild it with `agent-runner workvm image build`"
    ]  # once per image, not per look


def test_without_an_own_source_tag_the_image_is_not_compared(world: World) -> None:
    world.image = "wp-t-wimg-20261125-20f7d8"
    assert world.run(lambda vms: vms.slot_state()).image_outdated == 0
    assert not any("workvm_image_outdated" in line for line in world.logs)


def test_exec_obtains_a_vm_implicitly(world: World) -> None:
    result = world.run(
        lambda vms: vms.call(None, session(), "workvm_exec", {"cpus": 4, "command": "true", "sync": "none"})
    )
    assert result["state"] == "running"
    assert world.vm_states() == [("created", None)]
    assert [vm.implicit for vm in world.run(lambda vms: records.live(vms.deps.db))] == [True]
    world.boundary = False
    with pytest.raises(CallFailed) as caught:
        world.run(
            lambda vms: vms.call(None, session(CHILD, task_id=TASK_B), "workvm_exec", {"cpus": 4, "command": "true"})
        )
    assert caught.value.error == "unavailable"
    assert "No work VM could be obtained" in caught.value.message


def test_without_the_hub_lease_exec_and_browse_are_refused_and_the_other_tools_go_on(world: World) -> None:
    """ADR-087 section 4: no command with internet egress, and no implicit VM, after the failover time without hub."""
    held = [False]

    async def body(vms: WorkVms) -> tuple[list[str], dict[str, Any]]:
        vms.deps.hub_lease = lambda: held[0]
        refused: list[str] = []
        for tool, arguments in (
            ("workvm_exec", {"cpus": 4, "command": "true"}),
            ("workvm_browse", {"cpus": 4, "url": "https://x.test"}),
        ):
            with pytest.raises(CallFailed) as caught:
                await vms.call(None, session(), tool, arguments)
            assert caught.value.message == NO_LEASE
            refused.append(caught.value.error)
        assert await records.live(vms.deps.db) == []  # no implicit VM was started
        status = await vms.call(None, session(), "workvm_status", {})
        held[0] = True
        await vms.call(None, session(), "workvm_exec", {"cpus": 4, "command": "true", "sync": "none"})
        return refused, status

    refused, status = world.run(body)
    assert refused == ["unavailable", "unavailable"]
    assert status == {"workvm": None, "jobs": []}
    assert sum("lease_lost" in line for line in world.logs) == 2
    assert len(rows(world)) == 1


def test_the_lease_is_held_by_default(world: World) -> None:
    assert world.run(lambda vms: asyncio.sleep(0, vms.deps.hub_lease())) is True


def ended(world: World) -> list[tuple[str, str | None]]:
    """`(state, delete_reason)` of every row by slot (the order in which the VMs of a test were made)."""
    with psycopg.connect(world.dsn, autocommit=True) as conn:
        found = conn.execute("SELECT state, delete_reason FROM runner.workvm ORDER BY slot, id").fetchall()
    return [(str(state), reason) for state, reason in found]


def test_reconcile_judges_only_the_vms_left_over_from_before(world: World) -> None:
    async def body(vms: WorkVms) -> None:
        first = await request(vms)
        fresh = WorkVms(vms.deps)
        left = await fresh.left_over()
        await request(vms, {}, session(CHILD, task_id=TASK_B))  # obtained while the test runs were reconciled
        gone = await records.get(vms.deps.db, first["workvm_id"])
        assert gone is not None
        del world.instances[gone.lima_name]  # its instance did not survive the restart: it goes
        await fresh.reconcile(left)

    world.run(body)
    assert ended(world) == [("deleted", "restart"), ("running", None)]
    assert len(world.instances) == 1


def test_reconcile_after_a_restart_keeps_stopped_vms_and_settles_the_rest(world: World) -> None:
    """HOT-42: a stopped VM keeps its disk, a VM whose instance stopped with the device is taken up as stopped, one
    being stopped is settled by its instance, a start the restart cut off goes."""

    async def body(vms: WorkVms) -> None:
        ids = [
            (await request(vms, {}, session(f"0193000a-0000-7000-8000-0000000000d{n}", task_id=task)))["workvm_id"]
            for n, task in enumerate(("0193000a-0000-7000-8000-0000000000e1", "0193000a-0000-7000-8000-0000000000e2",
                                      "0193000a-0000-7000-8000-0000000000e3", "0193000a-0000-7000-8000-0000000000e4"))
        ]  # fmt: skip
        vm = [await records.get(vms.deps.db, workvm_id) for workvm_id in ids]
        assert all(row is not None for row in vm)
        await vms.stop(vm[0], reason="session_paused")  # type: ignore[arg-type]
        world.instances[vm[1].lima_name] = "Stopped"  # type: ignore[union-attr]
        await records.update(vms.deps.db, ids[2], state="stopping")
        await records.update(vms.deps.db, ids[3], state="starting")
        await WorkVms(vms.deps).reconcile()

    world.settings = replace(world.settings, slots=4)
    world.run(body)
    assert ended(world) == [("stopped", None), ("stopped", None), ("running", None), ("deleted", "restart")]
    assert [reason for state, reason in world.vm_states() if state == "stopped"] == ["session_paused"]


def test_reconcile_keeps_the_vms_of_a_slot_lima_cannot_list(world: World) -> None:
    async def body(vms: WorkVms) -> None:
        await request(vms)
        world.fail_list = {0}
        await WorkVms(vms.deps).reconcile()

    world.run(body)
    assert [row["state"] for row in rows(world)] == ["running"]
    assert any(line.endswith("state=running instance=unknown") for line in world.logs)


def test_status_while_starting_and_with_unreadable_jobs(world: World) -> None:
    async def body(vms: WorkVms) -> tuple[Any, Any]:
        created = await request(vms)
        world.helper_fail["list"] = ShellResult(1, b"", False)
        unreadable = await vms.call(None, session(), "workvm_status", {})
        await records.update(vms.deps.db, created["workvm_id"], state="deleting")
        deleting = await vms.call(None, session(), "workvm_status", {})
        return unreadable, deleting

    unreadable, deleting = world.run(body)
    assert unreadable["jobs"] == []
    assert unreadable["workvm"]["state"] == "running"
    assert deleting["workvm"]["state"] == "stopping"
    assert deleting["jobs"] == []


def test_a_call_to_a_vm_that_is_going_away(world: World) -> None:
    async def body(vms: WorkVms) -> str:
        created = await request(vms)
        await records.update(vms.deps.db, created["workvm_id"], state="deleting")
        try:
            await vms.call(None, session(), "workvm_exec", {"cpus": 4, "command": "true", "sync": "none"})
        except CallFailed as failed:
            return failed.error
        return ""

    assert world.run(body) == "unavailable"


def test_neither_a_work_vm_nor_its_jobs_are_written_as_events(world: World) -> None:
    """ADR-3022: work VMs are not logged. No event names the VM or a job of it; the daemon keeps an open job until it
    is seen ended, and its answers and log lines stay."""
    world.scripts["make"] = (b"ok\n", "running", None)

    async def body(vms: WorkVms) -> dict[str, Any]:
        await request(vms)
        started = await vms.call(None, session(), "workvm_exec", {"cpus": 4, "command": "make", "sync": "none"})
        job = world.helper.jobs[started["job_id"]]
        await vms.call(None, session(), "workvm_output", {"job_id": started["job_id"], "wait_seconds": 0})
        assert vms.job_sessions() == {SESSION}
        job.state, job.exit_code = "exited", 2
        await vms.idle_pass()  # settles the open run
        assert vms.job_sessions() == set()
        ended = await vms.call(None, session(), "workvm_output", {"job_id": started["job_id"]})
        await vms.release(session(), {})
        return ended

    ended = world.run(body)
    assert (ended["state"], ended["exit_code"]) == ("exited", 2)
    assert world.vm_states() == [("created", None), ("deleted", "released")]
    assert world.events == []


def test_deleting_a_vm_that_is_not_running_and_one_already_gone(world: World) -> None:
    async def body(vms: WorkVms) -> None:
        created = await request(vms)
        vm = await records.update(vms.deps.db, created["workvm_id"], state="starting")
        assert vm is not None
        await vms.delete(vm, reason="failed")
        await vms.delete(vm, reason="failed")  # already deleted: nothing happens

    world.run(body)
    assert [row["state"] for row in rows(world)] == ["deleted"]
    assert [state for state, _reason in world.vm_states()].count("deleted") == 1


def test_teardown_records_finished_and_unreadable_runs(world: World) -> None:
    world.scripts["a"] = (b"", "running", None)
    world.scripts["b"] = (b"", "running", None)

    async def body(vms: WorkVms) -> None:
        await request(vms)
        first = await vms.call(None, session(), "workvm_exec", {"cpus": 4, "command": "a", "sync": "none"})
        await vms.call(None, session(), "workvm_exec", {"cpus": 4, "command": "b", "sync": "none"})
        world.helper.jobs[first["job_id"]].state = "exited"
        world.helper.jobs[first["job_id"]].exit_code = 0
        del world.helper.jobs[next(job for job in world.helper.jobs if job != first["job_id"])]
        await vms.release(session(), {})
        assert vms.job_sessions() == set()

    world.run(body)
    assert sum("runner.workvm job_lost job_id=" in line for line in world.logs) == 1  # the other one had ended


def test_session_end_tears_down_session_and_task_vms(world: World) -> None:
    with psycopg.connect(world.dsn, autocommit=True) as conn:
        for session_id, state in ((SESSION, "working"), (CHILD, "stopped")):
            conn.execute(
                "INSERT INTO runner.session (id, task_id, org_id, wg_id, state, depth, created_at)"
                " VALUES (%s, %s, %s, %s, %s, 0, %s)",
                (session_id, TASK, ORG, WG, state, START),
            )

    async def body(vms: WorkVms) -> None:
        await request(vms)
        await request(vms, {"scope": "session"}, session(CHILD))
        await vms.session_ended(session(CHILD))  # its own VM goes, the task VM stays: the main session is active
        assert [row["state"] for row in rows(world)] == ["running", "deleted"]
        with psycopg.connect(world.dsn, autocommit=True) as conn:
            conn.execute("UPDATE runner.session SET state = 'stopped' WHERE id = %s", (SESSION,))
        await vms.session_ended(session())
        await vms.delete(await records.get(vms.deps.db, rows(world)[0]["id"]), reason="released")  # type: ignore[arg-type]

    world.run(body)
    assert [row["state"] for row in rows(world)] == ["deleted", "deleted"]
    assert [reason for state, reason in world.vm_states() if state == "deleted"] == ["session_ended", "session_ended"]


def test_browse_reads_a_page_and_brings_a_screenshot_into_the_workspace(world: World) -> None:
    answer = {
        "final_url": "https://example.com/",
        "status": 200,
        "title": "Example",
        "text": "Hello",
        "screenshot": "/var/lib/workvm/screenshots/1.png",
    }
    world.scripts[manager_module.BROWSE_COMMAND] = (b"log\n" + json.dumps(answer).encode() + b"\n", "exited", 0)

    async def body(vms: WorkVms) -> tuple[Any, Any, Any]:
        read = await vms.call(None, session(), "workvm_browse", {"cpus": 4, "url": "https://example.com/"})
        shot = await vms.call(
            None,
            session(),
            "workvm_browse",
            {"cpus": 4, "url": "https://example.com/", "action": "screenshot", "path": "s/a.png"},
        )
        default = await vms.call(
            None, session(), "workvm_browse", {"cpus": 4, "url": "https://example.com/", "action": "screenshot"}
        )
        return read, shot, default

    read, shot, default = world.run(body)
    assert (read["title"], read["status"], read["text"], read["screenshot"]) == ("Example", 200, "Hello", None)
    assert shot["screenshot"] == "s/a.png"
    assert default["screenshot"] == f".workvm/screenshots/{default['job_id']}.png"
    assert [directory for directory, _, _ in world.imports] == ["s", ".workvm/screenshots"]
    spec = world.started[0]
    assert json.loads(spec["env"]["WORKVM_BROWSE"]) == {"action": "read", "url": "https://example.com/"}


def test_browse_without_an_answer_and_a_failing_file_fetch(world: World) -> None:
    world.scripts[manager_module.BROWSE_COMMAND] = (b"crash\nnot json {\n", "exited", 1)

    async def body(vms: WorkVms) -> tuple[Any, str]:
        failed = await vms.call(None, session(), "workvm_browse", {"cpus": 4, "url": "https://example.com/"})
        world.scripts[manager_module.BROWSE_COMMAND] = (
            json.dumps({"screenshot": "/x.png", "status": 1000}).encode() + b"\n",
            "exited",
            0,
        )
        world.helper_fail["packfile"] = ShellResult(1, b"", False)
        try:
            await vms.call(
                None, session(), "workvm_browse", {"cpus": 4, "url": "https://example.com/", "action": "screenshot"}
            )
        except CallFailed as error:
            return failed, error.error
        return failed, ""

    failed, error = world.run(body)
    assert failed["status"] is None
    assert failed["title"] == ""
    assert failed["text"] == ""
    assert error == "unavailable"


def test_browse_while_still_running_returns_the_output(world: World) -> None:
    world.scripts[manager_module.BROWSE_COMMAND] = (b"loading\n", "running", None)
    result = world.run(
        lambda vms: vms.call(None, session(), "workvm_browse", {"cpus": 4, "url": "https://example.com/"})
    )
    assert result["text"] == "loading\n"


def test_a_screenshot_into_the_workspace_root(world: World) -> None:
    world.scripts[manager_module.BROWSE_COMMAND] = (json.dumps({"screenshot": "/x.png"}).encode() + b"\n", "exited", 0)
    world.export_error = GuestRefused("files", 404, "not_found")
    world.run(
        lambda vms: vms.call(
            None,
            session(),
            "workvm_browse",
            {"cpus": 4, "url": "https://example.com/", "action": "screenshot", "path": "a.png"},
        )
    )
    assert world.imports[0][0] == "."


def test_sizes_fit() -> None:
    assert sizes_fit(8) == [1, 2, 4, 8]
    assert sizes_fit(12) == [1, 2, 4, 8, 12]
    assert sizes_fit(16, vm_size.M5) == [1, 2, 4, 8, 16]


def test_guest_texts() -> None:
    assert manager_module._guest_text("other").startswith("The workspace could not be accessed")
    # the sizes of a work VM in the class sold, keyed by cores: RAM twice the cores in GiB, 15 GiB disk per core
    assert dict(manager_module.SIZES) == {n: (n, 2048 * n, 15 * n) for n in (1, 2, 4, 8, 12)}
    assert manager_module.POOL_CPUS == 4
    assert SESSION != CHILD


@pytest.mark.parametrize(
    ("params", "reason"),
    [
        ({"cpus": 0}, "cores not offered: 0"),
        ({"cpus": 13}, "cores not offered: 13"),
        ({"size": "large"}, "size names are gone: large"),
    ],
)
def test_a_request_with_an_invalid_size_is_vm_size_invalid(world: World, params: dict[str, Any], reason: str) -> None:
    """A size that is no size of the table, or a size name, is refused at once (`vm_size`); nothing starts."""

    async def body(vms: WorkVms) -> OperationFailed:
        with pytest.raises(OperationFailed) as caught:
            await vms.request(session(), params)
        return caught.value

    failed = world.run(body)
    assert (failed.code, failed.message, failed.retryable) == (
        "vm_size_invalid",
        f"{vm_size.WORK_SENTENCE} {reason}.",
        False,
    )
    assert rows(world) == []


@pytest.mark.parametrize("cpus", [1, 2, 4, 8])
def test_every_size_the_device_gives_is_started_with_twice_its_cores_in_ram(world: World, cpus: int) -> None:
    result = world.run(lambda vms: request(vms, {"cpus": cpus}))
    assert (result["cpus"], result["memory_mib"]) == (cpus, 2048 * cpus)
    [sets] = world.sets.values()
    assert sets[:2] == [f".cpus={cpus}", f'.memory="{2 * cpus}GiB"']


@pytest.mark.parametrize(
    ("tool", "arguments"), [("workvm_exec", {"command": "true"}), ("workvm_browse", {"url": "https://x.test"})]
)
@pytest.mark.parametrize(
    ("cores", "reason"),
    [
        ({"cpus": 0}, "cores not offered: 0"),
        ({"cpus": 13}, "cores not offered: 13"),
        ({"size": "standard"}, "size names are gone: standard"),
    ],
)
def test_a_call_that_must_start_a_vm_with_an_invalid_size_is_refused(
    world: World, tool: str, arguments: dict[str, Any], cores: dict[str, Any], reason: str
) -> None:
    """An implicit start with an invalid size starts nothing - the tool error `vm_size_invalid` at once."""

    async def body(vms: WorkVms) -> CallFailed:
        with pytest.raises(CallFailed) as caught:
            await vms.call(None, session(), tool, {**arguments, **cores})
        return caught.value

    failed = world.run(body)
    # the closed tool error list has no `vm_size_invalid`: `params_invalid` with the fixed sentence and the reason
    assert (failed.error, failed.message) == ("params_invalid", f"{vm_size.WORK_SENTENCE} {reason}.")
    assert manager_module.TOOL_SIZE_ERROR == "params_invalid"
    assert rows(world) == []
    assert world.started == []


def sized_guest(world: World) -> None:
    """The session's VM (`kit.VM_ID`) runs a guest with the contract change of the cores (`guest_features.VM_CPUS`)."""
    guest_version(world, "1.0.0")
    with psycopg.connect(world.dsn, autocommit=True) as conn:
        conn.execute("UPDATE runner.golden SET guest_changes = %s WHERE version = 'g1'", (["ADR-1085-vm-cpus"],))


def hub_names(vms: WorkVms, cpus: int | None = 1) -> None:
    """The device state names `default_cpus` (`cpus`; None: an older hub that names none)."""
    vms.deps.default_cpus = lambda: cpus


@pytest.mark.parametrize(("requested", "hub", "expected"), [(None, 1, 1), (4, 1, 4), (None, None, None)])
def test_a_test_run_without_a_size_gets_the_hubs_default_through_the_real_test_runs(
    world: World, monkeypatch: pytest.MonkeyPatch, requested: int | None, hub: int | None, expected: int | None
) -> None:
    """`test.run` without `cpus` and without a declaration (KONZEPT E-84 point 2), through a real `TestRuns` over a real
    `WorkVms` and its `deps.default_cpus`: the hub's default of 1 core (2 GiB); named cores win; while the hub names
    no default a visible refusal with `DEFAULT_MISSING`."""

    async def declared(*_args: Any) -> None:
        return None  # the command's script declares nothing

    monkeypatch.setattr(resources, "declared", declared)

    async def body(vms: WorkVms) -> Any:
        hub_names(vms, hub)
        store = testrun.Store(db=vms.deps.db, emit=vms.deps.emit, now=vms.deps.now, log=vms.deps.log)
        runs = testrun.TestRuns(workvms=vms, store=store, poll_seconds=0.0)
        try:
            return await runs._choice(Path("export.tar"), {"kind": "unit", "command": "true"}, requested)
        except OperationFailed as failed:
            return failed

    found = world.run(body)
    if expected is None:
        assert isinstance(found, OperationFailed)
        assert (found.code, found.message) == (vm_size.CODE, vm_size.work_message(vm_size.DEFAULT_MISSING))
    else:
        assert isinstance(found, resources.Choice)
        assert (found.cpus, found.memory_mib) == (expected, expected * 2048)


GUESTS = pytest.mark.parametrize("current", [True, False], ids=["current-guest", "older-guest"])
"""Every case for a guest with the cores (`ADR-1085-vm-cpus`) and for one without them: the default is the same."""


def guest_of(world: World, current: bool) -> None:
    if current:
        sized_guest(world)
    else:
        guest_version(world, "0.40.0")


@GUESTS
@pytest.mark.parametrize("scope", [{}, {"scope": "session"}])
def test_a_request_without_a_size_gets_one_core(world: World, scope: dict[str, Any], current: bool) -> None:
    """KONZEPT E-84 point 2 (owner decision of 2026-12-15, "wenn man nichts mitgibt bekommt man 1 Kern"): a request
    that names no size gets the default the hub names in the device state (`default_cpus`), for every guest; the runner
    chooses no size itself."""
    guest_of(world, current)

    async def body(vms: WorkVms) -> dict[str, Any]:
        hub_names(vms, 1)
        return await vms.request(session(), scope)

    result = world.run(body)
    assert (result["cpus"], result["memory_mib"]) == (1, 2048)


def test_without_the_hubs_default_a_request_without_a_size_fails_visibly(world: World) -> None:
    """An older hub names no `default_cpus`: the request is refused with the reason, nothing starts."""

    async def body(vms: WorkVms) -> OperationFailed:
        hub_names(vms, None)
        with pytest.raises(OperationFailed) as caught:
            await vms.request(session(), {})
        return caught.value

    failed = world.run(body)
    assert (failed.code, failed.message) == ("vm_size_invalid", vm_size.work_message(vm_size.DEFAULT_MISSING))
    assert rows(world) == []


def test_the_default_never_replaces_a_vm_of_the_scope(world: World) -> None:
    """The default is no request for more cores: a VM the scope has stays as it is (here one of 2 cores)."""

    async def body(vms: WorkVms) -> tuple[dict[str, Any], dict[str, Any]]:
        hub_names(vms, 4)  # a default above the VM's cores: still no replacement
        first = await request(vms, {"cpus": 2})
        return first, await vms.request(session(), {})

    first, again = world.run(body)
    assert (again["workvm_id"], again["cpus"], again["created"]) == (first["workvm_id"], 2, False)
    assert len(rows(world)) == 1


@GUESTS
def test_a_call_without_a_size_starts_one_core(world: World, current: bool) -> None:
    """The implicit start of `workvm_exec` without `cpus` and without a declaration starts a VM of the hub's default
    (1 core), for every guest."""
    guest_of(world, current)

    async def body(vms: WorkVms) -> Any:
        hub_names(vms, 1)
        return await vms.call(None, session(), "workvm_exec", {"command": "true", "sync": "none"})

    result = world.run(body)
    assert result["state"] == "running"
    [sets] = world.sets.values()
    assert sets[:2] == [".cpus=1", '.memory="2GiB"']


@pytest.mark.parametrize(("hub", "max_cpus"), [(4, 2), (None, 8)])
def test_a_start_without_a_size_it_can_have_is_told_so(world: World, hub: int | None, max_cpus: int) -> None:
    """A device whose largest work VM is below the hub's default, or a hub that names none, refuses the start with its
    sentence (`params_invalid`, which every guest reads); nothing starts."""

    async def body(vms: WorkVms) -> CallFailed:
        hub_names(vms, hub)
        vms.deps.settings = replace(vms.deps.settings, max_cpus=max_cpus)
        with pytest.raises(CallFailed) as caught:
            await vms.call(None, session(), "workvm_exec", {"command": "true", "sync": "none"})
        return caught.value

    failed = world.run(body)
    assert failed.error == "params_invalid"
    assert world.started == []


def test_a_call_without_cores_runs_on_the_vm_the_scope_has(world: World) -> None:
    """`cpus` is only for a call that must obtain a VM: with a VM of the scope, a call without it runs there."""
    world.scripts["true"] = (b"", "exited", 0)

    async def body(vms: WorkVms) -> dict[str, Any]:
        await request(vms, {"cpus": 2})
        return await vms.call(None, session(), "workvm_exec", {"command": "true", "sync": "none"})

    result = world.run(body)
    assert result["exit_code"] == 0
    assert [row["state"] for row in rows(world)] == ["running"]


def test_without_an_event_writer_nothing_is_written() -> None:
    nothing: Any = None
    deps = manager_module.Deps(
        start_request=None,
        db=nothing,
        settings=nothing,
        now=nothing,
        lima_for=nothing,
        shell_for=nothing,
        base_for=nothing,
        boundary_ok=nothing,
        free_memory_mib=nothing,
        log=print,
        guest_link=nothing,
        guest_end=nothing,
        guest_states=nothing,
    )
    identity = manager_module.Identity("o", "w", "t", "s")
    emitted: Any = deps.emit(identity, "browser.state", {})
    assert asyncio.run(emitted) is None
    known: Any = deps.base_disk_gib("wp-t-wimg-1")
    assert asyncio.run(known) == 0  # no base known: the clone reads it from Lima


def test_a_session_of_another_task_never_reaches_the_task_vm(world: World) -> None:
    """Threat model "another task's session uses this VM": the VM is resolved from the caller's session only."""

    async def body(vms: WorkVms) -> tuple[Any, Any]:
        own = await request(vms)
        foreign = session(CHILD, task_id=TASK_B)
        status = await vms.call(None, foreign, "workvm_status", {})
        with pytest.raises(CallFailed) as caught:
            await vms.call(None, foreign, "workvm_output", {"job_id": "j-000000000000"})
        released = await vms.release(foreign, {})
        return own, (status, caught.value.error, released)

    own, (status, error, released) = world.run(body)
    assert status == {"workvm": None, "jobs": []}
    assert error == "not_found"
    assert released["released"] is False
    assert [row["state"] for row in rows(world)] == ["running"]
    assert own["created"] is True


def test_a_failing_boundary_stops_every_session_vm_at_once_and_keeps_its_disk(world: World) -> None:
    """2026-12-26, 23:11 to 23:32 UTC: the boundary failed and the guard deleted every running work VM with whatever
    only it held. Now each one ends at once, by force, and keeps its disk: its job is `lost`, and the next call after
    the boundary holds again finds the same VM."""
    world.scripts["sleep 600"] = (b"", "running", None)

    async def body(vms: WorkVms) -> tuple[Any, ...]:
        first = await request(vms)
        other = await request(vms, {}, session(CHILD, task_id=TASK_B))
        await vms.call(None, session(), "workvm_exec", {"command": "sleep 600", "sync": "none", "wait_seconds": 0})
        healthy = await vms.guard_pass()
        before = len(world.calls)
        world.boundary = False
        failed = await vms.guard_pass()
        ended, instances = [name for name, _ in world.calls[before:]], dict(world.instances)
        again = await vms.guard_pass()
        with pytest.raises(OperationFailed) as refused:
            await request(vms)
        with pytest.raises(CallFailed) as called:
            await vms.call(None, session(), "workvm_exec", {"command": "true", "sync": "none"})
        kept = [row["state"] for row in rows(world)]
        world.boundary = True
        back = await request(vms)
        return (first, other), healthy, failed, ended, instances, again, refused.value, called.value, kept, back

    made, healthy, failed, ended, instances, again, refused, called, kept, back = world.run(body)
    assert (healthy, sorted(failed), again) == ([], sorted(vm["workvm_id"] for vm in made), [])
    assert ended == ["halt", "halt"]  # no VM waits for its guest's shutdown, and none is deleted
    assert sorted(instances.values()) == ["Stopped", "Stopped"]
    assert kept == ["stopped", "stopped"]
    assert (refused.code, refused.message) == ("workvm_unavailable", manager_module.NO_BOUNDARY_STOPPED)
    assert called.error == "unavailable"
    assert manager_module.NO_BOUNDARY_STOPPED in str(called.message)
    assert (back["workvm_id"], back["created"]) == (made[0]["workvm_id"], False)
    assert [end for end in world.vm_states() if end[1] is not None] == [("stopped", "failed"), ("stopped", "failed")]
    lost = [line for line in world.logs if "runner.workvm job_lost" in line]
    assert ["action=stopped reason=failed" in line for line in lost] == [True]
    assert any("boundary_failed stopped=2 deleted=0" in line for line in world.logs)


def test_a_failing_boundary_deletes_the_vms_that_hold_nothing_of_a_session(world: World) -> None:
    """The VM of a test run and a new VM that never ran hold no work of a session: they are deleted as before. The
    interrupted start of a stopped VM (`stopped_at` set) keeps its disk."""

    async def body(vms: WorkVms) -> tuple[list[str], list[str]]:
        run = await vms.obtain(session(), scope="run", cpus=4)
        fresh = (await request(vms))["workvm_id"]
        await records.update(vms.deps.db, fresh, state="starting")
        vms.came_up.discard(fresh)  # as one whose start is not over
        world.boundary = False
        first = await vms.guard_pass()
        world.boundary = True
        resumed = (await request(vms))["workvm_id"]
        await records.update(vms.deps.db, resumed, state="starting", stopped_at=world.now)
        world.boundary = False
        assert sorted(first) == sorted([run.id, fresh])
        return await vms.guard_pass(), [resumed]

    second, resumed = world.run(body)
    assert second == resumed
    assert sorted(row["state"] for row in rows(world)) == ["deleted", "deleted", "stopped"]


def test_a_vm_lima_cannot_end_is_tried_again_and_never_deleted(world: World) -> None:
    """The slot pass of the same round sees that it still runs and leaves it closed to calls."""

    async def body(vms: WorkVms) -> tuple[list[str], list[str], str, list[str]]:
        await request(vms)
        world.boundary = False
        world.fail = {"halt"}
        first, settled = await vms.guard_pass(), await vms.slot_pass()
        state = rows(world)[0]["state"]
        with pytest.raises(CallFailed):
            await vms.call(None, session(), "workvm_exec", {"command": "true", "sync": "none"})
        world.fail = set()
        return first, settled, state, await vms.guard_pass()

    first, settled, state, second = world.run(body)
    assert (first, settled, state, len(second)) == ([], [], "stopping", 1)
    assert [row["state"] for row in rows(world)] == ["stopped"]
    assert not any(name == "delete" for name, _ in world.calls)


def test_a_vm_the_guard_could_not_end_goes_on_once_the_boundary_holds(world: World) -> None:
    async def body(vms: WorkVms) -> tuple[list[str], str]:
        created = await request(vms)
        world.boundary = False
        world.fail = {"halt"}
        await vms.guard_pass()
        world.boundary = True
        return await vms.slot_pass(), created["workvm_id"]

    settled, vm_id = world.run(body)
    assert settled == [vm_id]
    assert [row["state"] for row in rows(world)] == ["running"]


def test_a_vm_the_watcher_ended_before_keeps_its_disk(world: World) -> None:
    """The root watcher ends the slot accounts' processes itself when the hook is gone: Lima then refuses to end the
    instance again, and its listing says that it does not run."""

    async def body(vms: WorkVms) -> list[str]:
        await request(vms)
        for name in world.instances:
            world.instances[name] = "Stopped"
        world.boundary = False
        world.fail = {"halt"}
        return await vms.guard_pass()

    assert len(world.run(body)) == 1
    assert [row["state"] for row in rows(world)] == ["stopped"]


def test_the_keep_time_of_a_stopped_vm_does_not_run_while_the_boundary_fails(world: World) -> None:
    """No session can fetch its files meanwhile: a fault longer than the keep time took them with the idle pass."""

    async def body(vms: WorkVms) -> tuple[list[str], list[str]]:
        await request(vms)
        world.boundary = False
        await vms.guard_pass()
        world.now += timedelta(seconds=vms.deps.settings.keep_stopped_seconds + 60)
        await vms.guard_pass()
        world.boundary = True
        kept = await vms.idle_pass()
        world.now += timedelta(seconds=vms.deps.settings.keep_stopped_seconds)
        return kept, await vms.idle_pass()

    kept, later = world.run(body)
    assert (kept, len(later)) == ([], 1)


def test_a_boundary_lost_in_the_queue_keeps_the_vm_stopped(world: World) -> None:
    """The boundary fails after the resume was admitted: the start looks once more and never begins."""

    async def body(vms: WorkVms) -> tuple[str, int]:
        created = await request(vms)
        vm = await records.get(vms.deps.db, created["workvm_id"])
        assert vm is not None
        await vms.stop(vm, reason="session_paused")
        answers = iter([True, False])

        async def fading() -> bool:
            return next(answers)

        vms.deps.boundary_ok = fading
        before = sum(name == "start" for name, _ in world.calls)
        with pytest.raises(OperationFailed) as refused:
            await vms._resume(vm)
        return refused.value.code, sum(name == "start" for name, _ in world.calls) - before

    assert world.run(body) == ("workvm_unavailable", 0)
    assert [row["state"] for row in rows(world)] == ["stopped"]


def test_a_watcher_missing_for_a_short_time_keeps_the_running_vms(world: World) -> None:
    """HOT-57: while `workvm install` reloads the watcher (`boundary_ok` false, `boundary_holds` true) no new VM
    starts, but the running ones stay and the metric still counts the boundary as holding; once it no longer holds
    they go."""

    world.holds = True

    async def body(vms: WorkVms) -> tuple[list[str], bool, list[str]]:
        await request(vms)
        world.boundary = False
        kept = await vms.guard_pass()
        state = await vms.slot_state()
        with pytest.raises(OperationFailed):
            await request(vms, {}, session(CHILD, task_id=TASK_B))
        world.holds = False
        return kept, state.boundary_ok, await vms.guard_pass()

    kept, metric, removed = world.run(body)
    assert (kept, metric, len(removed)) == ([], True, 1)
    assert [row["state"] for row in rows(world)] == ["stopped"]


def test_the_guard_does_nothing_without_slots(world: World) -> None:
    world.settings = manager_module.Settings(**{**world.settings.__dict__, "slots": 0})
    world.boundary = False
    assert world.run(lambda vms: vms.guard_pass()) == []


def test_a_failing_wait_for_capacity_leaves_the_queue(world: World) -> None:
    world.free_mib = 0

    def boom(_world: World) -> None:
        raise RuntimeError("cancelled")

    world.on_sleep = boom

    async def body(vms: WorkVms) -> list[Waiter]:
        with pytest.raises(RuntimeError):
            await request(vms)
        return list(vms.queue)

    assert world.run(body) == []


def test_a_subagent_works_in_its_own_vm_never_in_the_task_vm(world: World) -> None:
    child = session(CHILD, parent_id=SESSION)

    async def body(vms: WorkVms) -> tuple[Any, Any, Any]:
        main = await request(vms)
        before = await vms.call(None, child, "workvm_status", {})
        result = await vms.call(None, child, "workvm_exec", {"cpus": 4, "command": "true", "sync": "none"})
        after = await vms.call(None, child, "workvm_status", {})
        return main, before, (result, after)

    main, before, (result, after) = world.run(body)
    assert before == {"workvm": None, "jobs": []}
    assert result["state"] == "running"
    assert after["workvm"]["workvm_id"] != main["workvm_id"]
    assert after["workvm"]["scope"] == "session"
    assert sorted(row["scope"] for row in rows(world)) == ["session", "task"]


@pytest.mark.parametrize(
    ("requested", "elapsed", "reserve", "expected"),
    [
        (30.0, 0.0, 3.0, 30.0),
        (30.0, 20.0, 3.0, 10.0),
        (0.0, 0.0, 3.0, 0.0),
        (30.0, 40.0, 3.0, 0.0),
        (30.0, 0.0, 8.0, 25.0),
    ],
)
def test_the_wait_fits_the_guest_budget(
    monkeypatch: pytest.MonkeyPatch, requested: float, elapsed: float, reserve: float, expected: float
) -> None:
    monkeypatch.setattr(time, "monotonic", lambda: 100.0 + elapsed)
    assert manager_module._remaining(requested, 100.0, reserve) == expected


def test_a_subagent_asking_for_the_task_vm_gets_its_own(world: World) -> None:
    child = session(CHILD, parent_id=SESSION)
    result = world.run(lambda vms: request(vms, {"scope": "task"}, child))
    assert result["scope"] == "session"
    assert [row["scope"] for row in rows(world)] == ["session"]


def test_the_sessions_with_a_running_job_are_known_until_it_ends(world: World) -> None:
    """ADR-631 section 5: the device of a child on another device reports whether a job runs for it."""
    world.scripts["serve"] = (b"line\n", "running", None)

    async def body(vms: WorkVms) -> tuple[set[str], set[str]]:
        assert vms.job_sessions() == set()
        await vms.call(None, session(), "workvm_exec", {"cpus": 4, "command": "serve", "sync": "none"})
        running = vms.job_sessions()
        [vm] = await records.live(vms.deps.db)
        await records.update(vms.deps.db, vm.id, state="stopping")
        await vms.delete(vm, reason="failed")
        return running, vms.job_sessions()

    assert world.run(body) == ({SESSION}, set())


def test_deleting_a_vm_that_no_longer_runs_drops_its_open_runs(world: World) -> None:
    world.scripts["serve"] = (b"line\n", "running", None)

    async def body(vms: WorkVms) -> int:
        await vms.call(None, session(), "workvm_exec", {"cpus": 4, "command": "serve", "sync": "none"})
        [vm] = await records.live(vms.deps.db)
        await records.update(vms.deps.db, vm.id, state="stopping")
        await vms.delete(vm, reason="failed")
        return len(vms.runs)

    assert world.run(body) == 0
    assert [row["state"] for row in rows(world)] == ["deleted"]


# -- warm pool (spec 11 section 7) -----------------------------------------------------------------------------


def pooled(world: World, size: int = 1, slots: int = 2) -> None:
    world.settings = manager_module.Settings(**{**world.settings.__dict__, "pool_size": size, "slots": slots})


def pool_rows(world: World) -> list[dict[str, Any]]:
    with psycopg.connect(world.dsn, autocommit=True, row_factory=dict_row) as conn:
        return list(conn.execute("SELECT lima_name, slot, state, image FROM runner.workvm_pool ORDER BY slot"))


def test_the_pool_fills_and_a_request_takes_a_ready_entry_without_cloning(world: World) -> None:
    pooled(world, size=2, slots=3)

    async def body(vms: WorkVms) -> tuple[int, int, dict[str, Any], bool]:
        filled = await vms.pool_pass()
        wanted_more = vms.pool_wanted.is_set()
        filled += await vms.pool_pass()
        assert wanted_more
        assert not vms.pool_wanted.is_set()
        again = await vms.pool_pass()
        clones = sum(1 for operation, _ in world.calls if operation == "clone")
        result = await request(vms)
        assert sum(1 for operation, _ in world.calls if operation == "clone") == clones
        return filled, again, result, vms.pool_wanted.is_set()

    filled, again, result, wanted = world.run(body)
    assert (filled, again, wanted) == (2, 0, True)
    assert (result["created"], result["ready_ms"], result["cpus"]) == (True, 0, 4)
    [row] = rows(world)
    assert row["state"] == "running"
    assert [entry["slot"] for entry in pool_rows(world)] == [1 - row["slot"]]
    assert all(sets[0] == ".cpus=4" for sets in world.sets.values())
    assert sum("pool_ready" in line for line in world.logs) == 2
    assert any("pooled=1" in line for line in world.logs)
    assert row["id"] == result["workvm_id"]


def test_without_a_pool_nothing_is_kept_warm(world: World) -> None:
    assert world.run(lambda vms: vms.pool_pass()) == 0
    assert pool_rows(world) == []
    world.run(request)
    assert any("pooled=0" in line for line in world.logs)


def warm_logs(world: World) -> list[str]:
    return [line.removeprefix("runner.workvm warm_pool state=") for line in world.logs if "warm_pool state=" in line]


def test_the_warm_pool_is_off_without_the_hubs_word() -> None:
    """ADR-1824: `Deps.warm_pool` defaults to off, so a construction that names no switch keeps no reserve."""
    nothing: Any = None
    deps = manager_module.Deps(
        start_request=None,
        db=nothing,
        settings=manager_module.Settings(
            slots=1, max_cpus=8, idle_seconds=60, queue_seconds=60, ssh_port_base=47200, test_mode=True, pool_size=1
        ),
        now=nothing,
        lima_for=nothing,
        shell_for=nothing,
        base_for=nothing,
        boundary_ok=nothing,
        free_memory_mib=nothing,
        log=print,
        guest_link=nothing,
        guest_end=nothing,
        guest_states=nothing,
    )
    assert deps.warm_pool() is False
    assert deps.warm_pool_unreadable() is False
    assert WorkVms(deps).pool_target() == 0


def test_switched_off_the_pool_stays_empty_and_a_request_goes_cold(world: World) -> None:
    """ADR-1824, the switch `warm_vm_pool` off: zero reserve at rest, pass after pass; a request clones on demand."""
    pooled(world, size=2, slots=3)
    world.warm = False

    async def body(vms: WorkVms) -> tuple[list[int], dict[str, Any]]:
        started = [await vms.pool_pass() for _ in range(3)]
        return started, await request(vms)

    started, result = world.run(body)
    assert started == [0, 0, 0]
    assert pool_rows(world) == []
    assert (result["created"], result["state"]) == (True, "running")
    assert any("pooled=0" in line for line in world.logs)
    assert warm_logs(world) == ["off"]  # once per change, not per pass


def test_switching_off_gives_back_the_ready_entries_and_keeps_the_work_vms(world: World) -> None:
    """Deactivation with ready entries and a work VM that came from the pool: the entries go, the work VM stays."""
    pooled(world, size=2, slots=3)

    async def body(vms: WorkVms) -> tuple[dict[str, Any], int]:
        await vms.pool_pass()
        await vms.pool_pass()
        taken = await request(vms)  # takes a ready entry
        world.warm = False
        return taken, await vms.pool_pass()

    taken, started = world.run(body)
    assert started == 0
    assert pool_rows(world) == []
    assert [(row["id"], row["state"]) for row in rows(world)] == [(taken["workvm_id"], "running")]
    assert any(operation == "delete" for operation, _ in world.calls)
    assert warm_logs(world) == ["on", "off"]


def test_switched_off_entries_stay_while_the_volume_is_away(world: World) -> None:
    """No entry goes while the volume of the slot homes is away: its deletion would count as done while its disk
    stays; the next pass with the volume back gives it back."""
    pooled(world)

    async def body(vms: WorkVms) -> tuple[int, int]:
        await vms.pool_pass()
        world.warm = False
        world.volume = False
        await vms.pool_pass()
        away = len(await records.pool(vms.deps.db))
        world.volume = True
        await vms.pool_pass()
        return away, len(await records.pool(vms.deps.db))

    assert world.run(body) == (1, 0)


def test_before_the_first_device_state_the_pool_is_held(world: World) -> None:
    """While the switch is unknown (no device state named it yet) the switch neither drops nor starts an entry, and
    none is handed out; the entries of an earlier daemon go with its reconciliation anyway (13-work-vm.md §7)."""
    pooled(world, size=2, slots=3)

    async def body(vms: WorkVms) -> tuple[int, dict[str, Any]]:
        await vms.pool_pass()
        world.warm = None
        return await vms.pool_pass(), await request(vms)

    started, result = world.run(body)
    assert started == 0
    assert len(pool_rows(world)) == 1  # held, not filled up to 2 and not dropped
    assert result["created"] is True
    assert warm_logs(world) == ["on", "unknown"]


def test_an_entry_that_finishes_starting_after_the_switch_went_off_goes(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The refill race: the hub switched the reserve off while an entry was starting; it never becomes ready."""
    pooled(world)

    async def body(vms: WorkVms) -> int:
        start = vms._clone_and_start

        async def switched(vm: Any, *rest: Any) -> Any:
            cloned = await start(vm, *rest)
            world.warm = False
            return cloned

        monkeypatch.setattr(vms, "_clone_and_start", switched)
        return await vms.pool_pass()

    assert world.run(body) == 0
    assert pool_rows(world) == []
    assert not any("pool_ready" in line for line in world.logs)
    assert any(operation == "delete" for operation, _ in world.calls)


def test_switched_off_concurrent_requests_each_get_a_cold_vm(world: World) -> None:
    pooled(world, slots=3)
    world.warm = False
    other = session("0193000a-0000-7000-8000-0000000000b2", task_id=TASK_B)

    async def poll(_seconds: float) -> None:
        await asyncio.sleep(0.01)  # really yields: the kit's sleep moves its clock at once, a queued one would time out

    async def body(vms: WorkVms) -> list[dict[str, Any]]:
        vms.deps.sleep = poll  # the second request waits in the queue while the first VM boots
        return list(await asyncio.gather(request(vms), request(vms, local=other)))

    first, second = world.run(body)
    assert first["workvm_id"] != second["workvm_id"]
    assert sorted(row["state"] for row in rows(world)) == ["running", "running"]
    assert pool_rows(world) == []


def test_an_unreadable_switch_keeps_no_entry_and_is_reported(world: World) -> None:
    """ADR-820 §5: a `warm_pool` that is no boolean is kept off - every entry goes - and logged as decision_missing."""
    pooled(world)

    async def body(vms: WorkVms) -> int:
        await vms.pool_pass()
        world.warm, world.unreadable = False, True
        return await vms.pool_pass()

    assert world.run(body) == 0
    assert pool_rows(world) == []
    assert "runner.workvm warm_pool state=unreadable cause=decision_missing" in world.logs


def test_switching_on_again_restores_the_pool(world: World) -> None:
    pooled(world)
    world.warm = False
    assert world.run(lambda vms: vms.pool_pass()) == 0
    world.warm = True
    assert world.run(lambda vms: vms.pool_pass()) == 1
    assert [entry["state"] for entry in pool_rows(world)] == ["ready"]


def test_a_larger_size_is_cloned_and_the_pool_stays(world: World) -> None:
    pooled(world)

    async def body(vms: WorkVms) -> dict[str, Any]:
        await vms.pool_pass()
        return await request(vms, {"cpus": 8})

    result = world.run(body)
    assert (result["cpus"], result["memory_mib"]) == (8, 16384)
    assert [entry["slot"] for entry in pool_rows(world)] == [0]
    assert [row["slot"] for row in rows(world)] == [1]


def test_an_unhealthy_entry_is_removed_and_the_request_goes_cold(world: World) -> None:
    pooled(world)

    def heal(w: World) -> None:
        w.helper_fail.clear()

    async def body(vms: WorkVms) -> dict[str, Any]:
        await vms.pool_pass()
        world.helper_fail["list"] = ShellResult(255, b"", False)
        world.on_sleep = heal
        return await request(vms)

    result = world.run(body)
    assert result["created"] is True
    assert sorted(row["state"] for row in rows(world)) == ["deleted", "running"]
    assert any("pool_unhealthy" in line for line in world.logs)
    assert pool_rows(world) == []


def test_a_taken_pool_entry_is_a_retryable_failure(world: World, monkeypatch: pytest.MonkeyPatch) -> None:
    pooled(world)

    async def taken(*_: Any) -> Any:
        raise RunnerError("workvm_exists")

    monkeypatch.setattr(records, "pool_assign", taken)
    with pytest.raises(OperationFailed) as caught:
        world.run(request)
    assert (caught.value.code, caught.value.retryable) == ("timeout", True)


def test_the_pool_keeps_the_ram_of_one_request_and_never_takes_from_a_waiting_one(world: World) -> None:
    pooled(world, size=2)

    async def body(vms: WorkVms) -> tuple[int, int, int]:
        world.free_mib = 2 * 8192 - 1
        low = await vms.pool_pass()
        world.free_mib = 1_000_000
        vms.queue.append(Waiter("0" * 16))
        queued = await vms.pool_pass()
        vms.queue.clear()
        return low, queued, await vms.pool_pass() + await vms.pool_pass()

    assert world.run(body) == (0, 0, 2)
    assert len(pool_rows(world)) == 2


def test_a_pool_entry_that_does_not_start_is_dropped(world: World) -> None:
    pooled(world)
    world.fail.update({"start", "delete"})
    assert world.run(lambda vms: vms.pool_pass()) == 0
    assert pool_rows(world) == []
    assert any("pool_failed" in line for line in world.logs)
    assert any("pool_delete_failed" in line for line in world.logs)


def test_a_failed_pool_start_logs_the_last_lima_error(world: World) -> None:
    pooled(world)
    world.fail.add("start")
    world.lima_stderr = (
        'time="2026-11-24T14:18:00+01:00" level=info msg="Starting the instance"\n'
        'time="2026-11-24T14:18:01+01:00" level=fatal msg="open /private/var/agent-workvm/wvm00/lima/_config/'
        'networks.yaml: permission denied"\n'
    )
    assert world.run(lambda vms: vms.pool_pass()) == 0
    assert (
        'runner.workvm pool_failed slot=0 code=lima_failed lima="open /private/var/agent-workvm/wvm00/lima/_config/'
        'networks.yaml: permission denied"'
    ) in world.logs


@pytest.mark.parametrize(
    ("detail", "reason"),
    [
        ("", ""),
        ("plain failure\n\n", "plain failure"),
        ('level=error msg="first"\nlevel=warning msg="later"\n', "first"),
        ('time="t" level=error msg="real"\ntime="t" level=info msg="saw level=error"\n', "real"),
        ('level=fatal msg="quoted \\"name\\" and \\\\ path"', 'quoted "name" and \\ path'),
        ("level=fatal without message\x1b[0m", "level=fatal without message [0m"),
        ("x" * 300, "x" * (manager_module.LIMA_REASON_LIMIT - 3) + "..."),
    ],
)
def test_lima_reason(detail: str, reason: str) -> None:
    assert manager_module.lima_reason(detail) == reason


def test_failure_names_lima_only_for_lima_errors() -> None:
    assert manager_module.failure(LimaError("lima_failed", "start", detail="boom\n")) == 'code=lima_failed lima="boom"'
    assert manager_module.failure(LimaError("lima_failed", "start")) == "code=lima_failed"
    assert manager_module.failure(WorkVmError("workvm_unavailable", "x")) == "code=workvm_unavailable"


def test_entries_of_another_image_or_without_an_offer_go(world: World) -> None:
    pooled(world)

    async def body(vms: WorkVms) -> tuple[list[str], list[str]]:
        await vms.pool_pass()
        first = [entry.lima_name for entry in await records.pool(vms.deps.db)]
        await records.set_image(vms.deps.db, "wp-t-wimg-2", "ready", START + timedelta(days=1))
        await vms.pool_pass()
        second = [entry.image for entry in await records.pool(vms.deps.db)]
        world.boundary = False
        await vms.pool_pass()
        return first, second

    first, second = world.run(body)
    assert len(first) == 1
    assert first[0] not in world.instances
    assert second == ["wp-t-wimg-2"]
    assert pool_rows(world) == []


def test_a_waiting_request_takes_the_slot_of_a_pool_entry(world: World) -> None:
    pooled(world, slots=1)

    async def body(vms: WorkVms) -> dict[str, Any]:
        await vms.pool_pass()
        return await request(vms, {"cpus": 8})

    result = world.run(body)
    assert result["cpus"] == 8
    assert pool_rows(world) == []
    assert [row["slot"] for row in rows(world)] == [0]
    assert world.sleeps == []


def test_guard_and_reconcile_drop_the_pool(world: World) -> None:
    pooled(world)

    async def body(vms: WorkVms) -> tuple[int, int]:
        await vms.pool_pass()
        world.boundary = False
        await vms.guard_pass()
        after_guard = len(await records.pool(vms.deps.db))
        world.boundary = True
        await vms.pool_pass()
        await WorkVms(vms.deps).reconcile()
        return after_guard, len(await records.pool(vms.deps.db))

    assert world.run(body) == (0, 0)
    assert world.instances == {}


def test_an_empty_pool_falls_back_to_a_cold_start(world: World) -> None:
    pooled(world)
    result = world.run(request)
    assert result["created"] is True
    assert any("pooled=0" in line for line in world.logs)


def test_a_waiting_standard_request_takes_a_ready_entry_at_the_head(world: World) -> None:
    pooled(world)

    async def body(vms: WorkVms) -> dict[str, Any]:
        await vms.pool_pass()
        earlier = Waiter("0" * 16)
        vms.queue.append(earlier)

        def leave(_w: World) -> None:
            if earlier in vms.queue:
                vms.queue.remove(earlier)

        world.on_sleep = leave
        return await request(vms)

    result = world.run(body)
    assert result["created"] is True
    assert world.sleeps == [2.0]
    assert pool_rows(world) == []
    assert any("pooled=1" in line for line in world.logs)


def test_a_waiting_request_never_drops_an_entry_that_is_still_starting(world: World) -> None:
    pooled(world, slots=1)
    world.settings = manager_module.Settings(**{**world.settings.__dict__, "queue_seconds": 2})

    async def body(vms: WorkVms) -> None:
        entry = records.Pooled("wp-t-wvm-0000000f", 0, "wp-t-wimg-1", 8192, "starting", START)
        await records.pool_add(vms.deps.db, entry)
        world.instances[entry.lima_name] = "Running"
        await request(vms, {"cpus": 8})

    with pytest.raises(OperationFailed) as caught:
        world.run(body)
    assert caught.value.code == "timeout"
    assert [entry["state"] for entry in pool_rows(world)] == ["starting"]
    assert "wp-t-wvm-0000000f" in world.instances


def test_an_entry_removed_while_it_started_takes_its_vm_along(world: World, monkeypatch: pytest.MonkeyPatch) -> None:
    pooled(world)

    async def gone(*_: Any) -> bool:
        return False

    monkeypatch.setattr(records, "pool_ready", gone)
    assert world.run(lambda vms: vms.pool_pass()) == 0
    assert world.instances == {}
    assert not any("pool_ready" in line for line in world.logs)


def test_dropping_an_entry_that_was_assigned_keeps_its_vm(world: World) -> None:
    entry = records.Pooled("wp-t-wvm-00000010", 0, "wp-t-wimg-1", 8192, "ready", START)
    world.instances[entry.lima_name] = "Running"
    world.run(lambda vms: vms._drop(entry))
    assert entry.lima_name in world.instances


def test_a_request_the_pool_cannot_make_fit_leaves_the_pool(world: World) -> None:
    pooled(world, slots=2)
    world.settings = manager_module.Settings(**{**world.settings.__dict__, "queue_seconds": 2})

    async def body(vms: WorkVms) -> None:
        await vms.pool_pass()
        world.free_mib = 1024  # free RAM plus the pool's 8 GiB is still below a large VM's 16 GiB
        await request(vms, {"cpus": 8})

    with pytest.raises(OperationFailed) as caught:
        world.run(body)
    assert caught.value.code == "timeout"
    assert [entry["state"] for entry in pool_rows(world)] == ["ready"]


def test_the_measured_free_disk_holds_requests_and_the_pool(world: World) -> None:
    """The device's last check (#1855, ADR-2928): a start fits while the measured free disk holds its 16 GiB beside the
    reserve of 20 GiB, a pool entry while two further starts fit beside it (here every VM wrote 40 GiB)."""
    world.settings = manager_module.Settings(
        **{**world.settings.__dict__, "slots": 3, "pool_size": 1, "queue_seconds": 2}
    )
    world.disk_free_gib, world.disk_written_gib = 20 + 3 * 16, 40

    async def body(vms: WorkVms) -> tuple[int, dict[str, Any]]:
        pool = await vms.pool_pass()  # three starts fit beside the reserve: one entry starts
        first = await request(vms, {"cpus": 8})  # 28 GiB are free: the pool entry gives its disk back
        return pool, first

    pool, first = world.run(body)
    assert (pool, first["cpus"]) == (1, 8)
    assert pool_rows(world) == []

    async def more(vms: WorkVms) -> int:
        return await vms.pool_pass()  # 28 GiB free: no entry

    assert world.run(more) == 0
    with pytest.raises(OperationFailed) as caught:
        world.run(lambda vms: request(vms, {}, session(CHILD, task_id=TASK_B)))  # waits, times out
    assert caught.value.code == "timeout"


THIRD, THIRD_TASK = "0193000a-0000-7000-8000-0000000000c1", "0193000a-0000-7000-8000-0000000000c2"
FOURTH, FOURTH_TASK = "0193000a-0000-7000-8000-0000000000d1", "0193000a-0000-7000-8000-0000000000d2"


def test_on_class_m5_a_third_start_after_two_disks_passes_where_the_disk_is_free(world: World) -> None:
    """dfx02 of 2026-12-19 (#1855): two work VMs of 4 cores held a quota of the device's own (100 GiB, counted with
    their former disks) and every further start was refused while the container had about 357 GiB free. With no quota,
    the measured free disk decides alone: a third start fits where it is free, and a real shortage holds it back."""
    world.settings = manager_module.Settings(
        **{**world.settings.__dict__, "slots": 4, "queue_seconds": 2, "vm_class": "M5"}
    )
    disk = world.settings.sizes[4][2]
    world.disk_free_gib, world.disk_written_gib = 357, disk

    async def body(vms: WorkVms) -> list[dict[str, Any]]:
        return [
            await request(vms),
            await request(vms, {}, session(CHILD, task_id=TASK_B)),
            await request(vms, {}, session(THIRD, task_id=THIRD_TASK)),
        ]

    assert [found["created"] for found in world.run(body)] == [True, True, True]
    assert 3 * disk <= 357
    world.disk_free_gib = 3 * disk + 20 + 16 - 1  # full disks leave a start less than its 16 GiB beside the reserve

    with pytest.raises(OperationFailed) as caught:
        world.run(lambda vms: request(vms, {}, session(FOURTH, task_id=FOURTH_TASK)))
    assert caught.value.code == "timeout"


def test_on_the_sold_class_the_measured_free_disk_holds_the_second_start(world: World) -> None:
    world.settings = manager_module.Settings(
        **{**world.settings.__dict__, "slots": 3, "queue_seconds": 2, "vm_class": "M6"}
    )
    world.disk_free_gib, world.disk_written_gib = 60 + 20 + 15, 60
    assert world.run(request)["created"] is True
    with pytest.raises(OperationFailed) as caught:
        world.run(
            lambda vms: request(vms, {}, session(CHILD, task_id=TASK_B))
        )  # 15 GiB beside the reserve: waits, times out
    assert caught.value.code == "timeout"


def test_without_a_disk_measurement_the_hubs_judgement_stands(world: World) -> None:
    world.disk_free_gib = None
    assert world.run(request)["created"] is True


# -- a restart without the volume of the slot homes (HOT-25) ----------------------------------------------------------


def test_a_slot_lima_cannot_list_stops_neither_the_reconciliation_nor_the_sweep(world: World) -> None:
    async def body(vms: WorkVms) -> int:
        world.instances["wp-t-wvm-orphan1"] = "Stopped"
        world.slot_of["wp-t-wvm-orphan1"] = 1
        world.fail_list = {0}
        await WorkVms(vms.deps).reconcile()
        world.instances["wp-t-wvm-orphan2"] = "Stopped"
        world.slot_of["wp-t-wvm-orphan2"] = 1
        return await vms.sweep()

    assert world.run(body) == 1
    assert world.instances == {}
    assert sum(line.startswith("runner.workvm list_failed slot=0 ") for line in world.logs) == 2
    assert sum(line == "runner.workvm orphan_deleted slot=1" for line in world.logs) == 2


def test_an_orphan_lima_cannot_delete_does_not_stop_the_reconciliation(world: World) -> None:
    async def body(vms: WorkVms) -> None:
        world.instances["wp-t-wvm-orphan"] = "Stopped"
        world.slot_of["wp-t-wvm-orphan"] = 0
        world.fail = {"delete"}
        await WorkVms(vms.deps).reconcile()

    world.run(body)
    assert "wp-t-wvm-orphan" in world.instances
    assert any(line.startswith("runner.workvm orphan_delete_failed slot=0 ") for line in world.logs)


def test_a_file_system_error_of_one_instance_stops_neither_the_reconciliation_nor_the_sweep(world: World) -> None:
    """HOT-59: a `PermissionError` while deleting one leftover ended the work VM task and, through the restart limit,
    the daemon. Now it is logged with its place, without the path, and the next instance follows."""

    async def body(vms: WorkVms) -> int:
        for name, slot in (("wp-t-wvm-a", 0), ("wp-t-wvm-b", 1)):
            world.instances[name] = "Stopped"
            world.slot_of[name] = slot
        plain = vms.deps.lima_for

        def lima_for(slot: int) -> Any:
            lima = plain(slot)
            if slot == 0:

                def denied(name: str, *, missing_ok: bool = True) -> bool:
                    raise PermissionError(13, "Permission denied", "/volume/wvm00/lima/wp-t-wvm-a/lima.yaml")

                lima.delete = denied  # type: ignore[method-assign]
            return lima

        vms.deps.lima_for = lima_for
        restarted = WorkVms(vms.deps)
        await restarted.reconcile()
        counted.append(restarted.step_failures)
        world.instances["wp-t-wvm-c"] = "Stopped"
        world.slot_of["wp-t-wvm-c"] = 1
        deleted = await vms.sweep()
        counted.append(vms.step_failures)
        return deleted

    counted: list[int] = []
    assert world.run(body) == 1
    assert world.instances == {"wp-t-wvm-a": "Stopped"}
    failed = [line for line in world.logs if "step_failed" in line]
    assert len(failed) == 2
    assert counted == [1, 1]  # each failed orphan deletion counts (alert agent-runner-workvm-steps-failing)
    for line in failed:
        assert line.startswith("runner.workvm step_failed step=")
        assert "error=PermissionError errno=EACCES at=" in line
        assert "/volume/" not in line


def test_a_vm_that_cannot_be_deleted_for_an_unexpected_reason_stays_deleting(world: World) -> None:
    """The deletion of a VM fails outside Lima: the row stays `deleting` for the sweep, the caller goes on."""

    async def body(vms: WorkVms) -> None:
        await request(vms)
        vm = (await records.live(vms.deps.db))[0]
        plain = vms.deps.lima_for

        def lima_for(slot: int) -> Any:
            lima = plain(slot)

            def broken(name: str, *, missing_ok: bool = True) -> bool:
                raise OSError(errno.ENOTEMPTY, "Directory not empty")

            lima.delete = broken  # type: ignore[method-assign]
            return lima

        vms.deps.lima_for = lima_for
        await vms.delete(vm, reason="released")
        vms.deps.lima_for = plain
        assert await vms.sweep() == 1

    world.run(body)
    assert [row["state"] for row in rows(world)] == ["deleted"]
    assert any("delete_failed" in line and "errno=ENOTEMPTY" in line for line in world.logs)


def test_an_unexpected_failure_of_a_listing_or_a_step_is_logged_and_the_pass_goes_on(world: World) -> None:
    """HOT-59: a listing that raises outside Lima (an unreadable slot) leaves the slot alone in every pass; a step that
    raises is logged with its place and the next VM follows."""

    async def needed(_vm: Any) -> bool:
        return True

    async def body(vms: WorkVms) -> None:
        await request(vms)
        vms._needed = needed  # type: ignore[method-assign,assignment]
        vm = (await records.live(vms.deps.db))[0]
        plain = vms.deps.lima_for

        def lima_for(slot: int) -> Any:
            lima = plain(slot)

            def unreadable() -> list[Any]:
                raise PermissionError(13, "Permission denied", "/volume/wvm00/lima")

            lima.list = unreadable  # type: ignore[method-assign]
            return lima

        vms.deps.lima_for = lima_for
        await WorkVms(vms.deps).reconcile([vm, vm])  # the second sees the slot listed already
        await vms.slot_pass()
        vms.deps.lima_for = plain

        async def broken(_vm: Any, _statuses: Any) -> bool:
            raise RuntimeError("never logged")

        fresh = WorkVms(vms.deps)
        fresh._adopt = broken  # type: ignore[method-assign,assignment]
        await fresh.reconcile([vm])
        assert not fresh.reconciled  # the VM whose step failed is tried again in the next round

        def delete_fails(slot: int) -> Any:
            lima = plain(slot)

            def denied(name: str, *, missing_ok: bool = True) -> bool:
                raise OSError(errno.ENOTEMPTY, "Directory not empty")

            lima.delete = denied  # type: ignore[method-assign]
            return lima

        vms.deps.lima_for = delete_fails
        await vms._delete_instance(Pooled("wp-t-wvm-pool", 1, "img", 8192, "ready", START))

    world.run(body)
    text = "\n".join(world.logs)
    assert text.count("runner.workvm list_failed slot=0 error=PermissionError errno=EACCES at=") == 2
    assert "runner.workvm slot_check_failed slot=0 error=PermissionError errno=EACCES at=" in text
    assert "runner.workvm step_failed step=reconcile workvm_id=" in text
    assert "error=RuntimeError at=" in text
    assert "runner.workvm pool_delete_failed slot=1 error=OSError errno=ENOTEMPTY at=" in text
    assert "/volume/" not in text
    assert "never logged" not in text


def test_too_many_open_files_raises_the_alarm_once_and_names_the_errno(world: World) -> None:
    """Production, 2026-12-02: `OSError` `EMFILE` in every listing of `slot_pass` and in every probe of `health_pass`.
    Since the passes catch it, the supervisor never sees it: each pass raises its own alarm once, with the errno name,
    and ends it in the first round without the failure."""
    from agent_runner.failplace import guarded  # noqa: PLC0415

    def emfile(*_args: Any, **_kwargs: Any) -> Any:
        raise OSError(errno.EMFILE, "Too many open files")

    async def needed(_vm: Any) -> bool:
        return True  # its session works on: the VM stays through every round

    async def body(vms: WorkVms) -> None:
        await request(vms)
        vms._needed = needed  # type: ignore[method-assign,assignment]
        plain_lima, plain_shell = vms.deps.lima_for, vms.deps.shell_for

        def lima_for(slot: int) -> Any:
            lima = plain_lima(slot)
            lima.list = emfile  # type: ignore[method-assign]
            return lima

        vms.deps.lima_for = lima_for
        vms.deps.shell_for = lambda _vm: emfile
        log = vms.deps.log
        for _ in range(3):
            assert not await guarded(log, "workvm", "slot_pass", vms.slot_pass(), alarm=vms.alarm)
            assert not await guarded(log, "workvm", "health_pass", vms.health_pass(), alarm=vms.alarm)
        counted.append(vms.step_failures)  # every failed step counts (alert agent-runner-workvm-steps-failing)
        vms.deps.lima_for, vms.deps.shell_for = plain_lima, plain_shell
        for _ in range(vms.alarm.CLEAN_PASSES):  # the alarm ends after clean passes in a row
            assert await guarded(log, "workvm", "slot_pass", vms.slot_pass(), alarm=vms.alarm)
            assert await guarded(log, "workvm", "health_pass", vms.health_pass(), alarm=vms.alarm)
        counted.append(vms.step_failures)

    counted: list[int] = []
    world.run(body)
    steps = sum("step_failed" in line for line in world.logs)
    assert counted == [steps, steps]
    assert steps >= 3
    alerts = [line for line in world.logs if line.startswith("runner.alert pass_")]
    assert [line.split(" at=")[0] for line in alerts] == [
        "runner.alert pass_failing area=workvm pass=slot_pass error=OSError errno=EMFILE",
        "runner.alert pass_failing area=workvm pass=health_pass error=OSError errno=EMFILE",
        "runner.alert pass_recovered area=workvm pass=slot_pass",
        "runner.alert pass_recovered area=workvm pass=health_pass",
    ]
    assert sum("errno=EMFILE" in line and "step_failed step=health_pass" in line for line in world.logs) == 3


def test_the_leftovers_are_taken_once_per_daemon(world: World) -> None:
    """HOT-59: a restart of the work VM task took the VMs sessions had started since for leftovers of the old daemon."""

    async def body(vms: WorkVms) -> tuple[list[Any], list[Any]]:
        fresh = WorkVms(vms.deps)
        first = await fresh.left_over()
        await request(vms)
        return first, await fresh.left_over()

    assert world.run(body) == ([], [])


def test_reconcile_leaves_a_vm_alone_whose_start_runs_in_this_daemon(world: World) -> None:
    """HOT-59: the reconciliation of a restarted task deleted starts in flight (`starting`), about 10 s after they
    began; the deletion raced with the clone and start and left `Broken` instances."""

    async def body(vms: WorkVms) -> None:
        await request(vms)
        vm = (await records.live(vms.deps.db))[0]
        await records.update(vms.deps.db, vm.id, state="starting")  # as a start in flight leaves its row
        async with vms._lock(vm.id):
            await vms.reconcile([vm])
        vms.queue.append(Waiter("t", workvm_id=vm.id))
        await vms.reconcile([vm])
        vms.queue.clear()
        assert [row["state"] for row in rows(world)] == ["starting"]
        await vms.reconcile([vm])  # nobody starts it: a real leftover of the old daemon goes

    world.run(body)
    assert [row["state"] for row in rows(world)] == ["deleted"]
    assert sum("deleted" in line and "reason=restart" in line for line in world.logs) == 1


def test_lima_failing_on_every_slot_raises_the_alarm_of_the_pass(world: World) -> None:
    """Confirmation review of HOT-59: the failure of the whole device must alarm also when Lima reports it."""
    from agent_runner.failplace import guarded  # noqa: PLC0415

    async def needed(_vm: Any) -> bool:
        return True

    async def body(vms: WorkVms) -> None:
        await request(vms)
        vms._needed = needed  # type: ignore[method-assign,assignment]
        world.fail_list = set(range(vms.deps.settings.slots))
        log = vms.deps.log
        assert not await guarded(log, "workvm", "slot_pass", vms.slot_pass(), alarm=vms.alarm)
        assert not await guarded(log, "workvm", "sweep", vms.sweep(), alarm=vms.alarm)
        world.fail_list = set()
        assert await guarded(log, "workvm", "sweep", vms.sweep(), alarm=vms.alarm)

    world.run(body)
    alerts = [line.split(" at=")[0] for line in world.logs if line.startswith("runner.alert pass_failing")]
    assert alerts == [
        "runner.alert pass_failing area=workvm pass=slot_pass error=LimaError code=lima_failed",
        "runner.alert pass_failing area=workvm pass=sweep error=LimaError code=lima_failed",
    ]


def test_a_deletion_cut_off_after_it_began_keeps_its_reason(world: World) -> None:
    """Confirmation review of HOT-59: the reason was written only after Lima answered, so a deletion the stop cut off
    became `restart`."""

    async def cut_off(_vm: Any, *, reason: str, by: str | None = None) -> bool:
        raise RuntimeError("the stop cancelled it")

    async def body(vms: WorkVms) -> None:
        await request(vms)
        vm = (await records.live(vms.deps.db))[0]
        vms._remove = cut_off  # type: ignore[method-assign,assignment]
        with pytest.raises(RuntimeError):
            await vms.delete(vm, reason="released")
        await WorkVms(vms.deps).reconcile()

    world.run(body)
    assert [row["state"] for row in rows(world)] == ["deleted"]
    assert any("deleted" in line and "reason=released" in line for line in world.logs)


def test_an_assignment_between_the_two_reads_never_makes_an_orphan(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Confirmation review of HOT-59: an assignment turns a pool entry into a row in one transaction; whichever read
    comes first sees it before, the second after - the pool is read first, so the name is in one of them."""
    name = "wp-t-wvm-assigned"
    world.instances[name] = "Running"
    world.slot_of[name] = 0
    assigned: list[bool] = []
    entry = Pooled(name, 0, "img", 8192, "ready", START)

    async def pool(_db: Any) -> list[Pooled]:
        before = not assigned
        assigned.append(True)
        return [entry] if before else []

    async def live(_db: Any, *_states: str) -> list[Any]:
        before = not assigned
        assigned.append(True)
        return [] if before else [SimpleNamespace(lima_name=name, slot=0, image="img")]

    monkeypatch.setattr(records, "pool", pool)
    monkeypatch.setattr(records, "live", live)

    async def body(vms: WorkVms) -> int:
        return await vms._delete_orphans("sweep")

    assert world.run(body) == 0
    assert name in world.instances


def test_a_clone_in_flight_is_never_taken_for_an_orphan(world: World) -> None:
    """Final review of HOT-59: a start inserts its row before it clones, so the sweep that lists the half cloned
    instance always finds its name and leaves it alone."""
    import threading  # noqa: PLC0415

    entered, release = threading.Event(), threading.Event()
    plain = None

    def lima_for(slot: int) -> Any:
        lima = plain(slot)  # type: ignore[misc]
        cloned = lima.clone

        def held(source: str, name: str, *, sets: Any = ()) -> None:
            world.instances[name] = "Broken"  # Lima lists the directory while the clone writes into it
            world.slot_of[name] = slot
            entered.set()
            release.wait(10)
            cloned(source, name, sets=sets)

        lima.clone = held
        return lima

    async def body(vms: WorkVms) -> int:
        nonlocal plain
        plain = vms.deps.lima_for
        vms.deps.lima_for = lima_for
        start = asyncio.ensure_future(request(vms))
        while not entered.is_set():
            await asyncio.sleep(0.01)
        swept = await vms.sweep()
        release.set()
        await start
        return swept

    assert world.run(body) == 0
    assert [row["state"] for row in rows(world)] == ["running"]
    assert not any("orphan_deleted" in line for line in world.logs)


def test_the_guard_counts_only_the_vms_it_deleted(world: World) -> None:
    """Review of HOT-59: a VM whose deletion failed was counted as deleted."""

    async def closed() -> bool:
        return False

    async def broken(_vm: Any, *, reason: str, ask: bool) -> None:
        raise RuntimeError("delete")

    async def body(vms: WorkVms) -> list[str]:
        await vms.obtain(session(), scope="run", cpus=4)  # the guard deletes the VM of a test run
        vms.deps.boundary_ok = closed
        vms.delete = broken  # type: ignore[method-assign,assignment]
        return await vms.guard_pass()

    assert world.run(body) == []
    assert any("step_failed step=guard_pass" in line for line in world.logs)
    assert not any("boundary_failed" in line for line in world.logs)


def test_the_guard_does_not_count_a_vm_whose_lima_deletion_failed(world: World) -> None:
    """Confirmation review of HOT-59: a deletion Lima refused returned normally and was counted."""

    async def closed() -> bool:
        return False

    async def body(vms: WorkVms) -> list[str]:
        await vms.obtain(session(), scope="run", cpus=4)
        vms.deps.boundary_ok = closed
        world.fail = {"delete"}
        return await vms.guard_pass()

    assert world.run(body) == []
    assert [row["state"] for row in rows(world)] == ["deleting"]
    assert not any("boundary_failed" in line for line in world.logs)


def test_a_row_changed_since_the_look_is_left_as_it_is(world: World) -> None:
    """Review of HOT-59: the adoption decided on an old look and wrote `stopped` over a VM a session had resumed."""

    async def body(vms: WorkVms) -> bool:
        await request(vms)
        vm = (await records.live(vms.deps.db))[0]
        return await vms._adopt(replace(vm, state="stopped"), {vm.lima_name: "Running"})

    assert world.run(body) is True
    assert [row["state"] for row in rows(world)] == ["running"]
    assert any(line.endswith("state=changed") for line in world.logs)


def test_a_deletion_the_restart_cut_off_keeps_its_reason(world: World) -> None:
    """Review of HOT-59: the reconciliation recorded every deletion the restart cut off as `restart`."""

    async def body(vms: WorkVms) -> None:
        await request(vms)
        vm = (await records.live(vms.deps.db))[0]
        await records.update(vms.deps.db, vm.id, state="deleting", delete_reason="released")
        await WorkVms(vms.deps).reconcile()

    world.run(body)
    assert [row["state"] for row in rows(world)] == ["deleted"]
    assert any("deleted" in line and "reason=released" in line for line in world.logs)
    assert not any("reason=restart" in line for line in world.logs)


def test_a_leftover_deleted_meanwhile_is_skipped(world: World) -> None:
    async def body(vms: WorkVms) -> bool:
        await request(vms)
        vm = (await records.live(vms.deps.db))[0]
        await vms.delete(vm, reason="released")
        fresh = WorkVms(vms.deps)
        await fresh.reconcile([vm])
        return fresh.reconciled

    assert world.run(body) is True
    assert not any("adopted" in line or "reason=restart" in line for line in world.logs)


def test_a_leftover_whose_step_failed_is_tried_again_until_it_is_settled(world: World) -> None:
    """A real leftover of the old daemon never stays because its first step failed (HOT-59 review)."""

    async def body(vms: WorkVms) -> tuple[bool, bool]:
        await request(vms)
        vm = (await records.live(vms.deps.db))[0]
        await records.update(vms.deps.db, vm.id, state="starting")
        fresh = WorkVms(vms.deps)
        plain = fresh._take_up

        async def broken(_vm: Any, _statuses: Any, _held: Any, _evidence: Any) -> None:
            raise RuntimeError("once")

        fresh._take_up = broken  # type: ignore[method-assign,assignment]
        await fresh.reconcile(await fresh.left_over())
        first = fresh.reconciled
        fresh._take_up = plain  # type: ignore[method-assign]
        await fresh.reconcile(await fresh.left_over())
        return first, fresh.reconciled

    assert world.run(body) == (False, True)
    assert [row["state"] for row in rows(world)] == ["deleted"]


def test_a_leftover_beyond_the_slot_count_whose_step_failed_is_tried_again(world: World) -> None:
    """HOT-57 and HOT-59 together: the VM of a slot this daemon does not have stays a leftover when its step fails."""

    async def body(vms: WorkVms) -> tuple[bool, list[int]]:
        await request(vms)
        await request(vms, {}, session(CHILD, task_id=TASK_B))  # slot 1
        fewer = WorkVms(replace(vms.deps, settings=replace(vms.deps.settings, slots=1)))
        plain = fewer._take_up

        async def broken_beyond(vm: Any, statuses: Any, held: Any, evidence: Any) -> None:
            if vm.slot == 1:
                raise RuntimeError("once")
            await plain(vm, statuses, held, evidence)

        fewer._take_up = broken_beyond  # type: ignore[method-assign]
        await fewer.reconcile()
        return fewer.reconciled, [vm.slot for vm in fewer.left or []]

    assert world.run(body) == (False, [1])


def test_whether_a_vm_would_start_looks_at_the_offer_and_the_free_slots(world: World) -> None:
    """`can_start` (the CI controller's `capacity`): no while the device offers no work VM (here: the boundary does
    not hold), the admission refuses it or every slot is taken; `start_refusal` names which (the reason a queued CI
    check shows)."""

    async def body(vms: WorkVms) -> list[tuple[bool, str | None]]:
        async def look() -> tuple[bool, str | None]:
            return await vms.can_start(4), await vms.start_refusal(4, kind=CI)

        found = [await look()]
        world.boundary = False
        found.append(await look())
        world.boundary = True
        world.free_mib = 0
        found.append(await look())  # the admission's own reason
        world.free_mib = 1_000_000
        await request(vms)
        await request(vms, {}, session(CHILD, task_id=TASK_B))  # both slots taken
        found.append(await look())
        for invalid in (0, 13):
            with pytest.raises(OperationFailed) as caught:
                await vms.can_start(invalid)
            assert caught.value.code == "vm_size_invalid"
        return found

    assert world.run(body) == [(True, None), (False, "image"), (False, "memory"), (False, "slot")]


def test_a_refusal_of_the_admission_names_its_own_reason_and_never_counts_as_room(world: World) -> None:
    """`start_refusal` passes the admission's reason on (`cpu`, `turn`, ...: `admission.REASONS`); a refusal that names
    no reason, or one off that list, is still a refusal - `memory` -, never None (which the CI controller reads as
    `fits`)."""

    async def body(vms: WorkVms) -> list[tuple[bool, str | None]]:
        found = []
        for reason in ("cpu", "turn", None, "made up"):

            async def refused(memory_mib: int, own: Any = None, *, kind: str = "work", why: Any = reason) -> Any:
                return Verdict(False, why), 1_000_000

            vms._judged = refused  # type: ignore[method-assign]
            found.append((await vms.can_start(4), await vms.start_refusal(4, kind=CI)))
        return found

    assert world.run(body) == [(False, "cpu"), (False, "turn"), (False, "memory"), (False, "memory")]


def test_a_work_vm_whose_disk_the_device_cannot_hold_does_not_start(world: World) -> None:
    """#1855, ADR-2928: a work VM of 4 cores (60 GiB) needs 16 GiB of the measured free disk beside the reserve of
    20 GiB; one GiB short it does not start, and without a measurement the hub's judgement stands."""

    async def body(vms: WorkVms) -> list[tuple[bool, str | None]]:
        found = []
        for free in (20 + 15, 20 + 16, None):
            world.disk_free_gib = free
            found.append((await vms.can_start(4), await vms.start_refusal(4)))
        return found

    assert world.run(body) == [(False, DISK), (True, None), (True, None)]


def test_a_work_vm_whose_slot_home_is_gone_counts_as_deleted(world: World) -> None:
    """The volume hung elsewhere after the restart: the real slot command finds no home and no instance, so the
    reconciliation deletes the VMs left over without an error and the sweep has nothing to do again."""
    from agent_runner.vm.lima import Lima  # noqa: PLC0415
    from agent_runner.workvm.shell import SlotCommand  # noqa: PLC0415

    async def body(vms: WorkVms) -> int:
        await request(vms)
        command = SlotCommand(("wpwvm00", "wpwvm01"), home_root=str(world.tmp / "gone"))
        vms.deps.lima_for = lambda slot: Lima(command.sync_runner(slot), prefix="wp-t-")
        await WorkVms(vms.deps).reconcile()
        return await vms.sweep()

    assert world.run(body) == 0
    assert [row["state"] for row in rows(world)] == ["deleted"]
    assert not any("delete_failed" in line for line in world.logs)


def test_no_work_vm_is_offered_while_the_volume_is_missing(world: World) -> None:
    async def missing() -> bool:
        return False

    async def body(vms: WorkVms) -> tuple[str | None, bool, str | None, bool]:
        assert await vms.check_volume() is True  # the default: in place
        vms.deps.volume_ok = missing
        gone = await vms.available(), await vms.check_volume()
        vms.deps.settings = replace(vms.deps.settings, slots=0)
        return (*gone, await vms.available(), await vms.check_volume())

    assert world.run(body) == (None, False, None, True)
    assert world.logs.count("runner.workvm volume_missing") == 1


# -- the work VM of a login (ADR-100 section 3) --------------------------------------------------------------------

LOGIN = "0193000a-0000-7000-8000-0000000000f2"


def test_a_login_gets_an_ordinary_work_vm_and_never_one_of_the_warm_pool(world: World) -> None:
    """The size the hub names for every work VM, the image and the clone of a session's; the ready pool entry stays for
    the sessions. Without the hub's size nothing starts."""
    world.settings = replace(world.settings, slots=3, pool_size=1)

    async def body(vms: WorkVms) -> tuple[Any, Any, list[Pooled], list[Pooled]]:
        filled = await vms.pool_pass()
        assert filled == 1
        before = await records.pool(vms.deps.db)
        with pytest.raises(OperationFailed) as unnamed:
            await vms.obtain_login(LOGIN)
        assert (unnamed.value.code, rows(world)) == ("vm_size_invalid", [])
        hub_names(vms)
        login = await vms.obtain_login(LOGIN)
        ordinary = await vms.obtain(session(), scope="task", cpus=1)
        return login, ordinary, before, await records.pool(vms.deps.db)

    login, ordinary, before, after = world.run(body)
    assert [entry.lima_name for entry in after] == [entry.lima_name for entry in before]
    assert (login.cpus, login.memory_mib, login.disk_gib) == (1, 2048, 15)
    same = ("image", "cpus", "memory_mib", "disk_gib")
    assert [getattr(login, name) for name in same] == [getattr(ordinary, name) for name in same]
    assert (login.scope, ordinary.scope) == ("login", "task")


def never_asked(vms: WorkVms) -> None:
    """The runner is connected, and a login asks the hub for no ticket."""

    async def send(_data: Any) -> str:
        raise AssertionError("a login has no task the hub gives a ticket for")

    vms.deps.start_request = send


def test_a_login_waits_in_the_queue_of_a_busy_connected_device(world: World) -> None:
    """It stands in the device's queue and admission like every other start, seen by the device's sample, until the
    device has room; then it gets its VM."""
    world.settings = replace(world.settings, queue_seconds=900)
    world.free_mib = 0
    seen: list[tuple[int, int, Any]] = []

    async def body(vms: WorkVms) -> Any:
        hub_names(vms)
        never_asked(vms)

        def look(found: World) -> None:
            [waiting] = vms.queue
            seen.append((vms.deps.admission.queued(), len(found.instances), waiting.task_id))
            if len(seen) == 3:
                found.free_mib = 1_000_000

        world.on_sleep = look
        vm = await vms.obtain_login(LOGIN, patience=300)
        assert (vms.queue, vms.deps.admission.queued()) == ([], 0)
        return vm

    assert world.run(body).state == "running"
    assert seen == [(1, 0, None)] * 3
    assert any("runner.workvm admission_wait" in line and "reason=memory" in line for line in world.logs)


def test_a_login_gives_its_place_up_after_its_patience(world: World) -> None:
    """The bound leaves the login's request time for the relay to its owner; the device's own bound stays longer."""
    world.settings = replace(world.settings, queue_seconds=900)
    world.free_mib = 0

    async def body(vms: WorkVms) -> OperationFailed:
        hub_names(vms)
        never_asked(vms)
        with pytest.raises(OperationFailed) as caught:
            await vms.obtain_login(LOGIN, patience=60)
        assert (vms.queue, vms.deps.admission.queued()) == ([], 0)
        return caught.value

    assert world.run(body).code == "timeout"
    assert 60 <= sum(world.sleeps) < 120
    assert (rows(world), world.instances) == ([], {})


def test_a_login_cancelled_while_it_waits_leaves_nothing_behind(world: World) -> None:
    world.settings = replace(world.settings, queue_seconds=900)
    world.free_mib = 0

    async def body(vms: WorkVms) -> None:
        hub_names(vms)
        never_asked(vms)
        waiting = asyncio.create_task(vms.obtain_login(LOGIN, patience=300))

        def cancel(_world: World) -> None:
            waiting.cancel()

        world.on_sleep = cancel
        with pytest.raises(asyncio.CancelledError):
            await waiting
        assert (vms.queue, vms.deps.admission.queued()) == ([], 0)
        async with vms.deps.db.connection() as conn:
            [left] = await (await conn.execute("SELECT count(*) FROM runner.workvm_wait")).fetchall()
        assert left == (0,)

    world.run(body)
    assert (rows(world), world.instances) == ([], {})


@pytest.mark.parametrize("moment", ["boot", "hand-over"])
def test_a_login_cancelled_before_it_has_its_work_vm_leaves_none(
    world: World, monkeypatch: pytest.MonkeyPatch, moment: str
) -> None:
    """The VM exists already - it boots, or it runs and was not handed over yet - and no login knows it: it is deleted
    with the login, as no pass takes the VM of a login."""

    async def body(vms: WorkVms) -> None:
        hub_names(vms)
        never_asked(vms)
        waiting = asyncio.create_task(vms.obtain_login(LOGIN, patience=300))
        leave = vms._leave

        async def base_for(_slot: int, image: str) -> str:
            waiting.cancel()
            return image

        async def left(waiter: Any) -> None:
            await leave(waiter)
            assert [row["state"] for row in rows(world)] == ["running"]
            waiting.cancel()
            await asyncio.sleep(0)

        if moment == "boot":
            vms.deps.base_for = base_for
        else:
            monkeypatch.setattr(vms, "_leave", left)
        with pytest.raises(asyncio.CancelledError):
            await waiting
        assert (vms.queue, vms.deps.admission.queued()) == ([], 0)

    world.run(body)
    assert [(row["scope"], row["state"]) for row in rows(world)] == [("login", "deleted")]
    assert world.instances == {}


def test_a_login_takes_no_room_that_comes_after_its_patience(world: World) -> None:
    """The room comes at the very look that ends the wait: the login's request needs the time left for the link, and
    another start gets the room."""
    world.settings = replace(world.settings, queue_seconds=900)
    world.free_mib = 0

    async def body(vms: WorkVms) -> str:
        hub_names(vms)
        never_asked(vms)

        def late(found: World) -> None:
            if sum(found.sleeps) >= 60:
                found.free_mib = 1_000_000

        world.on_sleep = late
        with pytest.raises(OperationFailed) as caught:
            await vms.obtain_login(LOGIN, patience=60)
        return caught.value.code

    assert world.run(body) == "timeout"
    assert world.free_mib == 1_000_000
    assert (rows(world), world.instances) == ([], {})


@pytest.mark.parametrize("end", ["started", "failed", "timeout", "cancelled"])
def test_the_wait_of_a_login_is_no_alarm(world: World, monkeypatch: pytest.MonkeyPatch, end: str) -> None:
    """A login waits up to its patience by design: however that ends, the alarm `workvm_start_wait` stays silent, and
    the mirror the doctor judges the queue by does not name it. Both count for the release's operational check."""
    world.settings = replace(world.settings, queue_seconds=900)
    world.free_mib = 0
    monkeypatch.setattr(manager_module, "SLOW_QUEUE_SECONDS", -1.0)
    if end == "failed":
        world.fail.add("start")
    mirrored: list[int] = []

    async def body(vms: WorkVms) -> int:
        hub_names(vms)
        never_asked(vms)
        waiting = asyncio.create_task(vms.obtain_login(LOGIN, patience=60))

        def look(found: World) -> None:
            with psycopg.connect(world.dsn, autocommit=True) as conn:
                [(count,)] = conn.execute("SELECT count(*) FROM runner.workvm_wait").fetchall()
            mirrored.append(count)
            if end == "cancelled":
                waiting.cancel()
            elif end != "timeout":
                found.free_mib = 1_000_000

        world.on_sleep = look
        await asyncio.gather(waiting, return_exceptions=True)
        assert not vms.alarms
        return vms.start_times.slow

    assert world.run(body) == 0
    assert mirrored
    assert set(mirrored) == {0}
    assert not any("workvm_start_wait" in line for line in world.logs)


def test_the_work_vm_of_a_login_is_no_sessions_and_is_gone_after_it(world: World) -> None:
    """It serves one login: while it runs no session finds it, and afterwards it is neither kept stopped nor put into
    the warm pool; a session's next VM is a new one. A restart of the runner deletes one whose login went with it."""
    world.settings = replace(world.settings, slots=3, pool_size=1)

    async def body(vms: WorkVms) -> None:
        hub_names(vms)
        login = await vms.obtain_login(LOGIN)
        assert await records.for_session(vms.deps.db, task_id=TASK, session_id=SESSION) is None
        own = await request(vms, {"cpus": 1})
        assert own["workvm_id"] != login.id
        await vms.delete(login, reason="login_ended")
        assert login.lima_name not in world.instances
        assert await records.pool(vms.deps.db) == []
        later = await vms.obtain(session(CHILD, task_id=TASK_B), scope="task", cpus=1)
        assert later.id != login.id
        assert later.lima_name != login.lima_name
        left = await vms.obtain_login("0193000a-0000-7000-8000-0000000000f3")
        await WorkVms(vms.deps).reconcile()
        assert left.lima_name not in world.instances
        states = {row["id"]: row["state"] for row in rows(world)}
        assert (states[login.id], states[left.id]) == ("deleted", "deleted")

    world.run(body)


def test_login_vms_need_no_session_count_for_no_limit_are_borne_by_the_device_and_go_with_the_login(
    world: World,
) -> None:
    from agent_runner.workvm import billing_vms  # noqa: PLC0415

    # no number of VMs per organization or owner any more (ADR-075 addendum 2): no session bears a login VM, the
    # device does (`bearer_kind` `device`, recorded towards a hub that takes such items; owner rule of 2026-12-14)
    world.settings = manager_module.Settings(**{**world.settings.__dict__, "slots": 3})

    async def body(vms: WorkVms) -> tuple[Any, Any, list[Any], Any]:
        hub_names(vms)
        first = await vms.obtain_login("0193000a-0000-7000-8000-0000000000a1")
        second = await vms.obtain_login("0193000a-0000-7000-8000-0000000000a2")
        task_vm = await request(vms)  # a further slot for a task VM
        async with vms.deps.db.connection() as conn:
            billed = await billing_vms.VMS(None, conn)
        await vms.delete(first, reason="login_ended")
        return first, second, billed, task_vm

    first, second, billed, task_vm = world.run(body)
    assert (first.scope, first.session_id, first.task_id, first.owner_id) == (
        "login",
        "0193000a-0000-7000-8000-0000000000a1",
        manager_module.NO_ID,
        None,
    )
    assert second.slot != first.slot
    assert [vm.vm_id for vm in billed if vm.sessions] == [task_vm["workvm_id"]]
    logins = sorted((vm.vm_id, vm.sessions, vm.bearer_kind) for vm in billed if not vm.sessions)
    assert logins == sorted([(first.id, (), "device"), (second.id, (), "device")])
    states = {row["id"]: row["state"] for row in rows(world)}
    assert (states[first.id], states[second.id]) == ("deleted", "running")


def test_no_login_vm_without_a_ready_image(world: World) -> None:
    world.image = None
    with pytest.raises(OperationFailed) as caught:
        world.run(lambda vms: vms.obtain_login("0193000a-0000-7000-8000-0000000000a1"))
    assert caught.value.code == "workvm_unavailable"


def test_a_central_wait_has_no_local_slot_or_memory_ticket(world: World) -> None:
    actions = []

    async def body(vms: WorkVms) -> dict[str, Any]:
        async def send(data: Any) -> str:
            actions.append(data["action"])
            assert vms.deps.admission.queued() == 0
            if data["action"] == "close":
                return "closed"
            assert not vms.queue
            return "waiting" if len(actions) == 1 else "grant"

        vms.deps.start_request = send
        answer = await request(vms)
        assert not vms.hub_calls
        assert not vms.queue
        return answer

    assert world.run(body)["created"]
    assert actions == ["poll", "poll", "close"]


def test_central_wait_cancelled_during_poll_closes_ticket(world: World) -> None:
    actions = []

    async def body(vms: WorkVms) -> None:
        entered = asyncio.Event()

        async def send(data: Any) -> str:
            actions.append(data["action"])
            if data["action"] == "close":
                return "closed"
            entered.set()
            await asyncio.Event().wait()
            raise AssertionError

        vms.deps.start_request = send
        pending = asyncio.create_task(request(vms))
        await entered.wait()
        assert not vms.queue
        assert vms.deps.admission.queued() == 0
        pending.cancel()
        with pytest.raises(asyncio.CancelledError):
            await pending
        assert not vms.hub_calls
        assert not vms.queue

    world.run(body)
    assert actions == ["poll", "close"]


def test_central_wait_returns_physical_refusal_without_a_local_hold(world: World) -> None:
    actions = []
    world.free_mib = 1

    async def body(vms: WorkVms) -> dict[str, Any]:
        async def send(data: Any) -> str:
            actions.append(data["action"])
            assert not vms.queue
            assert vms.deps.admission.queued() == 0
            if data["action"] == "refuse":
                world.free_mib = 100_000
                return "waiting"
            return "closed" if data["action"] == "close" else "grant"

        vms.deps.start_request = send
        return await request(vms)

    assert world.run(body)["created"]
    assert actions == ["poll", "refuse", "poll", "close"]


def test_central_wait_survives_a_poll_the_hub_did_not_answer(world: World) -> None:
    """A hub that does not answer one poll (transport, 429, 5xx: `NO_ANSWER`) costs only that poll: the same ticket
    asks again with the same action, and the start goes on (13-work-vm.md section 2)."""
    sent: list[tuple[str, str]] = []
    world.free_mib = 1

    async def body(vms: WorkVms) -> dict[str, Any]:
        async def send(data: Any) -> str:
            sent.append((data["action"], data["ticket"]))
            if data["action"] == "close":
                return "closed"
            if len(sent) == 1:
                return NO_ANSWER
            if data["action"] == "refuse" and sum(1 for action, _ in sent if action == "refuse") == 1:
                return NO_ANSWER
            if data["action"] == "refuse":
                world.free_mib = 100_000
                return "waiting"
            return "grant"

        vms.deps.start_request = send
        return await request(vms)

    assert world.run(body)["created"]
    assert [action for action, _ in sent] == ["poll", "poll", "refuse", "refuse", "poll", "close"]
    assert len({ticket for _, ticket in sent}) == 1


def test_central_request_the_hub_ended_is_retryable(world: World) -> None:
    async def body(vms: WorkVms) -> None:
        async def send(data: Any) -> str:
            return "closed"

        vms.deps.start_request = send
        await request(vms)

    with pytest.raises(OperationFailed) as caught:
        world.run(body)
    assert (caught.value.code, caught.value.retryable) == ("workvm_unavailable", True)


def test_a_central_time_out_asks_again_after_61_s(world: World) -> None:
    """A central wait that gets no grant within `WORKVM_QUEUE_SECONDS` answers `timeout`, retryable, with `retry_after`
    61 s (`ASK_AGAIN_S`): no place is kept on the runner (05-runner.md section 3.7)."""
    world.settings = replace(world.settings, queue_seconds=4)
    actions: list[str] = []

    async def body(vms: WorkVms) -> None:
        async def send(data: Any) -> str:
            actions.append(data["action"])
            return "closed" if data["action"] == "close" else "waiting"

        vms.deps.start_request = send
        await request(vms)

    with pytest.raises(OperationFailed) as caught:
        world.run(body)
    failure = caught.value
    assert (failure.code, failure.retryable, failure.retry_after) == ("timeout", True, manager_module.ASK_AGAIN_S)
    assert manager_module.ASK_AGAIN_S == 61.0
    assert actions[-1] == "close"
