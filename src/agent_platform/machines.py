"""The waiting and run time of a task's test runs (ADR-477 section 6; twin of `web/src/core/consumption/machines.ts`).

The hub never sees these: they live in the task's sealed `test.run` events (`ready_ms`: the wait for the test VM,
`duration_ms`: the run). A work VM is not logged (ADR-3022): its measured runtime, CPU and memory are the hub's
(`workvms` of `GET /v1/tasks/{task}/consumption`), and of its jobs only those stored before that are known.
`machines(...)` takes the verified bodies (with the time of their event) and gives:

- **test runs**, the newest state of each run: requested at (its start once the VM was ready, `started_at`, minus the
  wait), waiting until its VM was ready (`ready_ms`), run time (`duration_ms`; while it runs, the time since its start),
  result (`state`; an `error` with reason `vm_lost` is `lost`) and the size it reserved: the cores and MiB of a run
  of the VM packages (1 core, 2 GiB RAM and 15 GiB disk each, owner rules of 2026-12-14), for a run written before
  them the cores and MiB of its old size name from the hub's `sizes` (history; null for a size it does not name;
  `size` names the old name, null for a run of the packages). A run still waiting for its VM has no event yet: it
  appears once its VM is ready;
- **stored jobs** (`workvm.run`), the newest state of each: its machine, started at, run time and result. Nothing
  follows them, so nothing of them grows: of a job whose newest state is `running` the end is not known
  (`unended`: never recorded, or its event removed by the cleanup class of 2026-12, ADR-111); its run time is null
  and no part of the sum. `jobs_note` says that they end with the release that stopped recording
  them, null for a task without any;
- **summary**: counts per result and the summed waiting and run times; `unmeasured` counts the test runs - the use
  inside them is "not measured". The capacity the VMs reserved is the hub's (`total.equivalent.resources` of
  `GET /v1/tasks/{task}/consumption`: vCPU-hours and GiB-hours), never computed here; a reservation is never use.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from typing import Any

from agent_platform.workvm import _ms

LOST = "lost"
UNENDED = "unended"
"""The result of a stored job whose end is not known."""
JOBS_NOTE = (
    "only the jobs up to the release that stopped recording them (ADR-3022); later ones are not listed or summed"
)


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


def stored_jobs(items: Iterable[tuple[str, Mapping[str, Any]]]) -> list[dict[str, Any]]:
    """The jobs of `(ts, workvm.run body)` pairs (module docstring), newest start first."""
    rows = []
    for job in _latest(items, "job_id").values():
        ended = job["state"] != "running"
        rows.append(
            {
                "job_id": job["job_id"],
                "machine_id": job["workvm_id"],
                "started_at_ms": _ms(job["started_at"]),
                "run_ms": int(job["duration_ms"]) if ended else None,
                "result": job["state"] if ended else UNENDED,
            }
        )
    return sorted(rows, key=lambda row: (row["started_at_ms"], row["job_id"]), reverse=True)


def machines(
    runs: Iterable[tuple[str, Mapping[str, Any]]],
    job_items: Iterable[tuple[str, Mapping[str, Any]]],
    now: int,
    *,
    sizes: Mapping[str, Any],
) -> dict[str, Any]:
    """The test runs, the stored jobs and their summary (module docstring); `sizes`: the hub's cores and MiB of each
    size."""
    tests = test_runs(runs, now, sizes)
    jobs = stored_jobs(job_items)
    return {
        "test_runs": tests,
        "jobs": jobs,
        "jobs_note": JOBS_NOTE if jobs else None,
        "summary": {
            "test_runs": len(tests),
            "test_results": _counts(test["result"] for test in tests),
            "test_waiting_ms": sum(test["waiting_ms"] for test in tests),
            "test_run_ms": sum(test["run_ms"] for test in tests),
            "jobs": len(jobs),
            "job_results": _counts(job["result"] for job in jobs),
            "job_run_ms": sum(job["run_ms"] or 0 for job in jobs),
            "lost": sum(1 for test in tests if test["result"] == LOST),
            "unmeasured": {"test_runs": len(tests)},
        },
    }
