"""The waiting and run time of a task's test runs and work VM jobs, and the capacity their VMs reserved (ADR-477
section 6; twin of `web/src/core/consumption/machines.ts`).

The hub never sees these: they live in the task's sealed events - `test.run` (`ready_ms`: the wait for the test VM,
`duration_ms`: the run), `workvm.run` (a job of a work VM or a dedicated Mac) and `workvm.state` (a work VM from its
request, `started_at`, to its end). `machines(...)` takes the verified bodies (with the time of their event) and gives:

- **test runs**, the newest state of each run: requested at (`started_at`), waiting until its VM was ready
  (`ready_ms`), run time (`duration_ms`), result (`state`; an `error` with reason `vm_lost` is `lost`) and the size it
  reserved (cores and MiB of memory of the size);
- **jobs**, the newest state of each job: a work VM's waiting time is the time from its request (`started_at` of its
  state) to its `created` state event; the first job of that VM waited for it (requested at = its start minus the
  wait), every later job found the VM ready (waiting 0). Run time `duration_ms`, result `state` (`lost`: its VM was
  released while it ran), the size of its VM (none for a dedicated Mac: its size is no work VM size);
- **summary**: counts per result, the summed waiting and run times, and the capacity reserved over time - cores and
  GiB of memory times the time each VM was up after it was ready (test VMs while their run ran, work VMs from ready to
  their end or now) as core-hours and GiB-hours. A reservation is never use: the measured use is the hub's
  (`GET /v1/tasks/{task}/consumption`), and a VM without measurement is "not measured".
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from typing import Any

from agent_platform.workvm import _ms

SIZE_CAPACITY: Mapping[str, tuple[int, int]] = {"standard": (4, 8192), "large": (8, 16384), "xlarge": (16, 32768)}
"""Cores and MiB of memory a VM of each size reserves (`workvm_size` of contracts/ops/objects.json, 13-work-vm.md
section 2)."""
HOUR_MS = 3_600_000
MIB_PER_GIB = 1024
LOST = "lost"


def _latest(items: Iterable[tuple[str, Mapping[str, Any]]], key: str) -> dict[str, Mapping[str, Any]]:
    """The newest body per `key` of `(ts, body)` pairs in log order."""
    found: dict[str, Mapping[str, Any]] = {}
    for _ts, body in items:
        found[str(body[key])] = body
    return found


def _counts(results: Iterable[str]) -> dict[str, int]:
    counts: dict[str, int] = {}
    for result in results:
        counts[result] = counts.get(result, 0) + 1
    return dict(sorted(counts.items()))


def _reserved(cpus: int, memory_mib: int, ms: int) -> tuple[float, float]:
    """Core-hours and GiB-hours of `cpus` cores and `memory_mib` MiB held for `ms` milliseconds."""
    return cpus * ms / HOUR_MS, memory_mib / MIB_PER_GIB * ms / HOUR_MS


def test_runs(items: Iterable[tuple[str, Mapping[str, Any]]]) -> list[dict[str, Any]]:
    """The test runs of `(ts, test.run body)` pairs (module docstring), newest request first."""
    rows = []
    for run in _latest(items, "run_id").values():
        cpus, memory = SIZE_CAPACITY[str(run["size"])]
        lost = run["state"] == "error" and run["reason"] == "vm_lost"
        rows.append(
            {
                "run_id": run["run_id"],
                "requested_at": run["started_at"],
                "waiting_ms": int(run["ready_ms"]),
                "run_ms": int(run["duration_ms"]),
                "result": LOST if lost else run["state"],
                "size": run["size"],
                "cpus": cpus,
                "memory_mib": memory,
            }
        )
    return sorted(rows, key=lambda row: (row["requested_at"], row["run_id"]), reverse=True)


def vm_waits(states: Iterable[tuple[str, Mapping[str, Any]]], now: int) -> dict[str, dict[str, Any]]:
    """Per work VM of `(ts, workvm.state body)` pairs: its size, cores and memory, its waiting time (request to the
    first `created` event; still waiting: to `now`) and the time it was up - from each `created` event to the end of
    its `stopped` or `deleted` state, or to `now` while it runs."""
    found: dict[str, dict[str, Any]] = {}
    for ts, state in states:
        vm = found.setdefault(
            str(state["workvm_id"]),
            {"requested": _ms(state["started_at"]), "ready": None, "since": None, "ended": None, "up_ms": 0},
        )
        vm.update(size=state["size"], cpus=int(state["cpus"]), memory_mib=int(state["memory_mib"]))
        if state["state"] == "created":
            vm["ready"] = _ms(ts) if vm["ready"] is None else vm["ready"]
            vm["since"] = _ms(ts) if vm["since"] is None else vm["since"]
        elif state["state"] in ("deleted", "stopped"):
            # its end; an end the state does not name is the time of the event
            vm["ended"] = _ms(state["ended_at"] if state.get("ended_at") is not None else ts)
            if vm["since"] is not None:
                vm["up_ms"] += max(0, vm["ended"] - vm["since"])
                vm["since"] = None
    for vm in found.values():
        # a VM never ready waited until it ended (a failed start) or still waits
        until = vm["ready"] if vm["ready"] is not None else vm["ended"] if vm["ended"] is not None else now
        vm["waiting_ms"] = max(0, until - vm["requested"])
        if vm["since"] is not None:
            vm["up_ms"] += max(0, now - vm["since"])
    return found


def jobs(items: Iterable[tuple[str, Mapping[str, Any]]], vms: Mapping[str, Mapping[str, Any]]) -> list[dict[str, Any]]:
    """The jobs of `(ts, workvm.run body)` pairs (module docstring), newest request first."""
    latest = _latest(items, "job_id")
    first: dict[str, str] = {}
    for job in sorted(latest.values(), key=lambda job: (_ms(job["started_at"]), job["job_id"])):
        first.setdefault(str(job["workvm_id"]), str(job["job_id"]))
    rows = []
    for job in latest.values():
        vm = vms.get(str(job["workvm_id"]))
        waited = vm["waiting_ms"] if vm is not None and first[str(job["workvm_id"])] == job["job_id"] else 0
        rows.append(
            {
                "job_id": job["job_id"],
                "workvm_id": job["workvm_id"],
                "requested_at_ms": _ms(job["started_at"]) - waited,
                "waiting_ms": waited,
                "run_ms": int(job["duration_ms"]),
                "result": job["state"],
                "size": None if vm is None else vm["size"],
                "cpus": None if vm is None else vm["cpus"],
                "memory_mib": None if vm is None else vm["memory_mib"],
            }
        )
    return sorted(rows, key=lambda row: (row["requested_at_ms"], row["job_id"]), reverse=True)


def machines(
    runs: Iterable[tuple[str, Mapping[str, Any]]],
    job_items: Iterable[tuple[str, Mapping[str, Any]]],
    states: Iterable[tuple[str, Mapping[str, Any]]],
    now: int,
) -> dict[str, Any]:
    """The test runs, the jobs and their summary (module docstring)."""
    tests = test_runs(runs)
    vms = vm_waits(states, now)
    found = jobs(job_items, vms)
    core = gib = 0.0
    for test in tests:
        test_core, test_gib = _reserved(test["cpus"], test["memory_mib"], test["run_ms"])
        core, gib = core + test_core, gib + test_gib
    for vm in vms.values():
        vm_core, vm_gib = _reserved(vm["cpus"], vm["memory_mib"], vm["up_ms"])
        core, gib = core + vm_core, gib + vm_gib
    return {
        "test_runs": tests,
        "jobs": found,
        "summary": {
            "test_runs": len(tests),
            "test_results": _counts(test["result"] for test in tests),
            "test_waiting_ms": sum(test["waiting_ms"] for test in tests),
            "test_run_ms": sum(test["run_ms"] for test in tests),
            "jobs": len(found),
            "job_results": _counts(job["result"] for job in found),
            "job_waiting_ms": sum(job["waiting_ms"] for job in found),
            "job_run_ms": sum(job["run_ms"] for job in found),
            "lost": sum(1 for row in [*tests, *found] if row["result"] == LOST),
            "reserved_core_hours": core,
            "reserved_gib_hours": gib,
        },
    }
