"""The waiting and run time of test runs and work VM jobs, with the size a run reserved from the hub's `sizes` (ADR-477
section 6; `agent_platform.machines`; the reserved capacity is the hub's): the owner's case of a test run that waited
12 min 16 s and ran 9 s, a lost run and a lost job, the first job of a work VM that waited for it, a VM still
starting, a stopped and restarted VM, and a job of a dedicated Mac (no work VM size)."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import Any

from agent_platform import machines, workvm
from agent_runner.crypto.encoding import format_time

NOW = datetime(2026, 12, 2, 12, 0, 0, tzinfo=UTC)
NOW_MS = int(NOW.timestamp() * 1000)
SIZES = {"standard": {"cpus": 4, "memory_mib": 8192, "disk_gib": 50}, "xlarge": {"cpus": 16, "memory_mib": 32768}}
"""The hub's `sizes` (a size it does not name has no cores and memory)."""


def at(minutes: float) -> str:
    """The time `minutes` before NOW."""
    return format_time(NOW - timedelta(minutes=minutes))


def run(run_id: str, **changes: Any) -> dict[str, Any]:
    body = {
        "run_id": run_id,
        "state": "passed",
        "reason": None,
        "size": "standard",
        "started_at": at(30),
        "ready_ms": 736_065,
        "duration_ms": 9066,
    }
    return {**body, **changes}


def state(vm: str, kind: str, started: float, **changes: Any) -> dict[str, Any]:
    body = {
        "workvm_id": vm,
        "state": kind,
        "size": "large",
        "cpus": 8,
        "memory_mib": 16384,
        "started_at": at(started),
        "ended_at": None,
    }
    return {**body, **changes}


def job(job_id: str, vm: str, started: float, **changes: Any) -> dict[str, Any]:
    body = {"job_id": job_id, "workvm_id": vm, "state": "exited", "started_at": at(started), "duration_ms": 60_000}
    return {**body, **changes}


def test_the_owners_test_run_and_a_lost_one() -> None:
    first = run("tr-000000000001")
    found = machines.machines(
        [
            (at(30), {**first, "state": "running", "duration_ms": 0}),
            (at(17), first),
            (at(10), run("tr-000000000002", state="error", reason="vm_lost", started_at=at(12), size="xlarge")),
            (at(5), run("tr-000000000003", state="failed", started_at=at(6), ready_ms=1000, duration_ms=2000)),
        ],
        [],
        [],
        NOW_MS,
        sizes=SIZES,
    )
    assert [(row["run_id"], row["result"]) for row in found["test_runs"]] == [
        ("tr-000000000003", "failed"),
        ("tr-000000000002", "lost"),
        ("tr-000000000001", "passed"),
    ]
    assert found["test_runs"][2] == {
        "run_id": "tr-000000000001",
        "requested_at_ms": NOW_MS - 30 * 60_000 - 736_065,  # it started once its VM was ready, 12 min 16 s later
        "waiting_ms": 736_065,
        "run_ms": 9066,
        "result": "passed",
        "size": "standard",
        "cpus": 4,
        "memory_mib": 8192,
    }
    summary = found["summary"]
    assert summary["test_results"] == {"failed": 1, "lost": 1, "passed": 1}
    assert (summary["test_runs"], summary["test_waiting_ms"], summary["test_run_ms"]) == (
        3,
        736_065 * 2 + 1000,
        9066 * 2 + 2000,
    )
    assert summary["lost"] == 1
    assert summary["unmeasured"] == {"test_runs": 3, "workvms": 0}  # the use inside a test VM is never measured
    assert (found["test_runs"][1]["cpus"], found["test_runs"][1]["memory_mib"]) == (16, 32768)
    # a size the hub's table does not name: the run keeps its size, without cores and memory
    [large] = machines.machines([(at(5), run("tr-000000000009", size="large"))], [], [], NOW_MS, sizes=SIZES)[
        "test_runs"
    ]
    assert (large["size"], large["cpus"], large["memory_mib"]) == ("large", None, None)


