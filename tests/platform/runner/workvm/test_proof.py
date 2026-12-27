"""U-RUN-workvm proof: `agent-runner workvm prove` and the daemon's answer (`workvm/proof.py`, platform-release.md §2).

| Case | Answer |
|---|---|
| the boundary holds, a work VM starts and answers, the boundary still holds | proven, the VM is gone |
| the boundary does not hold, before the start or beside the running VM | `boundary` |
| no slots, no image, no volume, no room, a VM that does not start, a daemon that still reconciles | that cause |
| test runs that outlived the restart hold the missing RAM, disk or slot, the boundary holds | `test_runs`, no fault |
| the CPU refuses the VM, or their VMs hold too little or an unknown part | `no_room` |
| warm reserve VMs are ready, but no new VM starts | `start` |
| the VM cannot be deleted | `delete`; proven once the sweep deleted it |
| the device settles meanwhile | asked again, then proven |
| an old or unreadable request | dropped without an answer |
| no daemon answers | `silent`, the request is withdrawn |
"""

from __future__ import annotations

import asyncio
import dataclasses
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import psycopg
import pytest
from psycopg.rows import dict_row

from agent_runner.cli import run_cli
from agent_runner.metrics.workvm import PROC_ARGV
from agent_runner.store.cluster import ClusterTools
from agent_runner.store.migrate import migrate
from agent_runner.vm import diskfit
from agent_runner.workvm import cli, firewall, proof, records, service
from agent_runner.workvm.jobs import ShellResult
from agent_runner.workvm.manager import WorkVms

from .kit import SESSION, World
from .test_records import ROW

REQUEST = "0193000a-0000-7000-8000-0000000000a1"
FAILED_START = "runner.workvm proof_start_failed"


@pytest.fixture
def world(runner_dsn: str, tmp_path: Path) -> World:
    assert migrate(runner_dsn).status == "applied"
    return World(dsn=runner_dsn, tmp=tmp_path)


def rows(world: World) -> list[dict[str, Any]]:
    with psycopg.connect(world.dsn, autocommit=True, row_factory=dict_row) as conn:
        return list(conn.execute("SELECT state, slot, scope, delete_reason FROM runner.workvm ORDER BY slot, id"))


def prove(world: World, change: Callable[[WorkVms], None] = lambda _vms: None) -> str | None:
    async def body(vms: WorkVms) -> str | None:
        vms.reconciled = True
        change(vms)
        return await proof.prove(vms, REQUEST)

    return world.run(body)


def test_a_boundary_that_holds_and_a_work_vm_that_starts_are_the_proof(world: World) -> None:
    assert prove(world) is None
    [vm] = rows(world)
    assert (vm["scope"], vm["state"], vm["delete_reason"]) == ("login", "deleted", "released")
    assert ("clone", vm["slot"]) in world.calls  # a real instance ran and went
    assert world.instances == {}
    assert world.events == []  # nothing of it reaches the hub


def test_a_boundary_that_does_not_hold_starts_nothing(world: World) -> None:
    """2026-12-26: the filter names slots the running daemon did not count (`anchor_mismatch`)."""
    world.boundary = False
    assert prove(world) == "boundary"
    assert rows(world) == []
    assert sum(world.sleeps) == proof.SETTLE_S


def test_a_boundary_that_breaks_beside_the_running_vm_is_no_proof(world: World) -> None:
    looks = iter([True, False])

    async def look() -> bool:
        return next(looks)

    assert prove(world, lambda vms: setattr(vms.deps, "boundary_look", look)) == "boundary"
    assert [row["state"] for row in rows(world)] == ["deleted"]


def test_a_device_that_settles_is_asked_again(world: World) -> None:
    world.boundary = False

    def back(found: World) -> None:
        found.boundary = len(found.sleeps) >= 3

    world.on_sleep = back
    assert prove(world) is None
    assert world.sleeps[:3] == [proof.RETRY_S] * 3


@pytest.mark.parametrize("cause", ["starting", "slots", "image", "volume", "start", "no_room"])
def test_each_other_cause_is_named(world: World, cause: str) -> None:
    def change(vms: WorkVms) -> None:
        if cause == "starting":
            vms.reconciled = False
        elif cause == "slots":
            vms.deps.settings = dataclasses.replace(vms.deps.settings, slots=0)

    if cause == "image":
        world.image = None
    elif cause == "volume":
        world.volume = False
    elif cause == "start":
        world.fail = {"start"}
    elif cause == "no_room":
        world.free_mib = 0
    assert prove(world, change) == cause
    assert all(row["state"] == "deleted" for row in rows(world))


