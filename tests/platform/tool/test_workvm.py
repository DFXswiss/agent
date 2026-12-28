"""The work VM of a session (13-work-vm.md sections 8 and 10, ADR-059, ADR-3022): `session workvm` against the hub
double with the web's panel (phase, countdown to the 10 s target, the measured runtime of the session and of the task),
the contract check of the `workvm.run` bodies written before ADR-3022, and their items of the task chat."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import Any

import pytest

from agent_platform import workvm
from agent_runner.crypto.encoding import format_time
from agent_runner.crypto.ids import uuid7

from .conftest import Tool
from .fakes.consumption import consumption, empty
from .fakes.sessions import add_operation, add_session, device_event, state_of
from .hubfake import HubFake, User
from .seeding import assign_device, new_task

NOW = datetime(2026, 11, 24, 8, 0, 0, tzinfo=UTC)
NOW_MS = int(NOW.timestamp() * 1000)


def at(seconds: float) -> str:
    """The time `seconds` before NOW."""
    return format_time(NOW - timedelta(seconds=seconds))


def measured(vm: str, session: str, seconds: float, ms: int) -> dict[str, Any]:
    """A work VM of the hub's consumption answer, last measured `seconds` before NOW."""
    return {
        "workvm_id": vm,
        "session_id": session,
        "measured_ms": ms,
        "first_at": at(seconds + ms / 1000),
        "last_at": at(seconds),
        "cpu": None,
        "memory": None,
    }


def run_body(job: str = "j-000000000001", vm: str = "wvm-0a1b2c3d", **changes: Any) -> dict[str, Any]:
    body = {
        "workvm_id": vm,
        "job_id": job,
        "kind": "exec",
        "command": "make test",
        "state": "running",
        "exit_code": None,
        "started_at": at(30),
        "ended_at": None,
        "duration_ms": 0,
        "output": "",
        "output_bytes": 0,
    }
    return {**body, **changes}


@pytest.fixture
def fixed_now(monkeypatch: pytest.MonkeyPatch) -> None:
    assert workvm.now_ms() > 1_700_000_000_000
    monkeypatch.setattr(workvm, "now_ms", lambda: NOW_MS)


def request(hub: HubFake, task: str, session: str, state: str, seconds: float) -> str:
    operation = add_operation(hub, task, session, "workvm.request")
    state_of(hub).operations[operation]["operation"] |= {"state": state, "created_at": at(seconds)}
    return operation


@pytest.mark.usefixtures("fixed_now")
def test_the_panel_of_a_session(tool: Tool, hub: HubFake, account: User) -> None:
    org, wg, device = assign_device(tool, hub, account)
    task = new_task(tool, wg)
    session = add_session(hub, task, device=device)
    code, shown = tool.run("session", "workvm", "--session", session)
    assert code == 0, shown
    assert (shown["phase"], shown["vm"], shown["task_id"]) == ("none", None, task)
    assert shown["url"] == f"{hub.origin}/o/{org}/t/{task}"  # the task's page (`agent_platform.weblinks`)
    assert shown["runtime"] == {"session_ms": 0, "task_ms": 0, "vms": 0, "partial": False}
    # the session asked for a VM: starting with the countdown, then overdue; a finished request counts no more
    request(hub, task, session, "succeeded", 30)
    add_operation(hub, task, session, "github.create_pr")
    other = add_session(hub, task, device=device)
    request(hub, task, other, "requested", 1)  # another session's request
    operation = request(hub, task, session, "requested", 3)
    starting = tool.run("session", "workvm", "--session", session)[1]
    assert (starting["phase"], starting["elapsed_ms"], starting["remaining_ms"]) == ("starting", 3000, 7000)
    assert starting["overdue"] is False
    state_of(hub).operations[operation]["operation"]["created_at"] = at(12)
    overdue = tool.run("session", "workvm", "--session", session)[1]
    assert (overdue["remaining_ms"], overdue["overdue"]) == (0, True)
    # measured: the newest of the session's VMs, its runtime and that of the task's; another session's VM counts for
    # the task only
    answer = empty(task)
    newest = measured("wvm-0a1b2c3d", session, 20, 60_000)
    answer["workvms"] = [
        measured("wvm-0000000b", other, 5, 10_000),
        measured("wvm-0000000a", session, 900, 90_000),
        newest,
    ]
    answer["total"] |= {"workvms": 3, "workvm_measured_ms": 160_000}
    consumption(hub).answers[task] = answer
    again = tool.run("session", "workvm", "--session", session)[1]
    assert (again["phase"], again["vm"]) == ("starting", newest)  # a new one starts; the last one stays named
    state_of(hub).operations[operation]["operation"]["created_at"] = "yesterday"
    known = tool.run("session", "workvm", "--session", session)[1]
    assert (known["phase"], known["vm"], known["elapsed_ms"]) == ("measured", newest, 0)
    assert known["runtime"] == {"session_ms": 150_000, "task_ms": 160_000, "vms": 3, "partial": False}
    assert "runs" not in known  # a work VM is not logged (ADR-3022)
    # the hub lists the 1,000 work VMs measured last: beyond them the session's time is only the least it was, and a
    # session none of them belongs to is not said to have none
    answer["total"] |= {"workvms": 1003, "workvm_measured_ms": 9_160_000}
    cut = tool.run("session", "workvm", "--session", session)[1]
    assert (cut["phase"], cut["vm"]) == ("measured", newest)
    assert cut["runtime"] == {"session_ms": 150_000, "task_ms": 9_160_000, "vms": 1003, "partial": True}
    unlisted = add_session(hub, task, device=device)
    left_out = tool.run("session", "workvm", "--session", unlisted)[1]
    assert (left_out["phase"], left_out["vm"], left_out["runtime"]["partial"]) == ("unlisted", None, True)