def test_a_run_and_a_vm_of_the_packages_name_their_cores() -> None:
    """VM packages (owner rule of 2026-12-14): a record written since names its cores, memory and disk and no size
    name; the reader shows them without the hub's `sizes`."""
    packaged = {key: value for key, value in run("tr-00000000000a").items() if key != "size"}
    packaged.update(cpus=6, memory_mib=12288, disk_gib=100)
    [row] = machines.machines([(at(5), packaged)], [], [], NOW_MS, sizes={})["test_runs"]
    assert (row["size"], row["cpus"], row["memory_mib"]) == (None, 6, 12288)
    vm = "wvm-0000000c"
    plain = {key: value for key, value in state(vm, "created", 10).items() if key != "size"}
    plain.update(cpus=2, memory_mib=4096)
    found = machines.machines([], [(at(9), job("j-00000000000c", vm, 9))], [(at(10), plain)], NOW_MS, sizes={})
    [first] = found["jobs"]
    assert (first["size"], first["cpus"], first["memory_mib"]) == (None, 2, 4096)


def test_jobs_wait_for_their_vm_only_once() -> None:
    vm, other, waiting, failed = "wvm-0a1b2c3d", "wvm-0000000b", "wvm-0000000c", "wvm-0000000d"
    states = [
        (at(40), state(vm, "starting", 40)),
        (at(38), state(vm, "created", 40)),  # ready after 2 min
        (at(20), state(vm, "stopped", 40, ended_at=at(20))),
        (at(10), state(vm, "created", 40)),  # started again: up until now
        (at(30), state(other, "created", 30, size="standard", cpus=4, memory_mib=8192)),
        (at(15), state(other, "deleted", 30, size="standard", cpus=4, memory_mib=8192, ended_at=at(15))),
        (at(5), state(waiting, "starting", 5)),  # still waiting for a slot
        (at(9), state(failed, "starting", 9)),
        (at(8), state(failed, "deleted", 9, reason="failed", ended_at=at(8))),  # its start failed after a minute
        (at(10), state(vm, "created", 40)),  # a repeated event of the running VM changes nothing
    ]
    items = [
        (at(37), job("j-000000000001", vm, 37)),
        (at(36), job("j-000000000001", vm, 37, state="lost", duration_ms=30_000)),
        (at(25), job("j-000000000002", vm, 25)),
        (at(29), job("j-000000000003", other, 29, state="killed")),
        (at(3), job("j-000000000004", "mac-0a1b2c3d", 3, state="running", duration_ms=1000)),
    ]
    found = machines.machines([], items, states, NOW_MS, sizes=SIZES)
    rows = {row["job_id"]: row for row in found["jobs"]}
    assert [row["job_id"] for row in found["jobs"]] == [
        "j-000000000004",
        "j-000000000002",
        "j-000000000003",
        "j-000000000001",
    ]
    first = rows["j-000000000001"]
    assert (first["waiting_ms"], first["result"], first["run_ms"], first["cpus"]) == (120_000, "lost", 30_000, 8)
    assert first["requested_at_ms"] == NOW_MS - 37 * 60_000 - 120_000
    assert rows["j-000000000002"]["waiting_ms"] == 0  # the VM was ready
    assert rows["j-000000000003"]["waiting_ms"] == 0  # its VM was ready at once
    mac_job = rows["j-000000000004"]
    assert (mac_job["size"], mac_job["cpus"], mac_job["memory_mib"], mac_job["waiting_ms"]) == (None, None, None, 0)
    # a running job's run time grows to now (its state names only the duration of its first write)
    assert mac_job["run_ms"] == 3 * 60_000
    summary = found["summary"]
    assert summary["job_results"] == {"exited": 1, "killed": 1, "lost": 1, "running": 1}
    assert (summary["jobs"], summary["job_waiting_ms"], summary["job_run_ms"], summary["lost"]) == (
        4,
        120_000,
        30_000 + 60_000 * 2 + 3 * 60_000,
        1,
    )
    vms = machines.vm_waits(states, NOW_MS)
    # up from ready until stopped (18 min) and again since its restart (10 min)
    assert (vms[vm]["waiting_ms"], vms[vm]["up_ms"]) == (120_000, 28 * 60_000)
    assert (vms[other]["waiting_ms"], vms[other]["up_ms"]) == (0, 15 * 60_000)
    assert (vms[waiting]["waiting_ms"], vms[waiting]["up_ms"]) == (5 * 60_000, 0)
    assert (vms[failed]["waiting_ms"], vms[failed]["up_ms"]) == (60_000, 0)