@pytest.mark.parametrize(
    ("case", "answer"),
    [
        ("memory", proof.OCCUPIED),
        ("standalone", proof.OCCUPIED),
        ("disk", proof.OCCUPIED),
        ("slot", proof.OCCUPIED),
        ("boundary", "boundary"),
        ("cpu", "no_room"),
        ("untouched", "no_room"),
        ("silent", "no_room"),
        ("unwritten", "no_room"),
        ("gone", "no_room"),
    ],
)
def test_only_test_runs_that_hold_the_missing_room_are_no_fault_of_the_device(
    world: World, case: str, answer: str
) -> None:
    """Test runs outlive the restart (ADR-3021). A device that lacks more room than their VMs really hold - never their
    configured size - has a fault, and so has one whose CPU refuses the VM (`cpu`: a free slot, enough RAM and disk, an
    idle kept VM) or whose boundary does not hold at the last look."""
    vm = dataclasses.replace(ROW, scope="run", session_id=SESSION, memory_mib=65536, disk_gib=200)
    refusal = {"standalone": "memory", "boundary": "memory", "untouched": "memory", "silent": "memory"}
    refusal |= {"gone": "memory", "unwritten": "disk"}
    settled: list[str | None] = []

    async def look() -> bool:
        return case != "boundary" or not settled

    async def connected(_request: Any) -> str:
        raise AssertionError("a login VM asks the hub for no ticket")

    async def busy() -> float:
        return 1.0

    async def shell(argv: Any, **_limits: Any) -> ShellResult:
        assert argv == PROC_ARGV
        free_kib = (65 if case == "untouched" else 32) * 1024**2
        text = f"MemTotal: {66 * 1024**2} kB\nMemFree: {free_kib} kB\nMemAvailable: {60 * 1024**2} kB\n"
        return ShellResult(255 if case == "silent" else 0, text.encode(), False)

    async def disk_measured(_pool_gib: int) -> diskfit.Figures:
        """At the reserve (`disk`, `unwritten`), else with room; the VM wrote 30 GiB or 1 GiB beside its base."""
        free = diskfit.RESERVE_MIN_MIB * diskfit.MIB + (0 if case in ("disk", "unwritten") else 100 * diskfit.GIB)
        wrote = (1 if case == "unwritten" else 30) * diskfit.GIB
        disk = diskfit.Disk(200 * diskfit.GIB, 5 * diskfit.GIB + wrote, True, 5 * diskfit.GIB, vm.lima_name)
        return diskfit.figures(free, None, [disk]) or pytest.fail("no figures")

    async def body(vms: WorkVms) -> str | None:
        vms.reconciled = True
        vms.deps.boundary_look = look
        vms.deps.shell_for = lambda _vm: shell
        vms.deps.disk_measured = disk_measured
        if case != "standalone":
            vms.deps.start_request = connected
        if case == "cpu":
            vms.deps.admission.cpu_load = busy
            vms.deps.admission.cpu_load_max = 0.85
        elif case not in ("disk", "unwritten", "slot"):
            world.free_mib = 0
        if case != "gone":
            await records.insert(vms.deps.db, vm)
        vms.kept_runs.add(vm.id)
        judge = vms.held_by_runs

        async def held(cpus: int, reason: str | None) -> bool:
            settled.append(reason)
            return await judge(cpus, reason)

        vms.held_by_runs = held  # type: ignore[method-assign]
        return await proof.prove(vms, REQUEST)

    if case == "slot":
        world.settings = dataclasses.replace(world.settings, slots=1)
    assert world.run(body) == answer
    assert settled == [refusal.get(case, case)]
    assert sum(world.sleeps) >= proof.SETTLE_S
    assert world.logs[-1] == f"{FAILED_START} error=timeout held_back={settled[0]}"


def test_a_ready_reserve_vm_is_no_proof_that_one_starts(world: World) -> None:
    world.settings = dataclasses.replace(world.settings, pool_size=1, slots=3)

    async def body(vms: WorkVms) -> tuple[int, str | None]:
        vms.reconciled = True
        filled = await vms.pool_pass()
        world.fail = {"start"}
        return filled, await proof.prove(vms, REQUEST)

    assert world.run(body) == (1, "start")


def test_the_proof_starts_a_vm_of_the_size_of_a_work_vm(world: World) -> None:
    assert prove(world) is None
    with psycopg.connect(world.dsn, autocommit=True) as conn:
        assert conn.execute("SELECT cpus FROM runner.workvm").fetchall() == [(1,)]


