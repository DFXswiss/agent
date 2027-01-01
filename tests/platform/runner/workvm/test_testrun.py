"""Test runs (docs/platform/spec/13-work-vm.md section 12, ADR-080) against a migrated store, a fake Lima, a fake job
helper and a fake guest: a fresh VM per run, the result, its tail and log reference, the teardown on every path,
duplicates, the host time limit, credit, cancellation and the restart."""

from __future__ import annotations

import asyncio
import hashlib
import json
import math
import os
from datetime import timedelta
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import psycopg
import pytest
from psycopg.rows import dict_row

from agent_runner import sealfile, vm_size
from agent_runner.crypto.encoding import format_time
from agent_runner.github import snapshot
from agent_runner.guestlink.errors import GuestRefused, GuestUnreachable
from agent_runner.operations.extensions import OperationContext, OperationFailed
from agent_runner.store.migrate import migrate
from agent_runner.workvm import jobs, records, shell, test_rule, testrun
from agent_runner.workvm import testrun as testrun_module
from agent_runner.workvm.jobs import ShellResult, WorkVmError
from agent_runner.workvm.manager import WORKSPACE, WorkVms
from agent_runner.workvm.records import WorkVm
from agent_runner.workvm.testrun import Spool, Store, summarize
from agent_runner.workvm.testrun import TestRuns as Runs

from .kit import ORG, SESSION, START, TASK, WG, World, session

OP = "0193000a-0000-7000-8000-0000000000f1"
OP_B = "0193000a-0000-7000-8000-0000000000f2"
ACTOR = "0193000a-0000-7000-8000-0000000000f3"