def test_the_chat_keeps_the_latest_run_of_a_job(tool: Tool, hub: HubFake, account: User) -> None:
    """Events written before ADR-3022: the task chat keeps only the latest run of a job, as the web's timeline."""
    _org, wg, device = assign_device(tool, hub, account)
    task = new_task(tool, wg)
    session = add_session(hub, task, device=device)
    place = {"wg": wg, "task": task, "session": session}
    first = run_body("j-000000000001", started_at=at(30))
    final = {**first, "state": "exited", "exit_code": 0, "ended_at": at(20), "duration_ms": 10_000}
    second = run_body("j-000000000002", started_at=at(10), output="tail", output_bytes=4096)
    for body in (first, second, final, {**first, "extra": 1}):
        device_event(hub, account, device, "workvm.run", body, **place)
    chat = tool.run("task", "show", "--task", task)[1]["events"]
    runs = [event["body"] for event in chat if event["kind"] == "workvm.run"]
    assert [run["job_id"] for run in runs] == ["j-000000000002", "j-000000000001", "j-000000000001"]
    assert runs[1]["state"] == "exited"
    followed = tool.run("task", "follow", "--task", task)[1]["events"]
    assert len([event for event in followed if event["kind"] == "workvm.run"]) == 4


def test_session_workvm_refusals(tool: Tool, hub: HubFake, account: User) -> None:
    _org, wg, device = assign_device(tool, hub, account)
    task = new_task(tool, wg)
    session = add_session(hub, task, device=device)
    assert tool.run("session", "workvm", "--session", "x")[1]["error"] == "invalid_argument"
    assert tool.run("session", "workvm", "--session", uuid7())[1]["hub_error"] == "not_found"
    state_of(hub).rows[session]["task_id"] = None
    assert tool.run("session", "workvm", "--session", session)[1]["reason"] == "response_invalid"
    state_of(hub).rows[session]["task_id"] = task
    answer = empty(task)
    row = measured("wvm-0a1b2c3d", session, 5, 10_000)
    for broken in (
        {**answer, "task_id": uuid7()},
        {**answer, "total": None},
        {**answer, "total": {"workvms": 1}},
        {**answer, "workvms": None},
        {**answer, "workvms": [{**row, "workvm_id": "x"}]},
        {**answer, "workvms": [{**row, "measured_ms": -1}]},
        {**answer, "workvms": [{**row, "last_at": "soon"}]},
    ):
        consumption(hub).answers[task] = broken
        assert tool.run("session", "workvm", "--session", session)[1]["reason"] == "response_invalid"
    consumption(hub).answers[task] = answer
    hub.hooks[("GET", f"/v1/tasks/{task}/operations")] = lambda body, request: (200, {"operations": None})
    assert tool.run("session", "workvm", "--session", session)[1]["reason"] == "response_invalid"


def test_contract_checks_of_the_bodies() -> None:
    assert workvm.parse_run(run_body(exit_code=0, ended_at=at(0))) is not None
    assert workvm.parse_run(run_body(duration_ms=5.0)) is not None  # a JSON 5.0 is the number 5
    for body in (
        run_body(command="x" * 4097),
        run_body(job_id="j-1"),
        run_body(exit_code=256),
        run_body(ended_at="x"),
        run_body(state="done"),
    ):
        assert workvm.parse_run(body) is None, body
    # maxLength counts code points, the truncation UTF-8 bytes
    assert workvm.parse_run(run_body(command="ä" * 4096)) is not None
    assert workvm.output_truncated(run_body(output="ä", output_bytes=2)) is False
    assert workvm.output_truncated(run_body(output="ä", output_bytes=3)) is True
    # the hub stores no output since 2026-12-12: a body without `output` is a run, and nothing of it is cut
    stored = {k: v for k, v in run_body(output_bytes=40).items() if k != "output"}
    assert workvm.parse_run(stored) is not None
    assert workvm.output_truncated(stored) is False
    # since 2026-12-12 the command is its program name with the whole command's size, SHA-256 and line count
    measured = {**stored, "command": "npm", "command_bytes": 8, "command_sha256": "a" * 64, "command_lines": 1}
    assert workvm.parse_run(measured) == measured
    for bad in ({"command_bytes": -1}, {"command_sha256": "npm test"}, {"command_lines": 1.5}):
        assert workvm.parse_run({**measured, **bad}) is None, bad


def test_the_size_of_the_vm_packages_and_the_old_names_as_history() -> None:
    """VM packages (owner rule of 2026-12-14): the resources of a run written since name its cores, memory and
    disk and no size name; one written before keeps its old size name (history); a name that never was is refused."""
    declared = {"cpus": 8, "memory_mib": 16384, "disk_gib": None, "sources": ["ci.sh:2"]}
    new = {"declared": declared, "reason": "declared", "message": "Declared in ci.sh:2.", "cpus": 8}
    new |= {"memory_mib": 16384, "disk_gib": 100}
    old = {"declared": None, "reason": "not_declared", "message": "No declaration.", "size": "standard"}
    for resources in (new, old):
        assert workvm.parse_run({**run_body(), "resources": resources}) is not None, resources
    for resources in (
        {k: v for k, v in new.items() if k != "cpus"} | {"memory_mib": 16384},
        {**new, "cpus": 13},
        {**new, "cpus": 0},
        {**old, "size": "session"},
        {k: v for k, v in old.items() if k != "size"},
    ):
        body = {**run_body(), "resources": resources}
        assert workvm.parse_run(body) is None, resources