def test_a_running_run_grows_and_a_queued_vm_waits_from_its_request() -> None:
    running = run("tr-000000000005", state="running", started_at=at(2), ready_ms=30_000, duration_ms=0)
    found = machines.machines([(at(2), running)], [], [], NOW_MS, sizes=SIZES)
    assert (found["test_runs"][0]["run_ms"], found["test_runs"][0]["result"]) == (2 * 60_000, "running")
    # a VM that waited 10 min in the capacity queue: its row (`started_at`) came after the wait, its request before
    vm = "wvm-0000000f"
    states = [
        (at(20), state(vm, "created", 21, requested_at=at(31))),
        (at(10), state(vm, "deleted", 21, ended_at=at(10))),
    ]
    waited = machines.vm_waits(states, NOW_MS)[vm]
    assert (waited["waiting_ms"], waited["up_ms"]) == (11 * 60_000, 10 * 60_000)
    # the use inside a work VM that was up and has no measured row is not measured
    assert machines.machines([], [], states, NOW_MS, sizes=SIZES)["summary"]["unmeasured"] == {
        "test_runs": 0,
        "workvms": 1,
    }
    assert machines.machines([], [], states, NOW_MS, sizes=SIZES, measured=[vm])["summary"]["unmeasured"] == {
        "test_runs": 0,
        "workvms": 0,
    }


def test_every_state_of_the_contract_and_the_measured_work_vms() -> None:
    body = {**state("wvm-0a1b2c3d", "created", 5), "scope": "task", "implicit": False, "reason": None, "runtime_ms": 0}
    body |= {"disk_gib": 50}
    for kind in ("created", "deleted", "starting", "stopped"):
        assert workvm.parse_state({**body, "state": kind}) is not None
    assert workvm.parse_state({**body, "requested_at": at(6)}) is not None
    for broken in ({**body, "state": "gone"}, {**body, "requested_at": "soon"}, {**body, "extra": 1}, "x"):
        assert workvm.parse_state(broken) is None
    assert machines.measured_workvms([{"workvm_id": "wvm-0a1b2c3d"}, {"x": 1}, "y"]) == ["wvm-0a1b2c3d"]
    assert machines.measured_workvms(None) == []


def test_an_end_the_state_does_not_name_is_the_time_of_its_event() -> None:
    vm = "wvm-0000000e"
    states = [(at(4), state(vm, "created", 5)), (at(1), state(vm, "deleted", 5))]
    found = machines.vm_waits(states, NOW_MS)[vm]
    assert (found["waiting_ms"], found["up_ms"]) == (60_000, 3 * 60_000)


def test_nothing_ran() -> None:
    assert machines.machines([], [], [], NOW_MS, sizes=SIZES) == {
        "test_runs": [],
        "jobs": [],
        "summary": {
            "test_runs": 0,
            "test_results": {},
            "test_waiting_ms": 0,
            "test_run_ms": 0,
            "jobs": 0,
            "job_results": {},
            "job_waiting_ms": 0,
            "job_run_ms": 0,
            "lost": 0,
            "unmeasured": {"test_runs": 0, "workvms": 0},
        },
    }
