"""The waiting and run time of a task's test runs and work VM jobs (ADR-477 section 6; twin of
`web/src/core/consumption/machines.ts`).

The hub never sees these: they live in the task's sealed events - `test.run` (`ready_ms`: the wait for the test VM,
`duration_ms`: the run), `workvm.run` (a job of a work VM or a dedicated Mac) and `workvm.state` (a work VM from its
request, `requested_at`, or its row's `started_at` from an older runner, to its end). `machines(...)` takes the
verified bodies (with the time of their event) and gives:

- **test runs**, the newest state of each run: requested at (its start once the VM was ready, `started_at`, minus the
  wait), waiting until its VM was ready (`ready_ms`), run time (`duration_ms`; while it runs, the time since its start),
  result (`state`; an `error` with reason `vm_lost` is `lost`) and the size it reserved: the cores and MiB of a run
  of the VM packages (1 core, 2 GiB RAM and 15 GiB disk each, owner rules of 2026-12-14), for a run written before
  them the cores and MiB of its old size name from the hub's `sizes` (history; null for a size it does not name;
  `size` names the old name, null for a run of the packages). A run still waiting for its VM has no event yet: it
  appears once its VM is ready;
- **jobs**, the newest state of each job: a work VM's waiting time is the time from its request (`requested_at` of its
  state, before any wait in the capacity queue; from an older runner the earliest `started_at`) to its `created` state
  event; the first job of that VM waited for it (requested at = its start minus the wait), every later job found the
  VM ready (waiting 0). Run time `duration_ms` (while it runs, the time since its start), result `state` (`lost`:
  its VM was released while it ran), the size of its VM (none for a dedicated Mac: its size is no work VM size);
- **summary**: counts per result and the summed waiting and run times; `unmeasured` counts the test runs and the work
  VMs that were up without a measured row - the use inside them is "not measured". The capacity the VMs reserved is
  the hub's (`total.equivalent.resources` of `GET /v1/tasks/{task}/consumption`: vCPU-hours and GiB-hours), never
  computed here; a reservation is never use.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from typing import Any

from agent_platform.workvm import _ms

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


def _capacity(run: Mapping[str, Any], sizes: Mapping[str, Any]) -> Mapping[str, Any] | None:
    """The cores and MiB a test run reserved: its own `cpus` and `memory_mib` (a run of the VM packages), else the
    hub's figures of its old size name (history), else None."""
    if isinstance(run.get("cpus"), int) and isinstance(run.get("memory_mib"), int):
        return {"cpus": run["cpus"], "memory_mib": run["memory_mib"]}
    capacity = sizes.get(str(run.get("size")))
    return capacity if isinstance(capacity, dict) else None


def test_runs(
    items: Iterable[tuple[str, Mapping[str, Any]]], now: int, sizes: Mapping[str, Any]
) -> list[dict[str, Any]]:
    """The test runs of `(ts, test.run body)` pairs (module docstring), newest request first. A run starts once its
    VM is ready (`started_at`): it was requested `ready_ms` earlier; while it runs its run time grows to `now`.
    `sizes`: the hub's cores and MiB of each size."""
    rows = []
    for run in _latest(items, "run_id").values():
        capacity = _capacity(run, sizes)
        lost = run["state"] == "error" and run["reason"] == "vm_lost"
        started = _ms(run["started_at"])
        ran = max(0, now - started) if run["state"] == "running" else int(run["duration_ms"])
        rows.append(
            {
                "run_id": run["run_id"],
                "requested_at_ms": started - int(run["ready_ms"]),
                "waiting_ms": int(run["ready_ms"]),
                "run_ms": ran,
                "result": LOST if lost else run["state"],
                "size": run.get("size"),
                "cpus": capacity["cpus"] if capacity is not None else None,
                "memory_mib": capacity["memory_mib"] if capacity is not None else None,
            }
        )
    return sorted(rows, key=lambda row: (row["requested_at_ms"], row["run_id"]), reverse=True)


def vm_waits(states: Iterable[tuple[str, Mapping[str, Any]]], now: int) -> dict[str, dict[str, Any]]:
    """Per work VM of `(ts, workvm.state body)` pairs: its size, cores and memory, its waiting time (from its request
    - `requested_at`, before any wait in the capacity queue; from an older runner the earliest `started_at` - to the
    first `created` event; still waiting: to `now`) and the time it was up - from each `created` event to the end of
    its `stopped` or `deleted` state, or to `now` while it runs."""
    found: dict[str, dict[str, Any]] = {}
    for ts, state in states:
        asked = _ms(state.get("requested_at") or state["started_at"])
        vm = found.setdefault(
            str(state["workvm_id"]),
            {"requested": asked, "ready": None, "since": None, "ended": None, "up_ms": 0},
        )
        vm["requested"] = min(vm["requested"], asked)
        vm.update(size=state.get("size"), cpus=int(state["cpus"]), memory_mib=int(state["memory_mib"]))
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


def jobs(
    items: Iterable[tuple[str, Mapping[str, Any]]], vms: Mapping[str, Mapping[str, Any]], now: int
) -> list[dict[str, Any]]:
    """The jobs of `(ts, workvm.run body)` pairs (module docstring), newest request first; while a job runs its run
    time grows to `now` (the runner writes its state only at its start and its end)."""
    latest = _latest(items, "job_id")
    first: dict[str, str] = {}
    for job in sorted(latest.values(), key=lambda job: (_ms(job["started_at"]), job["job_id"])):
        first.setdefault(str(job["workvm_id"]), str(job["job_id"]))
    rows = []
    for job in latest.values():
        vm = vms.get(str(job["workvm_id"]))
        waited = vm["waiting_ms"] if vm is not None and first[str(job["workvm_id"])] == job["job_id"] else 0
        started = _ms(job["started_at"])
        rows.append(
            {
                "job_id": job["job_id"],
                "workvm_id": job["workvm_id"],
                "requested_at_ms": started - waited,
                "waiting_ms": waited,
                "run_ms": max(0, now - started) if job["state"] == "running" else int(job["duration_ms"]),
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
    *,
    sizes: Mapping[str, Any],
    measured: Iterable[str] = (),
) -> dict[str, Any]:
    """The test runs, the jobs and their summary (module docstring); `sizes`: the hub's cores and MiB of each size;
    `measured`: the work VMs the hub has CPU and memory of - the use inside every other VM that was up, and inside
    every test VM, is not measured (`unmeasured`)."""
    tests = test_runs(runs, now, sizes)
    vms = vm_waits(states, now)
    found = jobs(job_items, vms, now)
    known = set(measured)
    unmeasured = {
        "test_runs": len(tests),
        "workvms": sum(1 for vm_id, vm in vms.items() if vm["up_ms"] > 0 and vm_id not in known),
    }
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
            "unmeasured": unmeasured,
        },
    }


def measured_workvms(rows: object) -> list[str]:
    """The IDs of the work VMs of the hub's `workvms` breakdown (those it has CPU and memory of); a malformed list
    names none."""
    if not isinstance(rows, list):
        return []
    return [str(row["workvm_id"]) for row in rows if isinstance(row, dict) and "workvm_id" in row]