@pytest.fixture
def world(runner_dsn: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> World:
    assert migrate(runner_dsn).status == "applied"
    created = World(dsn=runner_dsn, tmp=tmp_path)
    created.workspace = {"repos/o/r/test_calc.py": b"assert 1 + 1 == 2\n"}

    async def guest_for(env: Any, local: Any) -> Any:
        return created.guest()

    monkeypatch.setattr(snapshot, "guest_for", guest_for)
    return created


class Clock:
    """A monotonic clock that advances by `step` seconds on every read."""

    def __init__(self, step: float = 0.0) -> None:
        self.now = 0.0
        self.step = step

    def __call__(self) -> float:
        self.now += self.step
        return self.now


def ctx(params: dict[str, Any], operation: str = OP, local: Any = None) -> OperationContext:
    op: Any = SimpleNamespace(id=operation, actor_id=ACTOR)
    return OperationContext(
        context=None, operation=op, session=local or session(), params=params, data={}, attempt=1, env="env"
    )


def runs_for(vms: WorkVms, *, clock: Clock | None = None, poll_seconds: float = 0.0) -> Runs:
    return Runs(
        workvms=vms,
        store=Store(db=vms.deps.db, emit=vms.deps.emit, now=vms.deps.now, log=vms.deps.log),
        poll_seconds=poll_seconds,
        clock=clock or Clock(),
    )


def nowhere(output_bytes: int) -> dict[str, Any]:
    """The log reference of a run's result: the size of its output, kept nowhere (ADR-080, addendum of 2026-12-12)."""
    return {"bytes": output_bytes, "kept": "nowhere"}


def run_rows(world: World) -> list[dict[str, Any]]:
    with psycopg.connect(world.dsn, autocommit=True, row_factory=dict_row) as conn:
        return list(
            conn.execute("SELECT run_id, state, result, workvm_id, digest FROM runner.test_run ORDER BY started_at")
        )


def vm_rows(world: World) -> list[dict[str, Any]]:
    with psycopg.connect(world.dsn, autocommit=True, row_factory=dict_row) as conn:
        return list(
            conn.execute(
                "SELECT id, scope, state, delete_reason, session_id::text AS s, triggered_by::text AS t"
                " FROM runner.workvm"
            )
        )


def events(world: World) -> list[dict[str, Any]]:
    return [body for _identity, kind, body in world.events if kind == "test.run"]


PYTEST_FAIL = b"collected 15 items\n...F..\n==== 3 failed, 12 passed, 1 skipped in 1.20s ====\n"


# -- a run ---------------------------------------------------------------------------------------------------------


def test_a_failing_run_gets_a_fresh_vm_keeps_its_tail_and_the_vm_goes(world: World) -> None:
    """The complete output is kept nowhere: the result names its size and `kept: nowhere`, and nothing of it is
    stored as a log object (ADR-080, addendum of 2026-12-12)."""
    world.scripts["pytest -q"] = (PYTEST_FAIL, "exited", 1)

    async def body(vms: WorkVms) -> dict[str, Any]:
        return await runs_for(vms).execute(
            ctx({"cpus": 4, "kind": "unit", "command": "pytest -q", "cwd": "/workspace/repos/o/r"})
        )

    result = world.run(body)
    assert result["state"] == "failed"
    assert result["exit_code"] == 1
    assert result["summary"] == {"passed": 12, "failed": 3, "skipped": 1, "errors": None}
    assert result["tail"].endswith("in 1.20s ====\n")
    assert result["log"] == nowhere(len(PYTEST_FAIL))
    assert result["reason"] is None
    assert result["run_id"].startswith("tr-")
    (vm,) = vm_rows(world)
    assert (vm["scope"], vm["state"], vm["delete_reason"], vm["s"]) == ("run", "deleted", "run_ended", SESSION)
    assert vm["t"] == ACTOR  # the run VM keeps the person whose instruction requested the run (ADR-083 section 2)
    assert world.instances == {}
    (row,) = run_rows(world)
    # the row keeps no output: the tail is the operation's result, sealed with the task's key (ADR-776 section 2a)
    kept = {key: value for key, value in result.items() if key != "tail"}
    assert (row["state"], row["result"], row["workvm_id"]) == ("failed", kept, vm["id"])
    started = world.started[0]
    assert (started["command"], started["cwd"], started["timeout"]) == ("pytest -q", "/workspace/repos/o/r", "3600")
    assert world.helper.applied[0][0] == "."
    running, final = events(world)
    assert (running["state"], running["ended_at"], running["operation_id"]) == ("running", None, OP)
    assert (final["state"], final["summary"], final["log"]) == ("failed", result["summary"], result["log"])
    # owner decision of 2026-12-12: the stored events carry no output; the session's answer keeps the tail
    assert all("tail" not in event for event in (running, final))
    assert "3 failed, 12 passed" not in json.dumps([running, final])
    assert not [kind for _i, kind, _b in world.events if kind == "workvm.state"]  # no VM writes one (ADR-3022)
    assert any(line.startswith("runner.testrun ready run_id=") for line in world.logs)


def test_a_run_event_keeps_only_the_program_name_of_its_command(world: World) -> None:
    """Owner decision of 2026-12-12: the `test.run` events keep the command's program name with the whole command's
    size, SHA-256 and line count, never a heredoc's body or a later line."""
    command = "cat > conftest.py <<'EOF'\nSECRET_FIXTURE = 1\nEOF\npytest -q"
    world.scripts[command] = (PYTEST_FAIL, "exited", 1)

    async def body(vms: WorkVms) -> dict[str, Any]:
        return await runs_for(vms).execute(ctx({"cpus": 4, "kind": "unit", "command": command}))

    result = world.run(body)
    assert result["tail"].endswith("in 1.20s ====\n")
    assert {event["command"] for event in events(world)} == {"cat"}
    measures = {(event["command_bytes"], event["command_sha256"], event["command_lines"]) for event in events(world)}
    assert measures == {(len(command.encode()), hashlib.sha256(command.encode()).hexdigest(), 4)}
    assert "SECRET_FIXTURE" not in json.dumps(events(world))


TIMELINE: dict[str, Any] = {
    "interval_ms": 5000,
    "step_ms": 5000,
    "started_at": 1,
    "ended_at": 2,
    "peak_bytes": 4096,
    "oom_kills": 1,
    "samples": [[0, 1024, 8192, 0, 0, 0], [5000, None, None, None, None, None], [10000, 4096, 512, 50.0, 25.0, 5]],
}


def test_the_memory_timeline_of_a_run_goes_to_the_hub_under_its_run_id(world: World) -> None:
    """JOB-TIMELINE: before its VM goes, the run's job timeline is read from the helper and reported with the run ID;
    a job killed by the OOM killer keeps that fact (`oom_kills`)."""
    world.scripts["pytest -q"] = (PYTEST_FAIL, "exited", 137)
    world.reported = []
    world.timelines["*"] = TIMELINE

    async def body(vms: WorkVms) -> dict[str, Any]:
        return await runs_for(vms).execute(ctx({"cpus": 4, "kind": "unit", "command": "pytest -q"}))

    result = world.run(body)
    (item,) = world.reported
    assert item["run_id"] == result["run_id"]
    assert (item["job_id"], item["workvm_id"], item["session_id"]) == (
        next(iter(world.helper.jobs)),
        vm_rows(world)[0]["id"],
        SESSION,
    )
    missed = [5000, None, None, None, None, None]
    assert (item["peak_bytes"], item["oom_kills"], item["samples"][1]) == (4096, 1, missed)
    assert ("memory" in {command for _vm, command in world.shell_calls}) is True


def test_the_disk_record_of_a_run_goes_along_while_the_hub_takes_it(world: World) -> None:
    """JOB-DISK: the record is asked for with the run's timeline, before its VM goes."""
    world.scripts["pytest -q"] = (PYTEST_FAIL, "exited", 1)
    world.reported = []
    world.timelines["*"] = TIMELINE
    quiet = {"count": 0, "total_ms": 0, "slowest_ms": None, "slowest_at_ms": None}
    world.disk_record = {"flushes": quiet, "writes": quiet, "slow_seconds": 0, "stall_ms": 90, "stall_at_ms": 14_000}

    async def body(vms: WorkVms) -> dict[str, Any]:
        vms.deps.reports_job_disk = lambda: True
        return await runs_for(vms).execute(ctx({"cpus": 4, "kind": "unit", "command": "pytest -q"}))

    world.run(body)
    (item,) = world.reported
    assert item["disk"] == world.disk_record


def test_the_timeline_window_is_the_job_s_own_start_and_end(world: World) -> None:
    """JOB-TIMELINE: the runner's window of a run's timeline begins when the helper started the job (not when the run
    was requested: a cold VM takes minutes) and ends when the job ended."""
    world.scripts["pytest -q"] = (PYTEST_FAIL, "exited", 1)
    world.reported = []
    world.timelines["*"] = TIMELINE  # the VM's own times lie far off: the runner's window counts
    world.now = START
    began = START + timedelta(minutes=3)

    async def body(vms: WorkVms) -> dict[str, Any]:
        original = vms.deps.shell_for

        def shell_for(vm: WorkVm) -> Any:
            call = original(vm)

            async def wrapped(argv: Any, **kwargs: Any) -> ShellResult:
                if "start" in list(argv):
                    world.now = began  # the VM was obtained and the workspace pushed in the meantime
                return await call(argv, **kwargs)

            return wrapped

        vms.deps.shell_for = shell_for
        return await runs_for(vms).execute(ctx({"cpus": 4, "kind": "unit", "command": "pytest -q"}))

    world.run(body)
    (item,) = world.reported
    assert (item["started_at"], item["ended_at"]) == (format_time(began), format_time(began))


def test_a_run_whose_vm_raised_its_alarm_is_not_asked_for_the_timeline(world: World) -> None:
    """HOT-45 at the teardown of a run's VM: a VM whose unresponsive alarm is raised is not asked (like
    `WorkVms._remember`); the run has no timeline and the log line says why."""
    world.scripts["pytest -q"] = (PYTEST_FAIL, "exited", 1)
    world.reported = []
    world.timelines["*"] = TIMELINE

    async def body(vms: WorkVms) -> dict[str, Any]:
        original = vms.deps.shell_for

        def shell_for(vm: WorkVm) -> Any:
            call = original(vm)

            async def wrapped(argv: Any, **kwargs: Any) -> ShellResult:
                answer = await call(argv, **kwargs)
                if argv[3] == "wait":  # the alarm rose while the run ended, right before the timeline's read
                    vms.alerted.add(vm.id)
                return answer

            return wrapped

        vms.deps.shell_for = shell_for
        vms.heard = lambda vm: None  # type: ignore[method-assign]  # an answer after it does not end the alarm here
        return await runs_for(vms).execute(ctx({"cpus": 4, "kind": "unit", "command": "pytest -q"}))

    world.run(body)
    assert world.reported == []
    assert any(line.endswith("reason=unresponsive") and "job_memory_missing" in line for line in world.logs)
    assert "memory" not in {command for _vm, command in world.shell_calls}


def test_a_run_whose_vm_stopped_answering_for_its_end_is_not_asked_for_the_timeline(world: World) -> None:
    """HOT-45 at the teardown of a run's VM: a VM that gave no answer when the run's end was read (`_keep`) is not
    asked for the timeline again, even without its alarm; the run has no timeline and the log line says why."""
    world.scripts["pytest"] = (PYTEST_FAIL, "exited", 1)
    world.reported = []
    world.timelines["*"] = TIMELINE

    async def body(vms: WorkVms) -> dict[str, Any]:
        runs = runs_for(vms)
        original = vms.deps.shell_for

        def shell_for(vm: WorkVm) -> Any:
            call = original(vm)

            async def wrapped(argv: Any, **kwargs: Any) -> ShellResult:
                if argv[3] == "wait" and argv[5] == "-1":  # the read of the job's end: the VM stopped answering
                    raise WorkVmError("workvm_timeout")
                answer = await call(argv, **kwargs)
                if argv[3] == "wait" and argv[5] == "0":  # the first poll brings only the first ten bytes
                    header, rest = answer.stdout.split(b"\n", 1)
                    head = json.loads(header) | {"body_bytes": 10, "state": "exited"}
                    return ShellResult(0, json.dumps(head).encode() + b"\n" + rest[:10], False)
                if argv[3] == "wait":
                    return ShellResult(124, b"", False)
                return answer

            return wrapped

        vms.deps.shell_for = shell_for
        result = await runs.execute(ctx({"cpus": 4, "kind": "unit", "command": "pytest"}))
        assert not vms.alerted  # no alarm: the failed read alone keeps the VM from being asked
        return result

    result = world.run(body)
    assert result["state"] == "failed"
    assert result["log"]["kept"] == "nowhere"
    assert world.reported == []
    assert any(line.endswith("reason=unresponsive") and "job_memory_missing" in line for line in world.logs)
    assert "memory" not in {command for _vm, command in world.shell_calls}


def test_a_run_without_a_timeline_logs_why(world: World) -> None:
    world.scripts["true"] = (b"", "exited", 0)
    world.reported = []

    async def body(vms: WorkVms) -> dict[str, Any]:
        return await runs_for(vms).execute(ctx({"cpus": 4, "kind": "lint", "command": "true"}))

    assert world.run(body)["state"] == "passed"
    assert world.reported == []
    assert any(line.endswith("reason=not_found") and "job_memory_missing" in line for line in world.logs)


def test_a_passing_run_without_output_has_no_log(world: World) -> None:
    world.scripts["true"] = (b"", "exited", 0)

    async def body(vms: WorkVms) -> dict[str, Any]:
        return await runs_for(vms).execute(ctx({"kind": "lint", "command": "true", "cpus": 4}))

    result = world.run(body)
    assert (result["state"], result["exit_code"], result["log"], result["summary"], result["tail"]) == (
        "passed",
        0,
        None,
        None,
        "",
    )


def test_a_time_limit_of_the_vm_and_a_killed_job(world: World) -> None:
    world.scripts["slow"] = (b"x", "timed_out", None)
    world.scripts["killed"] = (b"x", "killed", 137)

    async def body(vms: WorkVms) -> tuple[dict[str, Any], dict[str, Any]]:
        runs = runs_for(vms)
        first = await runs.execute(ctx({"cpus": 4, "kind": "unit", "command": "slow"}))
        second = await runs.execute(ctx({"cpus": 4, "kind": "unit", "command": "killed"}, OP_B))
        return first, second

    first, second = world.run(body)
    assert first["state"] == "timed_out"
    assert (second["state"], second["reason"], second["exit_code"]) == ("cancelled", "cancelled", 137)


def test_the_host_clock_ends_a_run_past_its_time_limit(world: World) -> None:
    world.scripts["forever"] = (b"still running\n", "running", None)

    async def body(vms: WorkVms) -> dict[str, Any]:
        return await runs_for(vms, clock=Clock(step=100.0)).execute(
            ctx({"cpus": 4, "kind": "integration", "command": "forever", "timeout_seconds": 120})
        )

    result = world.run(body)
    assert result["state"] == "timed_out"
    assert [command for _vm, command in world.shell_calls].count("kill") == 1
    assert vm_rows(world)[0]["state"] == "deleted"


def test_credit_used_up_cancels_a_running_run(world: World) -> None:
    world.scripts["forever"] = (b"", "running", None)

    async def body(vms: WorkVms) -> dict[str, Any]:
        runs = runs_for(vms)
        original = vms.deps.shell_for

        def shell_for(vm: WorkVm) -> Any:
            call = original(vm)

            async def wrapped(argv: Any, **kwargs: Any) -> ShellResult:
                if argv[3] == "wait":
                    world.exhausted.add(ORG)
                return await call(argv, **kwargs)

            return wrapped

        vms.deps.shell_for = shell_for
        return await runs.execute(ctx({"cpus": 4, "kind": "unit", "command": "forever"}))

    result = world.run(body)
    assert (result["state"], result["reason"]) == ("cancelled", "credit_exhausted")
    assert vm_rows(world)[0]["delete_reason"] == "credit_exhausted"


def test_no_run_starts_without_credit_and_the_checks_fail_the_operation(world: World) -> None:
    async def body(vms: WorkVms) -> list[str]:
        runs = runs_for(vms)
        codes: list[str] = []
        world.exhausted.add(ORG)
        for params in ({"cpus": 4, "kind": "unit", "command": "x"},):
            with pytest.raises(OperationFailed) as failed:
                await runs.execute(ctx(params))
            codes.append(failed.value.code)
        world.exhausted.clear()
        with pytest.raises(OperationFailed) as failed:
            await runs.execute(ctx({"kind": "unit", "command": "x", "cpus": 12}))
        codes.append(failed.value.code)
        world.boundary = False
        with pytest.raises(OperationFailed) as failed:
            await runs.execute(ctx({"cpus": 4, "kind": "unit", "command": "x"}))
        codes.append(failed.value.code)
        return codes

    assert world.run(body) == ["credit_exhausted", "limit_exceeded", "workvm_unavailable"]
    assert vm_rows(world) == []
    assert run_rows(world) == []


def test_a_workspace_above_the_limit_ends_the_operation_at_once(world: World) -> None:
    """Red before: `upstream_error`, retryable - the pipeline exported the same files four times within a minute and
    the session read a failure of the platform (production 2026-12-28)."""
    world.export_error = GuestRefused("files", 413, "size_exceeded")

    async def body(vms: WorkVms) -> OperationFailed:
        with pytest.raises(OperationFailed) as failed:
            await runs_for(vms).execute(ctx({"cpus": 4, "kind": "unit", "command": "x"}))
        return failed.value

    failed = world.run(body)
    assert (failed.code, failed.retryable) == ("limit_exceeded", False)
    assert "512 MiB, 100000 entries" in str(failed.message)
    assert vm_rows(world) == []
    assert run_rows(world) == []


@pytest.mark.parametrize(
    "error", [GuestUnreachable("guest_unreachable"), GuestRefused("files", 409, "state_conflict")], ids=["away", "busy"]
)
def test_an_unreadable_workspace_fails_the_operation_retryable(world: World, error: Exception) -> None:
    world.export_error = error

    async def body(vms: WorkVms) -> OperationFailed:
        with pytest.raises(OperationFailed) as failed:
            await runs_for(vms).execute(ctx({"cpus": 4, "kind": "unit", "command": "x"}))
        return failed.value

    failed = world.run(body)
    assert (failed.code, failed.retryable) == ("upstream_error", True)


def test_a_failed_transfer_start_or_lost_vm_ends_the_run_error_and_the_vm_goes(world: World) -> None:
    async def body(vms: WorkVms) -> list[tuple[str, str | None]]:
        runs = runs_for(vms, clock=Clock(step=100.0))
        found = []
        world.helper_fail["apply"] = ShellResult(1, b"", False)
        found.append(await runs.execute(ctx({"cpus": 4, "kind": "unit", "command": "a"}, OP)))
        del world.helper_fail["apply"]
        world.helper_fail["start"] = ShellResult(1, b"", False)
        found.append(await runs.execute(ctx({"cpus": 4, "kind": "unit", "command": "b"}, OP_B)))
        del world.helper_fail["start"]
        world.helper_fail["wait"] = ShellResult(0, b'{"error": "not_found"}\n', False)  # the VM forgot the job
        found.append(
            await runs.execute(ctx({"cpus": 4, "kind": "unit", "command": "c"}, "0193000a-0000-7000-8000-0000000000f3"))
        )
        world.helper_fail["wait"] = ShellResult(255, b"", False)  # the VM answers nothing any more
        found.append(
            await runs.execute(ctx({"cpus": 4, "kind": "unit", "command": "d"}, "0193000a-0000-7000-8000-0000000000f4"))
        )
        return [(result["state"], result["reason"]) for result in found]

    assert world.run(body) == [
        ("error", "transfer_failed"),
        ("error", "start_failed"),
        ("error", "vm_lost"),
        ("error", "vm_lost"),  # only after LOST_SECONDS without any answer
    ]
    assert all(row["state"] == "deleted" for row in vm_rows(world))
    assert world.instances == {}
    assert any(line.startswith("runner.testrun unresponsive run_id=") for line in world.logs)


def test_a_vm_that_answers_late_does_not_lose_the_run(world: World) -> None:
    """HOT-45: under full load the job helper did not answer one poll in time; before, the run ended `vm_lost` at once
    and the VM went with the output. Now the runner asks again, raises the alarm after two minutes of silence, and the
    run ends with its result once the VM answers."""
    world.scripts["pytest"] = (PYTEST_FAIL, "running", None)
    silent = {"polls": 0}

    async def body(vms: WorkVms) -> tuple[dict[str, Any], list[Any]]:
        runs = runs_for(vms, clock=Clock(step=10.0))
        original = vms.deps.shell_for
        alerts: list[Any] = []

        async def alert(vm: WorkVm, seconds: int) -> None:
            alerts.append((vm.scope, seconds))

        vms.deps.alert = alert

        def shell_for(vm: WorkVm) -> Any:
            call = original(vm)

            async def wrapped(argv: Any, **kwargs: Any) -> ShellResult:
                if argv[3] == "wait" and argv[5] != "-1":
                    silent["polls"] += 1
                    if silent["polls"] == 2:
                        world.helper.jobs[argv[4]].state, world.helper.jobs[argv[4]].exit_code = "exited", 1
                    if 2 <= silent["polls"] <= 6:
                        await vms.deps.sleep(30)  # the call took its time and then failed
                        return ShellResult(124, b"", False)
                return await call(argv, **kwargs)

            return wrapped

        vms.deps.shell_for = shell_for
        return await runs.execute(ctx({"cpus": 4, "kind": "unit", "command": "pytest"})), alerts

    result, alerts = world.run(body)
    assert (result["state"], result["exit_code"], result["reason"]) == ("failed", 1, None)
    assert result["summary"] == {"passed": 12, "failed": 3, "skipped": 1, "errors": None}
    assert result["log"] == nowhere(len(PYTEST_FAIL))
    assert alerts == [("run", 120)]  # once, at two minutes of silence
    assert any(line.startswith("runner.workvm answers_again workvm_id=") for line in world.logs)


def test_the_output_of_a_vm_that_stops_answering_is_kept(world: World) -> None:
    """HOT-45: what the run printed before its VM went silent is the run's tail; its log names that size."""
    world.scripts["pytest"] = (b"collected 15 items\n...F..", "running", None)

    async def body(vms: WorkVms) -> dict[str, Any]:
        runs = runs_for(vms, clock=Clock(step=100.0))
        original = vms.deps.shell_for

        def shell_for(vm: WorkVm) -> Any:
            call = original(vm)

            async def wrapped(argv: Any, **kwargs: Any) -> ShellResult:
                if argv[3] == "wait" and argv[5] != "0":
                    return ShellResult(124, b"", False)  # after the first poll: silence
                return await call(argv, **kwargs)

            return wrapped

        vms.deps.shell_for = shell_for
        return await runs.execute(ctx({"cpus": 4, "kind": "unit", "command": "pytest"}))

    result = world.run(body)
    assert (result["state"], result["reason"]) == ("error", "vm_lost")
    assert result["tail"] == "collected 15 items\n...F.."
    assert result["log"] == nowhere(len(b"collected 15 items\n...F.."))


def test_a_vm_that_delivers_the_rest_gives_the_tail_beyond_the_mirror(world: World) -> None:
    """The mirror holds only the first part of the output: the tail is read from the VM, and the log names the size of
    the whole output."""
    world.scripts["pytest"] = (PYTEST_FAIL, "exited", 1)

    async def body(vms: WorkVms) -> dict[str, Any]:
        runs = runs_for(vms)
        original = vms.deps.shell_for

        def shell_for(vm: WorkVm) -> Any:
            call = original(vm)

            async def wrapped(argv: Any, **kwargs: Any) -> ShellResult:
                answer = await call(argv, **kwargs)
                if argv[3] == "wait" and argv[5] == "0":  # the first poll brings only the first ten bytes
                    header, body = answer.stdout.split(b"\n", 1)
                    head = json.loads(header) | {"body_bytes": 10, "state": "exited"}
                    return ShellResult(0, json.dumps(head).encode() + b"\n" + body[:10], False)
                if argv[3] == "wait" and argv[5] != "-1":
                    return ShellResult(124, b"", False)
                return answer

            return wrapped

        vms.deps.shell_for = shell_for
        return await runs.execute(ctx({"cpus": 4, "kind": "unit", "command": "pytest"}))

    result = world.run(body)
    assert result["state"] == "failed"
    assert "3 failed" in result["tail"]
    assert result["log"] == nowhere(len(PYTEST_FAIL))


def test_a_time_limit_that_passes_while_the_vm_is_silent_ends_the_run_timed_out(world: World) -> None:
    world.helper_fail["wait"] = ShellResult(124, b"", False)

    async def body(vms: WorkVms) -> dict[str, Any]:
        return await runs_for(vms, clock=Clock(step=100.0)).execute(
            ctx({"cpus": 4, "kind": "unit", "command": "x", "timeout_seconds": 250})
        )

    result = world.run(body)
    assert (result["state"], result["reason"], result["log"]) == ("timed_out", None, None)


@pytest.mark.parametrize(
    ("case", "state", "asked"),
    [
        ("late", "timed_out", False),  # the time limit passed while the VM was silent
        ("stopped", "cancelled", False),  # credit used up after a poll the VM did not answer
        ("kill_failed", "timed_out", False),  # the VM did not answer the kill at the time limit
        ("answers", "timed_out", True),  # the VM answered every call: its timeline is read
        # a poll the VM did not answer, then the read of the job's end it did answer: the last call counts
        ("stopped_then_answers", "cancelled", True),
    ],
)
def test_a_run_that_ended_after_a_call_its_vm_did_not_answer_has_no_timeline(
    world: World, case: str, state: str, asked: bool
) -> None:
    """HOT-45: a run that ends right after a call for its job that the VM did not answer (a poll, the kill) does not ask
    that VM for the timeline before it goes; the log line says why. A VM that answered is asked."""
    world.scripts["forever"] = (b"still running\n", "running", None)
    world.reported = []
    world.timelines["*"] = TIMELINE
    if case in ("late", "stopped"):
        world.helper_fail["wait"] = ShellResult(124, b"", False)

    async def body(vms: WorkVms) -> dict[str, Any]:
        original = vms.deps.shell_for

        def shell_for(vm: WorkVm) -> Any:
            call = original(vm)

            async def wrapped(argv: Any, **kwargs: Any) -> ShellResult:
                if argv[3] == "wait" and case == "stopped":
                    world.exhausted.add(ORG)
                if argv[3] == "wait" and case == "stopped_then_answers" and argv[5] != "-1":
                    if argv[5] != "0":  # every poll after the first: silence, and the credit runs out
                        world.exhausted.add(ORG)
                        return ShellResult(124, b"", False)
                    answer = await call(argv, **kwargs)  # the first poll brings only the first five bytes
                    header, rest = answer.stdout.split(b"\n", 1)
                    head = json.loads(header) | {"body_bytes": 5}
                    return ShellResult(0, json.dumps(head).encode() + b"\n" + rest[:5], False)
                if argv[3] == "kill" and case == "kill_failed":
                    raise WorkVmError("workvm_timeout")
                return await call(argv, **kwargs)

            return wrapped

        vms.deps.shell_for = shell_for
        result = await runs_for(vms, clock=Clock(step=100.0)).execute(
            # the case that answers its read after a failed poll must end by the credit, before its time limit
            ctx(
                {
                    "cpus": 4,
                    "kind": "unit",
                    "command": "forever",
                    "timeout_seconds": 2500 if case == "stopped_then_answers" else 250,
                }
            )
        )
        assert not vms.alerted  # no alarm: the unanswered call alone keeps the VM from being asked
        return result

    result = world.run(body)
    assert result["state"] == state
    missing = any(line.endswith("reason=unresponsive") and "job_memory_missing" in line for line in world.logs)
    assert (len(world.reported), missing) == ((1, False) if asked else (0, True))
    assert ("memory" in {command for _vm, command in world.shell_calls}) is asked


def test_polls_mirror_in_pieces_and_wait_between_them(world: World, monkeypatch: pytest.MonkeyPatch) -> None:
    """A poll brings at most `MIRROR_BYTES`; a full piece is followed at once, a short one waits the rest of the poll
    interval (new output ends the helper's own wait early)."""
    monkeypatch.setattr(testrun, "MIRROR_BYTES", 4)
    world.scripts["noisy"] = (b"0123456789", "running", None)

    async def body(vms: WorkVms) -> dict[str, Any]:
        runs = runs_for(vms, poll_seconds=5.0)
        original = vms.deps.shell_for
        polls = {"n": 0}

        def shell_for(vm: WorkVm) -> Any:
            call = original(vm)

            async def wrapped(argv: Any, **kwargs: Any) -> ShellResult:
                answer = await call(argv, **kwargs)
                if argv[3] == "wait" and argv[5] != "-1":
                    polls["n"] += 1
                    if polls["n"] == 3:
                        world.helper.jobs[argv[4]].state, world.helper.jobs[argv[4]].exit_code = "exited", 0
                return answer

            return wrapped

        vms.deps.shell_for = shell_for
        return await runs.execute(ctx({"cpus": 4, "kind": "unit", "command": "noisy"}))

    result = world.run(body)
    assert result["state"] == "passed"
    assert (result["tail"], result["log"]) == ("0123456789", nowhere(10))  # the tail from the mirror
    assert world.sleeps == [5.0]  # only after the short third piece


def test_the_rest_of_an_ended_job_is_mirrored_before_its_result(world: World, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(testrun, "MIRROR_BYTES", 4)
    world.scripts["noisy"] = (b"0123456789", "exited", 3)

    async def body(vms: WorkVms) -> dict[str, Any]:
        return await runs_for(vms, poll_seconds=5.0).execute(ctx({"cpus": 4, "kind": "unit", "command": "noisy"}))

    result = world.run(body)
    assert (result["state"], result["exit_code"], result["tail"]) == ("failed", 3, "0123456789")
    assert world.sleeps == []


def test_the_host_mirror_keeps_the_last_part(tmp_path: Path) -> None:
    spool = Spool(tmp_path / "output", keep=4)
    assert spool.last(10) == b""
    spool.add(0, b"0123")
    spool.add(9, b"x")  # does not continue the mirror: not taken
    spool.add(4, b"")
    spool.add(4, b"4567")
    assert (spool.start, spool.end, spool.last(2)) == (0, 8, b"67")
    spool.add(8, b"8")  # more than twice `keep`: the front goes
    assert (spool.start, spool.end) == (5, 9)
    assert spool.last(100) == b"5678"
    assert list(tmp_path.iterdir()) == []  # under `SPOOL_PIECE` bytes: in memory only


def test_the_host_mirror_writes_sealed_pieces_and_drops_whole_ones_from_the_front(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """ADR-776 section 2b: the output on the host is written only as pieces sealed with the task's key."""
    monkeypatch.setattr(testrun_module, "SPOOL_PIECE", 4)
    scratch = tmp_path / "scratch"
    scratch.mkdir()
    sealfile.bind(scratch, sealfile.task_seal(TASK))
    try:
        spool = Spool(scratch / "output", keep=6)
        text = b"secret-output-of-a-test-run"
        for at in range(0, len(text), 3):
            spool.add(at, text[at : at + 3])
        assert spool.end == len(text)
        assert spool.start <= len(text) - 6
        assert spool.last(6) == text[-6:]
        assert spool.last(4) == text[-4:]
        files = sorted(scratch.iterdir())
        assert files  # pieces on disk, and only the ones the last `keep` bytes need
        assert all(int(path.name.rsplit(".", 1)[1]) + 6 >= spool.start for path in files)
        for path in files:
            assert b"secret" not in path.read_bytes()
            assert b"output" not in path.read_bytes()
    finally:
        sealfile.unbind(scratch)


def test_the_host_mirror_reads_from_a_later_piece_and_without_a_tail(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(testrun_module, "SPOOL_PIECE", 4)
    spool = Spool(tmp_path / "output", keep=100)
    for at in range(0, 12, 4):
        spool.add(at, b"abcdefghijkl"[at : at + 4])
    assert (len(spool.stored), bytes(spool.tail)) == (3, b"")  # every byte in a piece file, none in memory
    assert spool.last(3) == b"jkl"  # the first two pieces lie wholly before the bytes asked for
    assert spool.last(100) == b"abcdefghijkl"


def test_a_failing_event_keeps_the_result(world: World) -> None:
    world.scripts["pytest"] = (PYTEST_FAIL, "exited", 1)
    world.emit_error = RuntimeError("store down")

    async def body(vms: WorkVms) -> dict[str, Any]:
        return await runs_for(vms).execute(ctx({"cpus": 4, "kind": "unit", "command": "pytest"}))

    result = world.run(body)
    assert (result["state"], result["log"]) == ("failed", nowhere(len(PYTEST_FAIL)))
    assert "3 failed" in result["tail"]
    assert any("event_failed" in line for line in world.logs)


def test_a_cancelled_executor_still_tears_the_vm_down(world: World) -> None:
    world.scripts["forever"] = (b"", "running", None)

    async def body(vms: WorkVms) -> None:
        runs = runs_for(vms)
        original = vms.deps.shell_for
        started = asyncio.Event()

        def shell_for(vm: WorkVm) -> Any:
            call = original(vm)

            async def wrapped(argv: Any, **kwargs: Any) -> ShellResult:
                if argv[3] == "wait" and argv[5] != "-1":  # a poll (the tail read asks from the end)
                    started.set()
                    await asyncio.sleep(0.01)
                return await call(argv, **kwargs)

            return wrapped

        vms.deps.shell_for = shell_for
        task = asyncio.ensure_future(runs.execute(ctx({"cpus": 4, "kind": "unit", "command": "forever"})))
        await started.wait()
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        await asyncio.sleep(0.2)

    world.run(body)
    (row,) = run_rows(world)
    assert (row["state"], row["result"]["reason"]) == ("error", "restart")  # nothing was kept for the next runner
    assert vm_rows(world)[0]["state"] == "deleted"


# -- what the hub hears of the VM (ADR-4759) -------------------------------------------------------------------------


def reports(said: list[tuple[str, str]]) -> Any:
    """`TestRuns.report` that notes what the pipeline would tell the hub."""

    async def report(operation_id: str, word: str) -> None:
        said.append((operation_id, word))

    return report


@pytest.mark.parametrize("starts", [True, False])
def test_a_run_says_that_its_command_runs_once_it_started(world: World, starts: bool) -> None:
    """Rule E-106: only a command that runs in its VM is work, so a start that fails says nothing."""
    world.scripts["pytest"] = (PYTEST_FAIL, "exited", 1)
    said: list[tuple[str, str]] = []

    async def body(vms: WorkVms) -> dict[str, Any]:
        runs = runs_for(vms)
        runs.report = reports(said)
        if not starts:
            world.helper_fail["start"] = ShellResult(1, b"", False)
        return await runs.execute(ctx({"cpus": 4, "kind": "unit", "command": "pytest"}, OP))

    result = world.run(body)
    assert result["state"] == ("failed" if starts else "error")
    assert said == ([(OP, "running")] if starts else [])


# -- duplicates and cancellation -----------------------------------------------------------------------------------


def test_the_same_run_on_the_same_state_while_it_runs_is_joined(world: World) -> None:
    world.scripts["pytest"] = (PYTEST_FAIL, "exited", 1)

    said: list[tuple[str, str]] = []

    async def body(vms: WorkVms) -> tuple[dict[str, Any], dict[str, Any], dict[str, Any]]:
        runs = runs_for(vms)
        runs.report = reports(said)
        gate = asyncio.Event()
        original = vms.deps.shell_for

        def shell_for(vm: WorkVm) -> Any:
            call = original(vm)

            async def wrapped(argv: Any, **kwargs: Any) -> ShellResult:
                if argv[3] == "start":
                    await gate.wait()
                return await call(argv, **kwargs)

            return wrapped

        vms.deps.shell_for = shell_for
        first = asyncio.ensure_future(runs.execute(ctx({"cpus": 4, "kind": "unit", "command": "pytest"}, OP)))
        while not runs.active:
            await asyncio.sleep(0)
        second = asyncio.ensure_future(runs.execute(ctx({"cpus": 4, "kind": "unit", "command": "pytest"}, OP_B)))
        await asyncio.sleep(0.05)
        assert said == []  # the VM is ready, the command does not run yet
        gate.set()
        a, b = await asyncio.gather(first, second)
        assert said == [(OP, "running"), (OP_B, "running")]
        world.workspace["repos/o/r/new.py"] = b"x = 1\n"
        c = await runs.execute(
            ctx({"cpus": 4, "kind": "unit", "command": "pytest"}, "0193000a-0000-7000-8000-0000000000f4")
        )
        return a, b, c

    a, b, c = world.run(body)
    assert a == b
    assert c["run_id"] != a["run_id"]
    assert len(run_rows(world)) == 2
    assert any("joined" in line for line in world.logs)


def test_a_change_of_the_execute_bit_alone_is_another_state(world: World) -> None:
    """HOT-62: the duplicate key names each file's execute bit, so a run after a `chmod` never joins a run on the old
    modes (tests that check permissions would see them), and a run on the same modes still does."""
    world.scripts["b"] = (b"b\n", "exited", 0)
    world.workspace["repos/o/r/run.sh"] = b"echo run\n"
    world.executable = {"repos/o/r/run.sh"}

    def key(executable: set[str]) -> tuple[str, ...]:
        state = {
            path: hashlib.sha256(data).hexdigest() + ("+x" if path in executable else "")
            for path, data in world.workspace.items()
        }
        digest = hashlib.sha256(json.dumps(state, sort_keys=True).encode()).hexdigest()
        return testrun._key(SESSION, "unit", "b", WORKSPACE, "4", str(testrun.DEFAULT_TIMEOUT), digest, "[]")

    async def body(vms: WorkVms) -> tuple[str, str]:
        runs = runs_for(vms)
        loop = asyncio.get_running_loop()
        before = testrun.Active("tr-0000000000a1", key(set()), SESSION, TASK, ORG, loop.create_future())
        runs.active[before.run_id] = before
        fresh = await runs.execute(ctx({"cpus": 4, "kind": "unit", "command": "b"}))
        same = testrun.Active(
            "tr-0000000000a2", key(world.executable or set()), SESSION, TASK, ORG, loop.create_future()
        )
        same.result.set_result({"run_id": same.run_id})
        runs.active[same.run_id] = same
        joined = await runs.execute(ctx({"cpus": 4, "kind": "unit", "command": "b"}, OP_B))
        return fresh["run_id"], joined["run_id"]

    fresh, joined = world.run(body)
    assert fresh not in ("tr-0000000000a1", "tr-0000000000a2")
    assert joined == "tr-0000000000a2"


RULE = {"programs": [["pytest"]], "valued_options": [], "exempt": []}
SUITE = {"kind": "unit", "command": "cd repos/o/r && pytest"}
OTHER_TASK = "0193000a-0000-7000-8000-0000000000f9"


@pytest.mark.parametrize(
    ("going", "params", "alone"),
    [
        ({"o/r"}, SUITE, False),
        ({"o/r"}, {**SUITE, "kind": "custom"}, False),
        # the kind alone makes no suite a light check
        ({"o/r"}, {**SUITE, "kind": "lint"}, False),
        ({"o/r"}, {"kind": "integration", "command": "./e2e.sh", "cwd": "/workspace/repos/O/R"}, False),
        # a run that names no repository may be of any
        ({"o/r"}, {"kind": "unit", "command": "pytest"}, False),
        (set(), SUITE, False),
        ({"o/other"}, SUITE, True),
        # light checks and single measurements
        ({"o/r"}, {"kind": "lint", "command": "cd repos/o/r && ruff check ."}, True),
        ({"o/r"}, {"kind": "format", "command": "cd repos/o/r && ruff format --check ."}, True),
        ({"o/r"}, {"kind": "custom", "command": "cd repos/o/r && python scripts/measure_time.py /v1/tasks"}, True),
        ({"o/r"}, {"kind": "custom", "command": "cd repos/o/r && node scripts/times/measure.js /v1/tasks"}, True),
        # a suite started by a script that names no test program
        ({"o/r"}, {"kind": "custom", "command": "cd repos/o/r && python3 scripts/due_tests.py run ci"}, False),
        ({"o/r"}, {"kind": "custom", "command": "cd repos/o/r && make platform"}, False),
        (None, SUITE, True),
    ],
)
def test_a_second_heavy_run_of_a_pull_request_is_refused(
    world: World, going: set[str] | None, params: dict[str, Any], alone: bool
) -> None:
    """The harness rule "at most one heavy run at a time per pull request": the task and the repository stand for the
    pull request, and the refusal names the run that goes and uses no VM. `going` None: a light check goes."""
    world.scripts[params["command"]] = (b"ok\n", "exited", 0)

    async def body(vms: WorkVms) -> Any:
        vms.deps.test_rule = lambda: test_rule.of({"test_rule": RULE})
        runs = runs_for(vms)
        # another session of the same task, a subagent
        first = testrun.Active(
            "tr-0000000000a1", ("other",), OP, TASK, ORG, asyncio.get_running_loop().create_future(),
            repositories=None if going is None else frozenset(going),
        )  # fmt: skip
        runs.active[first.run_id] = first
        try:
            return await runs.execute(ctx({"cpus": 4, **params}))
        except OperationFailed as failed:
            return failed
        finally:
            assert set(runs.active) == {first.run_id}

    found = world.run(body)
    if alone:
        assert found["state"] == "passed"
        return
    assert isinstance(found, OperationFailed)
    assert (found.code, found.retryable) == ("limit_exceeded", False)
    assert found.message == testrun.second_heavy("tr-0000000000a1")
    assert vm_rows(world) == []


def test_a_heavy_run_that_really_goes_holds_the_next_one_until_its_end(world: World) -> None:
    second = {"kind": "unit", "command": "cd repos/o/r && pytest -x"}
    for command in (SUITE["command"], second["command"]):
        world.scripts[command] = (b"ok\n", "exited", 0)

    async def body(vms: WorkVms) -> tuple[dict[str, Any], str, OperationFailed, dict[str, Any]]:
        runs = runs_for(vms)
        gate = asyncio.Event()
        original = vms.deps.shell_for

        def shell_for(vm: WorkVm) -> Any:
            call = original(vm)

            async def wrapped(argv: Any, **kwargs: Any) -> ShellResult:
                if argv[3] == "start":
                    await gate.wait()
                return await call(argv, **kwargs)

            return wrapped

        vms.deps.shell_for = shell_for
        first = asyncio.ensure_future(runs.execute(ctx({"cpus": 4, **SUITE})))
        while not runs.active:
            await asyncio.sleep(0)
        (going,) = runs.active
        try:
            with pytest.raises(OperationFailed) as refused:
                await runs.execute(ctx({"cpus": 4, **second}, OP_B))
        finally:
            gate.set()
        return await first, going, refused.value, await runs.execute(ctx({"cpus": 4, **second}, OP_B))

    done, going, refused, after = world.run(body)
    assert (done["run_id"], done["state"], after["state"]) == (going, "passed", "passed")
    assert (refused.code, refused.message) == ("limit_exceeded", testrun.second_heavy(going))


def test_heavy_runs_of_other_tasks_go_side_by_side_and_the_next_one_after_the_end(world: World) -> None:
    world.scripts[SUITE["command"]] = (b"ok\n", "exited", 0)

    async def body(vms: WorkVms) -> list[str]:
        runs = runs_for(vms)
        other = testrun.Active(
            "tr-0000000000a1", ("other",), OP, OTHER_TASK, ORG, asyncio.get_running_loop().create_future(),
            repositories=frozenset({"o/r"}),
        )  # fmt: skip
        runs.active[other.run_id] = other
        return [(await runs.execute(ctx({"cpus": 4, **SUITE}, op)))["state"] for op in (OP, OP_B)]

    assert world.run(body) == ["passed", "passed"]


def test_a_rule_the_device_cannot_read_exempts_no_command(world: World) -> None:
    def unreadable() -> None:
        raise test_rule.RuleMissing("test_rule is no object")

    async def body(vms: WorkVms) -> list[frozenset[str] | None]:
        runs = runs_for(vms)
        params = {"kind": "lint", "command": "ruff check repos/o/r"}
        without = runs._repositories(params)
        vms.deps.test_rule = unreadable
        return [without, runs._repositories(params)]

    assert world.run(body) == [None, frozenset({"o/r"})]


def test_a_failure_of_the_joined_run_reaches_the_duplicate(world: World) -> None:
    async def body(vms: WorkVms) -> tuple[str, str]:
        runs = runs_for(vms)
        gate = asyncio.Event()
        original = vms.obtain

        async def obtain(*args: Any, **kwargs: Any) -> WorkVm:
            await gate.wait()
            raise OperationFailed("timeout", retryable=True)

        vms.obtain = obtain  # type: ignore[method-assign]
        first = asyncio.ensure_future(runs.execute(ctx({"cpus": 4, "kind": "unit", "command": "x"}, OP)))
        while not runs.active:
            await asyncio.sleep(0)
        second = asyncio.ensure_future(runs.execute(ctx({"cpus": 4, "kind": "unit", "command": "x"}, OP_B)))
        await asyncio.sleep(0.05)
        gate.set()
        results = await asyncio.gather(first, second, return_exceptions=True)
        vms.obtain = original  # type: ignore[method-assign]
        return tuple(type(item).__name__ for item in results)  # type: ignore[return-value]

    assert world.run(body) == ("OperationFailed", "OperationFailed")


def test_a_session_end_and_a_closed_task_cancel_their_runs(world: World) -> None:
    world.scripts["forever"] = (b"", "running", None)

    async def body(vms: WorkVms) -> list[Any]:
        runs = runs_for(vms)
        found = []
        for operation, reason, by in ((OP, "session_ended", "session"), (OP_B, "task_closed", "task")):
            task = asyncio.ensure_future(
                runs.execute(ctx({"cpus": 4, "kind": "unit", "command": "forever"}, operation))
            )
            while not runs.active:
                await asyncio.sleep(0)
            assert runs.cancel(reason="other", session_id="0193000a-0000-7000-8000-0000000000ff") == []
            if by == "session":
                assert len(runs.cancel(reason=reason, session_id=SESSION)) == 1
            else:
                assert len(runs.cancel(reason=reason, task_id=TASK)) == 1
            found.append(await task)
        return found

    first, second = world.run(body)
    assert (first["state"], first["reason"]) == ("cancelled", "cancelled")
    assert (second["state"], second["reason"]) == ("cancelled", "cancelled")
    assert sorted(row["delete_reason"] for row in vm_rows(world)) == ["session_ended", "task_closed"]


def test_the_run_of_a_session_the_runner_failed_is_cancelled_by_the_pass(world: World) -> None:
    """A session the runner itself fails writes no guest record, so the observer cancels nothing: the pass does, and
    the run VM is released. The run of a session that has not ended goes on."""
    world.scripts["forever"] = (b"", "running", None)

    def state(value: str) -> None:
        with psycopg.connect(world.dsn, autocommit=True) as conn:
            conn.execute(
                "INSERT INTO runner.session (id, task_id, org_id, wg_id, state, depth, created_at)"
                " VALUES (%s, %s, %s, %s, %s, 0, %s) ON CONFLICT (id) DO UPDATE SET state = excluded.state",
                (SESSION, TASK, ORG, WG, value, START),
            )

    async def body(vms: WorkVms) -> tuple[list[str], list[str], int, list[str], dict[str, Any]]:
        runs = runs_for(vms)
        none = await runs.ended_pass()  # no run: nothing asked
        task = asyncio.ensure_future(runs.execute(ctx({"cpus": 4, "kind": "unit", "command": "forever"})))
        while not runs.active:
            await asyncio.sleep(0)
        state("suspended")
        kept = await runs.ended_pass()
        state("failed")
        cancelled = await runs.ended_pass()
        again = await runs.ended_pass()  # asked once
        return none, kept, len(cancelled), again, await task

    none, kept, cancelled, again, result = world.run(body)
    assert (none, kept, cancelled, again) == ([], [], 1, [])
    assert result["state"] == "cancelled"
    assert [(row["state"], row["delete_reason"]) for row in vm_rows(world)] == [("deleted", "session_ended")]


def test_after_a_restart_a_running_run_ends_error(world: World) -> None:
    world.scripts["forever"] = (b"", "running", None)

    async def body(vms: WorkVms) -> int | None:
        runs = runs_for(vms)
        task = asyncio.ensure_future(runs.execute(ctx({"cpus": 4, "kind": "unit", "command": "forever"})))
        while not run_rows(world):
            await asyncio.sleep(0.01)
        task.cancel()  # the daemon stopped; its row stays `running` as after a crash
        with pytest.raises(asyncio.CancelledError):
            await task
        await asyncio.sleep(0.2)
        with psycopg.connect(world.dsn, autocommit=True) as conn:
            conn.execute("UPDATE runner.test_run SET state = 'running', result = NULL")
        world.events.clear()
        return await runs_for(vms).reconcile()

    assert world.run(body) == 1
    (row,) = run_rows(world)
    assert (row["state"], row["result"]["reason"]) == ("error", "restart")
    (final,) = events(world)
    assert (final["state"], final["reason"]) == ("error", "restart")
    assert final["ended_at"] is not None
    # the size the run got and why was written when it started, so it survives the restart (ADR-390)
    assert row["result"]["resources"]["reason"] == final["resources"]["reason"] == "requested"


RUN_ID = "tr-00000000000a"


async def left_running(
    vms: WorkVms, *, command: str = "forever", job: str | None = "j-00000000000a", size: str = "standard"
) -> WorkVm:
    """A run of the daemon before its restart: its row `running`, its VM and (when `job`) its job still there; `size`
    the name an older runner wrote instead of the cores."""
    vm = await vms.obtain(session(), scope="run", cpus=4)
    if job is not None:
        await vms.deps.shell_for(vm)(
            jobs.start_argv(job, "/workspace", 3600),
            stdin=json.dumps({"command": command, "env": {}}).encode(),
            timeout=1,
            limit=10,
        )
    async with vms.deps.db.connection() as conn:
        await conn.execute(
            "INSERT INTO runner.test_run (run_id, operation_id, session_id, task_id, org_id, wg_id, workvm_id, kind,"
            " command, cwd, size, timeout_seconds, digest, state, started_at) VALUES (%s, %s, %s, %s, %s, %s, %s,"
            " 'unit', 'forever', '/workspace', %s, 3600, 'd', 'running', %s)",
            (RUN_ID, OP, SESSION, TASK, ORG, WG, vm.id, size, vms.deps.now()),
        )
    return vm


@pytest.mark.parametrize(("size", "cpus"), [("standard", 4), ("large", 8), ("xlarge", 16)])
def test_a_run_of_an_older_runner_is_taken_up_with_the_cores_its_vm_really_had(
    world: World, size: str, cpus: int
) -> None:
    """Review 1 pass 2 of f82abf6 (ADR-1085 "Running VMs"): a run an older runner started names only its size; after
    the restart it is read by what its VM really had (`vm_size.history_cpus`: xlarge 16 cores, never the 12 of a size
    of today), written back and sent to the hub so."""
    world.scripts["forever"] = (b"x", "running", None)

    async def body(vms: WorkVms) -> int | None:
        await left_running(vms, size=size)
        world.events.clear()
        return await runs_for(vms).reconcile()

    assert world.run(body) == 1
    (final,) = events(world)
    assert final["cpus"] == cpus
    assert vm_size.history_cpus(size) == cpus
    with pytest.raises(vm_size.VmSizeInvalid):
        vm_size.history_cpus("huge")


def test_after_a_restart_the_tail_of_a_run_whose_vm_still_runs_is_kept_before_the_vm_goes(world: World) -> None:
    """ADR-087 section 5: the tail and the counts of the newest job of the run's command; its log names the size."""
    world.scripts["forever"] = (PYTEST_FAIL, "running", None)
    world.scripts["other"] = (b"x", "exited", 0)

    async def body(vms: WorkVms) -> int | None:
        vm = await left_running(vms, job="j-000000000001")
        shell = vms.deps.shell_for(vm)
        await shell(
            jobs.start_argv("j-000000000002", "/", 0), stdin=b'{"command": "other", "env": {}}', timeout=1, limit=1
        )
        await shell(
            jobs.start_argv("j-000000000003", "/", 0), stdin=b'{"command": "forever", "env": {}}', timeout=1, limit=1
        )
        world.helper.jobs["j-000000000001"].output = b"older"
        world.events.clear()
        return await runs_for(vms).reconcile()

    assert world.run(body) == 1
    (vm,) = vm_rows(world)
    assert (vm["state"], vm["delete_reason"]) == ("deleted", "restart")
    assert world.helper.jobs["j-000000000003"].state == "killed"  # the newest job of the run's command
    (row,) = run_rows(world)
    assert (row["state"], row["result"]["reason"]) == ("error", "restart")
    assert row["result"]["log"] == nowhere(len(PYTEST_FAIL))
    assert row["result"]["summary"] == {"passed": 12, "failed": 3, "skipped": 1, "errors": None}
    assert "tail" not in row["result"]
    (final,) = events(world)
    assert (final["state"], final["reason"], final["log"]) == ("error", "restart", row["result"]["log"])
    assert any(line.endswith(f"run_id={RUN_ID} state=error reason=restart") for line in world.logs)


@pytest.mark.parametrize("answers", [True, False])
def test_after_a_restart_the_timeline_is_read_only_from_a_vm_that_answered_for_the_job_s_end(
    world: World, answers: bool
) -> None:
    """JOB-TIMELINE and HOT-45 after a restart: the timeline of the run's job is read before its VM goes, unless the VM
    gave no answer when the job's end was read (`_keep`); then the log line says why and the VM is not asked again."""
    world.scripts["forever"] = (b"some output", "running", None)
    world.reported = []
    world.timelines["*"] = TIMELINE

    async def body(vms: WorkVms) -> int | None:
        await left_running(vms, job="j-00000000000b")
        if not answers:
            world.helper_fail["wait"] = ShellResult(1, b"", False)
        world.events.clear()
        found = await runs_for(vms).reconcile()
        assert not vms.alerted  # no alarm: the failed read alone keeps the VM from being asked
        return found

    assert world.run(body) == 1
    (row,) = run_rows(world)
    assert (row["state"], row["result"]["reason"]) == ("error", "restart")
    if answers:
        (item,) = world.reported
        assert item["job_id"] == "j-00000000000b"
    else:
        assert world.reported == []
        assert "runner.workvm job_memory_missing job_id=j-00000000000b reason=unresponsive" in world.logs
        assert "memory" not in {command for _vm, command in world.shell_calls}


@pytest.mark.parametrize("case", ["no_job", "other_job", "unreadable", "stopped", "no_vm"])
def test_after_a_restart_a_run_without_readable_output_ends_without_log(world: World, case: str) -> None:
    world.scripts["forever"] = (b"some output", "running", None)

    async def body(vms: WorkVms) -> int | None:
        vm = await left_running(
            vms,
            job=None if case == "no_job" else "j-00000000000a",
            command="other" if case == "other_job" else "forever",
        )
        if case == "unreadable":
            world.helper_fail["list"] = ShellResult(1, b"", False)
        if case == "stopped":
            await records.update(vms.deps.db, vm.id, state="stopped")
        if case == "no_vm":
            async with vms.deps.db.connection() as conn:
                await conn.execute("UPDATE runner.test_run SET workvm_id = NULL")
        world.events.clear()
        return await runs_for(vms).reconcile()

    assert world.run(body) == 1
    (row,) = run_rows(world)
    assert (row["state"], row["result"]["reason"], row["result"]["log"]) == ("error", "restart", None)
    (final,) = events(world)
    assert final["log"] is None
    (vm,) = vm_rows(world)
    # a VM that does not run (or is not named) is left to the work VM reconciliation
    assert (vm["state"], vm["delete_reason"]) == (
        ("stopped", None) if case == "stopped" else ("running", None) if case == "no_vm" else ("deleted", "restart")
    )
    assert any(line.endswith(f"run_id={RUN_ID} state=error reason=restart") for line in world.logs)


BLOCKED_LIMACTL = """#!/bin/sh
# `limactl shell` of a guest that does not answer the SSH banner: its `ssh` keeps stdout open after the command
printf '%s\\n' "$*" >> "{starts}"
sleep 30 & printf '%s\\n' "$!" >> "{orphans}"
exec sleep 30
"""


def test_after_a_restart_a_run_whose_guest_does_not_answer_ends_and_the_reconciliation_goes_on(
    world: World, tmp_path: Path
) -> None:
    """Seen 2026-12-17: the test runs' reconciliation asked the job list of a run VM whose guest did not answer and
    hung in the cleanup of that call for hours, before `wait_clear` and the work VM reconciliation. With a real
    `limactl shell` whose descendant keeps stdout open: the list and its second ask each end at their time limit, the
    run ends `error` without log and its VM goes."""
    world.scripts["forever"] = (b"some output", "running", None)
    starts, orphans = tmp_path / "starts", tmp_path / "orphans"
    limactl = tmp_path / "blocked-limactl"
    limactl.write_text(BLOCKED_LIMACTL.format(starts=starts, orphans=orphans), encoding="utf-8")
    limactl.chmod(0o755)

    async def body(vms: WorkVms) -> tuple[int | None, float, bool]:
        vm = await left_running(vms)
        command = shell.SlotCommand((), limactl=str(limactl))

        def shell_for(row: WorkVm) -> Any:
            real = shell.VmShell(command, row.slot, row.lima_name)

            async def quick(argv: Any, *, stdin: Any, timeout: float, limit: int, out: Any = None) -> ShellResult:
                # the reconciliation's own limits are 10 s; the bound is what counts here, not its length
                return await real(argv, stdin=stdin, timeout=min(timeout, 0.3), limit=limit, out=out)

            return quick

        vms.deps.shell_for = shell_for
        world.events.clear()
        loop = asyncio.get_running_loop()
        began = loop.time()
        found = await runs_for(vms).reconcile()
        took = loop.time() - began
        for orphan in orphans.read_text(encoding="utf-8").split():
            os.kill(int(orphan), 9)
        deadline = loop.time() + 5.0
        while shell.lingering(vm.slot, vm.lima_name) and loop.time() < deadline:
            await asyncio.sleep(0.02)
        return found, took, not shell.lingering(vm.slot, vm.lima_name)

    found, took, cleared = world.run(body)
    assert found == 1
    assert took < 5.0  # the 0.3 s limits, not the 30 s of the descendant
    assert cleared
    assert len(starts.read_text(encoding="utf-8").splitlines()) == 2  # the list, and once more after the look
    (row,) = run_rows(world)
    assert (row["state"], row["result"]["reason"], row["result"]["log"]) == ("error", "restart", None)
    (vm,) = vm_rows(world)
    assert (vm["state"], vm["delete_reason"]) == ("deleted", "restart")


def test_after_a_restart_the_runs_wait_for_the_volume_and_keep_their_log(world: World) -> None:
    """HOT-25: while the volume of the slot homes is away a job list fails and the deletion of the run's VM counts as
    done while its disk stays - the log would be lost. The rows stay `running` until the volume is back; a run of this
    daemon (`active`) is never taken for a leftover."""
    world.scripts["forever"] = (PYTEST_FAIL, "running", None)

    async def body(vms: WorkVms) -> tuple[list[int | None], str, int | None, str, int | None]:
        vm = await left_running(vms)
        runs = runs_for(vms)
        world.volume = False
        held = [await runs.reconcile(), await runs.reconcile()]
        kept = (await records.get(vms.deps.db, vm.id)).state  # type: ignore[union-attr]
        world.volume = True
        runs.active[RUN_ID] = SimpleNamespace()  # type: ignore[assignment]  # a run of this daemon
        own = await runs.reconcile()
        still = run_rows(world)[0]["state"]
        del runs.active[RUN_ID]
        return held, kept, own, still, await runs.reconcile()

    held, kept, own, still, done = world.run(body)
    assert (held, kept) == ([None, None], "running")
    assert world.logs.count("runner.testrun reconcile_held cause=volume_not_in_place") == 1
    assert (own, still) == (0, "running")  # a run of this daemon stays
    assert done == 1
    (row,) = run_rows(world)
    assert (row["state"], row["result"]["reason"]) == ("error", "restart")
    assert row["result"]["log"]["bytes"] == len(PYTEST_FAIL)  # the log was kept once the volume was back
    (vm,) = vm_rows(world)
    assert (vm["state"], vm["delete_reason"]) == ("deleted", "restart")


@pytest.mark.parametrize(("remounts", "cause"), [(True, "volume_was_away"), (False, "volume_not_in_place")])
def test_after_a_restart_a_run_whose_job_list_fails_without_the_volume_keeps_its_vm_and_log(
    world: World, remounts: bool, cause: str
) -> None:
    """Review 1 of HOT-25: the volume went after a look said "in place", the run's job list failed, and the run ended
    without its log while its VM was deleted with the disk still on the volume. Now the run is held with its VM - also
    when the fresh look mounted the volume back - and keeps its log in the next round."""
    world.scripts["forever"] = (PYTEST_FAIL, "running", None)

    async def body(vms: WorkVms) -> tuple[int | None, tuple[str, str], int | None]:
        vm = await left_running(vms)
        runs = runs_for(vms)
        world.unmount(remounts=remounts)
        held = await runs.reconcile()
        current = await records.get(vms.deps.db, vm.id)
        assert current is not None
        kept = (current.state, run_rows(world)[0]["state"])
        world.mount()
        return held, kept, await runs.reconcile()

    held, kept, done = world.run(body)
    assert (held, kept, done) == (None, ("running", "running"), 1)
    assert f"runner.workvm deletion_held step=runs_reconcile run_id={RUN_ID} cause={cause}" in world.logs
    (row,) = run_rows(world)
    assert row["result"]["log"]["bytes"] == len(PYTEST_FAIL)  # kept once the volume was back
    (vm,) = vm_rows(world)
    assert (vm["state"], vm["delete_reason"]) == ("deleted", "restart")


def test_after_a_restart_a_run_whose_job_list_failed_during_a_remount_by_something_else_keeps_its_log(
    world: World,
) -> None:
    """Review 1 of #604: something else unmounted the volume while the run's job list was asked and mounted the same
    volume back before the look ("in place", no away time). The job list is asked again after the look, so the run
    keeps its log before its VM goes."""
    world.scripts["forever"] = (PYTEST_FAIL, "running", None)

    async def body(vms: WorkVms) -> int | None:
        await left_running(vms)
        world.remounted_by_something_else(at_list=False)
        return await runs_for(vms).reconcile()

    assert world.run(body) == 1
    assert not any(" step=runs_reconcile " in line for line in world.logs)
    (row,) = run_rows(world)
    assert (row["state"], row["result"]["reason"]) == ("error", "restart")
    assert row["result"]["log"]["bytes"] == len(PYTEST_FAIL)
    assert world.away_at == -math.inf
    (vm,) = vm_rows(world)
    assert (vm["state"], vm["delete_reason"]) == ("deleted", "restart")


@pytest.mark.parametrize(("remounts", "cause"), [(False, "volume_not_in_place"), (True, "volume_was_away")])
def test_after_a_restart_a_run_whose_job_list_fails_again_during_a_second_unmount_keeps_its_vm_and_log(
    world: World, remounts: bool, cause: str
) -> None:
    """Review 1 of #604 (third time): something else unmounted the volume again after the look mounted it back, so the
    job list asked again failed too. Before, that read as "no job": the run ended without its log and its VM went with
    the disk still on the volume. Now one more look after it holds the run with its VM; the next round keeps the log."""
    world.scripts["forever"] = (PYTEST_FAIL, "running", None)

    async def body(vms: WorkVms) -> tuple[int | None, tuple[str, str], int, int | None]:
        vm = await left_running(vms)
        runs = runs_for(vms)
        world.remounted_by_something_else(at_list=False)
        world.unmounted_again(at_list=False, remounts=remounts)
        held = await runs.reconcile()
        current = await records.get(vms.deps.db, vm.id)
        assert current is not None
        kept, looks = (current.state, run_rows(world)[0]["state"]), world.volume_looks
        world.mount()
        return held, kept, looks, await runs.reconcile()

    held, kept, looks, done = world.run(body)
    assert (held, kept, looks, done) == (None, ("running", "running"), 2, 1)
    assert f"runner.workvm deletion_held step=runs_reconcile run_id={RUN_ID} cause={cause}" in world.logs
    (row,) = run_rows(world)
    assert row["result"]["log"]["bytes"] == len(PYTEST_FAIL)  # kept once the volume was back
    (vm,) = vm_rows(world)
    assert (vm["state"], vm["delete_reason"]) == ("deleted", "restart")


# -- output ----------------------------------------------------------------------------------------------------------


def test_the_log_reference_names_the_size_and_where_the_output_is_kept() -> None:
    """ADR-080, addendum of 2026-12-12: no object, only the size and the place; none without output."""
    assert testrun.log_reference(0, testrun.NOWHERE) is None
    assert testrun.log_reference(12, testrun.NOWHERE) == {"bytes": 12, "kept": "nowhere"}
    assert testrun.log_reference(5, "machine") == {"bytes": 5, "kept": "machine"}


@pytest.mark.parametrize(
    ("tail", "expected"),
    [
        ("=== 2 passed, 1 warning in 0.10s ===", (2, 0, None, None)),
        ("==== 1 failed, 4 passed, 2 errors in 3.00s (0:00:03) ====", (4, 1, None, 2)),
        ("============ no tests ran in 0.01s ============", None),
        (" Test Files  1 failed (1)\n      Tests  2 failed | 5 passed | 1 skipped (8)\n", (5, 2, 1, None)),
        ("Tests:       1 failed, 1 todo, 9 passed, 11 total", (9, 1, 1, None)),
        ("      Tests  3 passed (3)", (3, 0, None, None)),
        ("Tests:       none", None),
        ("test result: FAILED. 7 passed; 2 failed; 1 ignored; 0 measured", (7, 2, 1, None)),
        ("  5 passing (20ms)\n  1 failing\n  2 pending\n", (5, 1, 2, None)),
        ("  5 passing (20ms)\n", (5, 0, None, None)),
        (
            "--- PASS: TestA (0.00s)\n--- FAIL: TestB (0.00s)\n--- SKIP: TestC (0.00s)\n"
            "FAIL\tpkg/a\t0.1s\nok  \tpkg/b\t0.1s",
            (1, 2, 1, None),
        ),
        ("--- PASS: TestA (0.00s)\nok  \tpkg/b\t0.1s", (1, 0, None, None)),
        ("✖ 4 problems (3 errors, 1 warning)", (None, 4, None, None)),
        ("Found 2 errors.", (None, 2, None, None)),
        ("All checks passed!", None),
    ],
)
def test_summaries_of_common_runners(tail: str, expected: tuple[int | None, ...] | None) -> None:
    found = summarize(tail)
    if expected is None:
        assert found is None
    else:
        assert found is not None
        assert (found["passed"], found["failed"], found["skipped"], found["errors"]) == expected


def test_a_run_whose_vm_a_closed_task_took_ends_cancelled(world: World) -> None:
    world.scripts["forever"] = (b"", "running", None)

    async def body(vms: WorkVms) -> dict[str, Any]:
        runs = runs_for(vms)
        original = vms.deps.shell_for

        def shell_for(vm: WorkVm) -> Any:
            call = original(vm)

            async def wrapped(argv: Any, **kwargs: Any) -> ShellResult:
                if argv[3] == "wait" and argv[5] != "-1":  # a poll (the tail read asks from the end)
                    runs.cancel(reason="task_closed", task_id=TASK)
                    return ShellResult(255, b"", False)  # the VM is gone already
                return await call(argv, **kwargs)

            return wrapped

        vms.deps.shell_for = shell_for
        return await runs.execute(ctx({"cpus": 4, "kind": "unit", "command": "forever"}))

    result = world.run(body)
    assert (result["state"], result["reason"]) == ("cancelled", "cancelled")
    assert vm_rows(world)[0]["delete_reason"] == "task_closed"


def test_a_run_of_another_command_is_never_joined(world: World) -> None:
    world.scripts["b"] = (b"b\n", "exited", 0)

    async def body(vms: WorkVms) -> tuple[str, int]:
        runs = runs_for(vms)
        other = testrun.Active(
            run_id="tr-00000000000f",
            key=(SESSION, "unit", "a"),
            session_id=SESSION,
            task_id=TASK,
            org_id=ORG,
            result=asyncio.get_running_loop().create_future(),
        )
        runs.active[other.run_id] = other
        result = await runs.execute(ctx({"cpus": 4, "kind": "unit", "command": "b"}))
        return result["run_id"], len(runs.active)

    run_id, left = world.run(body)
    assert run_id != "tr-00000000000f"
    assert left == 1


def test_a_store_failure_after_the_vm_started_still_tears_it_down(world: World) -> None:
    async def body(vms: WorkVms) -> None:
        runs = runs_for(vms)

        async def broken(*_args: Any) -> None:
            raise RuntimeError("store down")

        runs._insert = broken  # type: ignore[method-assign,assignment]
        with pytest.raises(RuntimeError):
            await runs.execute(ctx({"cpus": 4, "kind": "unit", "command": "x"}))

    world.run(body)
    (vm,) = vm_rows(world)
    assert (vm["state"], vm["delete_reason"]) == ("deleted", "run_ended")
    assert world.instances == {}
