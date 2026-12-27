"""Work VM manager (JOB-TIMELINE; docs/platform/spec/08-monitoring.md section 4.1): every command of `workvm_exec` that
ends - also one that is `lost` at teardown - sends the memory timeline its job helper sampled to the hub, and the
teardown waits for it."""

from __future__ import annotations

from collections.abc import Mapping
from pathlib import Path
from typing import Any

import pytest

from agent_runner.github import snapshot
from agent_runner.store.migrate import migrate
from agent_runner.workvm.jobs import JobView, WorkVmError
from agent_runner.workvm.manager import Identity, Run, WorkVms

from .kit import ORG, SESSION, START, TASK, WG, World, session

TIMELINE: dict[str, Any] = {
    "interval_ms": 5000,
    "step_ms": 5000,
    "started_at": 1,
    "ended_at": 2,
    "peak_bytes": 4096,
    "oom_kills": 0,
    "samples": [[0, 1024, 8192, 0, 0, 0], [5000, 4096, 512, 50.0, 25.0, 4_000_000]],
}


DISK: dict[str, Any] = {
    "flushes": {"count": 0, "total_ms": 0, "slowest_ms": None, "slowest_at_ms": None},
    "writes": {"count": 2, "total_ms": 400, "slowest_ms": 200, "slowest_at_ms": 900},
    "slow_seconds": 1,
    "stall_ms": 100,
    "stall_at_ms": 700,
}


@pytest.fixture
def world(runner_dsn: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> World:
    assert migrate(runner_dsn).status == "applied"
    created = World(dsn=runner_dsn, tmp=tmp_path)

    async def guest_for(env: Any, local: Any) -> Any:
        return created.guest()

    monkeypatch.setattr(snapshot, "guest_for", guest_for)
    return created


def test_an_ended_command_and_a_lost_one_report_their_timelines(world: World) -> None:
    world.reported = []
    world.timelines["*"] = TIMELINE
    world.scripts["make"] = (b"ok\n", "running", None)
    world.scripts["serve"] = (b"", "running", None)

    async def body(vms: WorkVms) -> tuple[str, str]:
        await vms.request(session(), {"cpus": 4})
        made = await vms.call(None, session(), "workvm_exec", {"cpus": 4, "command": "make", "sync": "none"})
        served = await vms.call(None, session(), "workvm_exec", {"cpus": 4, "command": "serve", "sync": "none"})
        job = world.helper.jobs[made["job_id"]]
        job.state, job.exit_code = "exited", 0
        await vms.call(None, session(), "workvm_output", {"job_id": made["job_id"]})
        await vms.release(session(), {})  # `serve` still runs: lost at the teardown, which waits for the reports
        return made["job_id"], served["job_id"]

    made, served = world.run(body)
    by_job = {item["job_id"]: item for item in world.reported}
    assert set(by_job) == {made, served}
    for item in by_job.values():
        assert (item["run_id"], item["session_id"], item["peak_bytes"]) == (None, SESSION, 4096)
        assert item["samples"] == TIMELINE["samples"]
    assert len([call for call in world.shell_calls if call[1] == "memory"]) == 2


@pytest.mark.parametrize("taken", [True, False])
def test_the_disk_record_goes_along_while_the_hub_takes_it(world: World, taken: bool) -> None:
    """JOB-DISK: `report_job_disk` of the device state decides at the end of each command."""
    world.reported = []
    world.timelines["*"] = TIMELINE
    world.disk_record = DISK
    world.scripts["make"] = (b"ok\n", "exited", 0)

    async def body(vms: WorkVms) -> None:
        vms.deps.reports_job_disk = lambda: taken
        await vms.request(session(), {"cpus": 4})
        made = await vms.call(None, session(), "workvm_exec", {"cpus": 4, "command": "make", "sync": "none"})
        await vms.call(None, session(), "workvm_output", {"job_id": made["job_id"]})
        await vms.release(session(), {})

    world.run(body)
    (item,) = world.reported
    assert item.get("disk") == (DISK if taken else None)
    assert len([call for call in world.shell_calls if call[1] == "disk"]) == int(taken)


def test_without_a_reporter_no_timeline_is_read(world: World) -> None:
    world.scripts["make"] = (b"ok\n", "exited", 0)

    async def body(vms: WorkVms) -> None:
        await vms.request(session(), {"cpus": 4})
        made = await vms.call(None, session(), "workvm_exec", {"cpus": 4, "command": "make", "sync": "none"})
        await vms.call(None, session(), "workvm_output", {"job_id": made["job_id"]})
        await vms.release(session(), {})

    world.run(body)
    assert [call for call in world.shell_calls if call[1] == "memory"] == []


def test_a_timeline_of_a_vm_that_is_already_gone_is_not_read(world: World) -> None:
    world.reported = []
    run = Run(
        identity=Identity(ORG, WG, TASK, SESSION),
        workvm_id="wvm-99999999",
        command="make",
        started_at=START,
    )

    async def body(vms: WorkVms) -> None:
        await vms._remembered(run, "j-0a1b2c3d4e5f")

    world.run(body)
    assert world.reported == []
    assert world.shell_calls == []


def test_a_vm_whose_alarm_is_raised_is_not_asked_for_a_timeline(world: World) -> None:
    """HOT-45: the teardown of a silent VM does not wait for calls that time out, so its jobs get no timeline."""
    world.reported = []
    world.timelines["*"] = TIMELINE
    run = Run(
        identity=Identity(ORG, WG, TASK, SESSION),
        workvm_id="wvm-0a1b2c3d",
        command="make",
        started_at=START,
    )

    async def body(vms: WorkVms) -> bool:
        vms.alerted.add(run.workvm_id)
        vms._remember(run, "j-0a1b2c3d4e5f")
        return bool(vms.captures.get(run.workvm_id))

    assert world.run(body) is False
    assert world.reported == []
    assert world.shell_calls == []
    assert "runner.workvm job_memory_missing job_id=j-0a1b2c3d4e5f reason=unresponsive" in world.logs


def test_a_job_whose_vm_did_not_answer_at_teardown_is_not_asked_for_its_timeline(world: World) -> None:
    """HOT-45: a VM that did not answer for a running job at its teardown (before its alarm is raised) is not asked
    again for that job's timeline - the teardown would only wait for another call that times out."""
    world.reported = []
    world.timelines["*"] = TIMELINE
    world.scripts["serve"] = (b"", "running", None)

    async def body(vms: WorkVms) -> str:
        await vms.request(session(), {"cpus": 4})
        served = await vms.call(None, session(), "workvm_exec", {"cpus": 4, "command": "serve", "sync": "none"})

        async def silent(vm: Any, arguments: Mapping[str, Any], command: str | None = None) -> JobView:
            raise WorkVmError("workvm_timeout")

        vms._wait = silent  # type: ignore[method-assign]
        await vms.release(session(), {})
        return str(served["job_id"])

    job = world.run(body)
    assert world.reported == []
    assert [call for call in world.shell_calls if call[1] == "memory"] == []
    assert f"runner.workvm job_memory_missing job_id={job} reason=unresponsive" in world.logs
