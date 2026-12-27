"""The waiting and run time of test runs, with the size a run reserved from the hub's `sizes` (ADR-477 section 6;
`agent_platform.machines`; the reserved capacity is the hub's): the owner's case of a test run that waited 12 min 16 s
and ran 9 s, a lost run and a running one. A work VM is not logged (ADR-3022): its commands are no part of it."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import Any

from agent_platform import machines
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


def test_the_owners_test_run_and_a_lost_one() -> None:
    first = run("tr-000000000001")
    found = machines.machines(
        [
            (at(30), {**first, "state": "running", "duration_ms": 0}),
            (at(17), first),
            (at(10), run("tr-000000000002", state="error", reason="vm_lost", started_at=at(12), size="xlarge")),
            (at(5), run("tr-000000000003", state="failed", started_at=at(6), ready_ms=1000, duration_ms=2000)),
        ],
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
    assert summary["unmeasured"] == {"test_runs": 3}  # the use inside a test VM is never measured
    assert (found["test_runs"][1]["cpus"], found["test_runs"][1]["memory_mib"]) == (16, 32768)
    # a size the hub's table does not name: the run keeps its size, without cores and memory
    [large] = machines.machines([(at(5), run("tr-000000000009", size="large"))], NOW_MS, sizes=SIZES)["test_runs"]
    assert (large["size"], large["cpus"], large["memory_mib"]) == ("large", None, None)


def test_a_run_of_the_packages_names_its_cores() -> None:
    """VM packages (owner rule of 2026-12-14): a record written since names its cores, memory and disk and no size
    name; the reader shows them without the hub's `sizes`."""
    packaged = {key: value for key, value in run("tr-00000000000a").items() if key != "size"}
    packaged.update(cpus=6, memory_mib=12288, disk_gib=100)
    [row] = machines.machines([(at(5), packaged)], NOW_MS, sizes={})["test_runs"]
    assert (row["size"], row["cpus"], row["memory_mib"]) == (None, 6, 12288)


def test_a_running_run_grows() -> None:
    running = run("tr-000000000005", state="running", started_at=at(2), ready_ms=30_000, duration_ms=0)
    found = machines.machines([(at(2), running)], NOW_MS, sizes=SIZES)
    assert (found["test_runs"][0]["run_ms"], found["test_runs"][0]["result"]) == (2 * 60_000, "running")


def test_nothing_ran() -> None:
    assert machines.machines([], NOW_MS, sizes=SIZES) == {
        "test_runs": [],
        "summary": {
            "test_runs": 0,
            "test_results": {},
            "test_waiting_ms": 0,
            "test_run_ms": 0,
            "lost": 0,
            "unmeasured": {"test_runs": 0},
        },
    }