@pytest.mark.parametrize("swept", [True, False])
def test_a_vm_that_stays_is_no_proof(world: World, swept: bool) -> None:
    world.fail = {"delete"}

    async def body(vms: WorkVms) -> str | None:
        vms.reconciled = True
        wait = vms.deps.sleep

        async def sleep(seconds: float) -> None:
            await wait(seconds)
            if swept:  # the daemon's next pass
                world.fail = set()
                assert await vms.sweep() == 1

        vms.deps.sleep = sleep
        return await proof.prove(vms, REQUEST)

    assert world.run(body) == (None if swept else "delete")
    assert [row["state"] for row in rows(world)] == ["deleted" if swept else "deleting"]
    assert sum(world.sleeps) == (proof.RETRY_S if swept else proof.GONE_S)


def answered(world: World, value: str) -> list[tuple[str, str]]:
    with psycopg.connect(world.dsn, autocommit=True) as conn:
        conn.execute(proof._SET, (proof.REQUEST_KEY, value))

    async def body(vms: WorkVms) -> None:
        vms.reconciled = True
        await proof.answer(vms)
        await proof.answer(vms)  # nothing is asked any more

    world.run(body)
    with psycopg.connect(world.dsn, autocommit=True) as conn:
        query = "SELECT key, value FROM runner.sync_state WHERE key LIKE 'workvm_proof%' ORDER BY key"
        return [(str(key), str(found)) for key, found in conn.execute(query)]


def test_the_daemon_answers_a_request_once(world: World) -> None:
    at = world.now.strftime(proof.TIME_FORMAT)
    assert answered(world, f"{REQUEST} {at}") == [(proof.RESULT_KEY, f"{REQUEST} -")]
    assert len(rows(world)) == 1
    world.boundary = False
    at = world.now.strftime(proof.TIME_FORMAT)
    assert answered(world, f"{REQUEST} {at}") == [(proof.RESULT_KEY, f"{REQUEST} boundary")]


@pytest.mark.parametrize("old", [True, False])
def test_a_request_nobody_waits_for_starts_no_vm(world: World, old: bool) -> None:
    at = (world.now - timedelta(seconds=proof.WAIT_S)).strftime(proof.TIME_FORMAT)
    assert answered(world, f"{REQUEST} {at}" if old else "not a request") == []
    assert rows(world) == []


# -- the command ------------------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("reply", "code", "said"),
    [
        ("-", 0, "state=proven cause=-"),
        ("boundary", 1, "state=failed cause=boundary"),
        (proof.OCCUPIED, 0, "state=occupied cause=test_runs"),
        (None, 1, "state=failed cause=silent"),
    ],
)
def test_the_command_asks_the_running_daemon(
    make_host: Callable[..., Any],
    runner_home: Path,
    runner_dsn: str,
    monkeypatch: pytest.MonkeyPatch,
    *,
    reply: str | None,
    code: int,
    said: str,
) -> None:
    assert migrate(runner_dsn).status == "applied"
    now = [100.0]
    conn = psycopg.connect(runner_dsn, autocommit=True)

    def sleep(seconds: float) -> None:
        now[0] += seconds
        row = conn.execute(proof._GET, (proof.REQUEST_KEY,)).fetchone()
        assert row is not None
        request = proof._open(str(row[0]), datetime.now(UTC))
        assert request is not None
        # an answer to an earlier request is none to this one
        conn.execute(proof._SET, (proof.RESULT_KEY, f"{request} {reply}" if reply else f"{REQUEST} -"))

    monkeypatch.setattr(cli, "time", SimpleNamespace(monotonic=lambda: now[0], sleep=sleep))
    tools = ClusterTools(
        ensure=lambda path: "postgresql://unused",
        stop=lambda path: None,
        create_database=lambda admin, name: runner_dsn,
        exists=lambda path: True,
    )
    captured = make_host({"AGENT_RUNNER_HOME": str(runner_home), "PATH": "/usr/bin:/bin"}, cluster=tools)
    assert run_cli(["workvm", "prove"], captured.host) == code
    seconds = 2 if reply else proof.WAIT_S
    assert captured.stdout.getvalue() == f"runner.workvm.proof {said} seconds={seconds}\n"
    left = conn.execute(proof._GET, (proof.REQUEST_KEY,)).fetchone()
    assert (left is None) == (reply is None)  # withdrawn; an answered one the daemon takes away
    conn.close()


def test_a_fresh_look_is_never_the_cached_answer(monkeypatch: pytest.MonkeyPatch) -> None:
    states = iter([(), ("anchor_mismatch",)])
    monkeypatch.setattr(service, "boundary_status", lambda *_args: firewall.Status(next(states), None))
    boundary = service.Boundary(SimpleNamespace(workvm_slots_self=False), [])

    async def body() -> tuple[bool, bool, bool]:
        return await boundary(), await boundary(), await boundary.fresh()

    assert asyncio.run(body()) == (True, True, False)
