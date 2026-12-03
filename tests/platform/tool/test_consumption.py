"""`task usage --task` against the hub double (ADR-477): the hub's consumption of the task with the runtime of its work
VMs and dedicated Macs from their sealed state events, the checks of the answer, and the consumption orders of the
task lists (`tickets.sort_key`)."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest

from agent_platform import consumption as usage
from agent_platform import machines, tickets, workvm
from agent_runner.crypto.encoding import format_time
from agent_runner.crypto.ids import uuid7

from .conftest import Tool
from .fakes.consumption import PRICES, consumption, empty
from .fakes.sessions import add_session, device_event
from .hubfake import HubFake, User
from .seeding import assign_device, new_task, reader

NOW = datetime(2026, 12, 2, 12, 0, 0, tzinfo=UTC)
NOW_MS = int(NOW.timestamp() * 1000)


def at(seconds: float) -> str:
    return format_time(NOW - timedelta(seconds=seconds))


def vm_state(vm: str, **changes: Any) -> dict[str, Any]:
    body = {
        "workvm_id": vm,
        "state": "created",
        "scope": "session",
        "size": "standard",
        "cpus": 2,
        "memory_mib": 4096,
        "disk_gib": 20,
        "implicit": False,
        "reason": None,
        "started_at": at(60),
        "ended_at": None,
        "runtime_ms": 0,
    }
    return {**body, **changes}


def mac_state(mac_id: str, **changes: Any) -> dict[str, Any]:
    body = {
        "mac_id": mac_id,
        "state": "assigned",
        "scope": "task",
        "purpose": "Build the app",
        "box": "mini-01",
        "model": "Mac mini (M6)",
        "chip": "Apple M6",
        "position": None,
        "reason": None,
        "until": at(-3600),
        "started_at": at(120),
        "ended_at": None,
        "runtime_ms": 0,
    }
    return {**body, **changes}


def run_body(run_id: str) -> dict[str, Any]:
    """A passed test run that waited 12 min 16 s for its VM and ran 9 s (the owner's case of ADR-477 section 6)."""
    return {
        "run_id": run_id,
        "operation_id": uuid7(),
        "kind": "unit",
        "command": "pytest -q",
        "cwd": "/workspace",
        "size": "standard",
        "state": "passed",
        "exit_code": 0,
        "started_at": at(800),
        "ended_at": at(50),
        "duration_ms": 9066,
        "ready_ms": 736_065,
        "summary": None,
        "log": None,
        "tail": "",
        "reason": None,
    }


JOB: dict[str, Any] = {
    "workvm_id": "wvm-0a1b2c3d",
    "job_id": "j-000000000001",
    "kind": "exec",
    "command": "make test",
    "state": "exited",
    "exit_code": 0,
    "started_at": at(30),
    "ended_at": at(20),
    "duration_ms": 10_000,
    "output": "",
    "output_bytes": 0,
}


@pytest.fixture
def fixed_now(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(workvm, "now_ms", lambda: NOW_MS)


@pytest.mark.usefixtures("fixed_now")
def test_task_usage(tool: Tool, hub: HubFake, account: User) -> None:
    _org, wg, device = assign_device(tool, hub, account)
    task = new_task(tool, wg)
    code, shown = tool.run("task", "usage", "--task", task)
    assert code == 0, shown
    assert shown == {
        "ok": True,
        **empty(task) | {"at": shown["at"]},
        "runtime": {"sessions_ms": 0, "workvms_ms": 0, "workvms": 0, "macs_ms": 0, "macs": 0, "running": False},
        "machines": machines.machines([], [], [], NOW_MS),
        "locked": 0,
        "invalid": 0,
        "unverified": 0,
    }
    # the hub's figures as it sends them, the runtime of the work VMs and Macs from their sealed events
    answer = empty(task)
    answer["total"] |= {"sessions": 2, "requests": 3, "tokens": 900, "value_micro_usd": 50, "runtime_ms": 7000}
    consumption(hub).answers[task] = answer
    session = add_session(hub, task, device=device)
    place = {"wg": wg, "task": task, "session": session}
    device_event(hub, account, device, "workvm.state", vm_state("wvm-0a1b2c3d"), **place)
    deleted = vm_state("wvm-0000000b", state="deleted", reason="idle", ended_at=at(0), runtime_ms=90_000)
    device_event(hub, account, device, "workvm.state", deleted, **place)
    released = mac_state("mac-0000000c", state="released", reason="released", ended_at=at(0), runtime_ms=30_000)
    device_event(hub, account, device, "mac.state", released, **place)
    device_event(hub, account, device, "mac.state", mac_state("mac-0a1b2c3d"), **place)
    device_event(hub, account, device, "mac.state", {"mac_id": "x"}, **place)
    shown = tool.run("task", "usage", "--task", task)[1]
    assert (shown["total"]["tokens"], shown["total"]["sessions"]) == (900, 2)
    assert shown["runtime"] == {
        "sessions_ms": 7000,
        "workvms_ms": 150_000,
        "workvms": 2,
        "macs_ms": 150_000,
        "macs": 2,
        "running": True,
    }
    assert (shown["invalid"], shown["unverified"], shown["locked"]) == (1, 0, 0)
    # the test runs and work VM jobs with their waiting and run time (ADR-477 section 6)
    run = run_body("tr-000000000001")
    device_event(hub, account, device, "test.run", run, **place)
    job = {**JOB, "workvm_id": "wvm-0000000b", "started_at": at(50)}
    device_event(hub, account, device, "workvm.run", job, **place)
    device_event(hub, account, device, "test.run", {"run_id": "x"}, **place)
    shown = tool.run("task", "usage", "--task", task)[1]
    found = shown["machines"]
    assert [(row["run_id"], row["waiting_ms"], row["run_ms"], row["result"]) for row in found["test_runs"]] == [
        ("tr-000000000001", 736_065, 9066, "passed")
    ]
    assert [(row["job_id"], row["result"], row["cpus"]) for row in found["jobs"]] == [("j-000000000001", "exited", 2)]
    assert (found["summary"]["test_runs"], found["summary"]["jobs"], shown["invalid"]) == (1, 1, 2)
    # only released Macs and a deleted and a stopped VM: nothing runs any more (a stopped VM has ended, as in the web)
    stopped = vm_state("wvm-0a1b2c3d", state="stopped", ended_at=at(20), runtime_ms=40_000)
    device_event(hub, account, device, "workvm.state", stopped, **place)
    device_event(hub, account, device, "mac.state", {**mac_state("mac-0a1b2c3d"), "state": "released"}, **place)
    ended = tool.run("task", "usage", "--task", task)[1]["runtime"]
    assert (ended["running"], ended["workvms_ms"], ended["workvms"]) == (False, 130_000, 2)
    # an event of another task the hub slips in is left out; without the key every event is locked
    stranger = new_task(tool, wg, "Other")
    slipped = device_event(
        hub, account, device, "workvm.state", vm_state("wvm-000000ff"), wg=wg, task=stranger, session=session
    )
    everything = [*hub.events[wg], slipped]
    hub.hooks[("GET", f"/v1/scopes/{wg}/events")] = lambda body, request: (
        200,
        {"events": everything, "next_after": None},
    )
    other_kinds = [item for item in everything if item["event"]["header"]["kind"] not in usage.PARSERS]
    assert tool.run("task", "usage", "--task", task)[1]["unverified"] == 2 + len(other_kinds)
    del hub.hooks[("GET", f"/v1/scopes/{wg}/events")]
    hub.wraps[:] = [wrap for wrap in hub.wraps if wrap["scope"] != "wg" or wrap["recipient_id"] != account.id]
    locked = tool.run("task", "usage", "--task", task)[1]
    assert (locked["locked"], locked["runtime"]["workvms"]) == (10, 0)


@pytest.mark.usefixtures("fixed_now")
def test_task_usage_refusals(tool: Tool, hub: HubFake, account: User, tmp_path: Path) -> None:
    """Malformed, unknown and foreign IDs, an answer of another task or without its counts or its equivalent."""
    _org, wg, _device = assign_device(tool, hub, account)
    task = new_task(tool, wg)
    answer = empty(task)
    assert tool.run("task", "usage", "--task", "x")[1]["error"] == "invalid_argument"
    assert tool.run("task", "usage", "--task", uuid7())[1]["hub_error"] == "not_found"
    other, _bob, _org, _wg = reader(tool, hub, tmp_path)
    assert other.run("task", "usage", "--task", task)[1]["hub_error"] == "not_found"
    without_equivalent = {**answer, "total": {**answer["total"], "equivalent": None}}
    no_total = {**answer, "total": {**answer["total"], "equivalent": {"total_micro_usd": "x"}}}
    for broken in (
        {**answer, "task_id": uuid7()},
        {**answer, "total": None},
        {**answer, "total": {"tokens": 1}},
        without_equivalent,
        no_total,
    ):
        consumption(hub).answers[task] = broken
        assert tool.run("task", "usage", "--task", task)[1]["reason"] == "response_invalid"


def test_the_market_prices(tool: Tool, hub: HubFake, account: User, tmp_path: Path) -> None:
    """ADR-477 section 7: an admin reads the market price list with the source of every price; nobody else."""
    org, _wg, _device = assign_device(tool, hub, account)
    code, shown = tool.run("market-prices", "--org", org)
    assert code == 0, shown
    assert (shown["prices"], shown["in_force"]["vcpu"]) == (PRICES["prices"], 1)
    assert (shown["currency"], shown["invalid"]) == ("USD", 0)
    other, _bob, _org, _wg = reader(tool, hub, tmp_path)
    assert other.run("market-prices", "--org", org)[1]["hub_error"] == "not_found"
    hub.hooks[("GET", f"/v1/orgs/{org}/market-prices")] = lambda body, request: (200, {"prices": None})
    assert tool.run("market-prices", "--org", org)[1]["reason"] == "response_invalid"
    broken = {"prices": [*PRICES["prices"], {"price_id": 2}], "in_force": {}}
    hub.hooks[("GET", f"/v1/orgs/{org}/market-prices")] = lambda body, request: (200, broken)
    assert tool.run("market-prices", "--org", org)[1]["invalid"] == 1


def test_the_cost_warning(tool: Tool, hub: HubFake, account: User) -> None:
    """03-api.md section 4.11b: the thresholds of the org; an admin changes one, the other is kept as it is."""
    org, _wg, _device = assign_device(tool, hub, account)
    path = f"/v1/orgs/{org}/cost-warning"
    stored: dict[str, Any] = {"usd_micro": None, "requests": None}
    sent: list[Any] = []

    def answer() -> dict[str, Any]:
        return {
            "usd_micro": stored["usd_micro"] or 150_000_000,
            "requests": stored["requests"] or 2000,
            "usd_micro_default": stored["usd_micro"] is None,
            "requests_default": stored["requests"] is None,
        }

    def put(body: Any, request: Any) -> tuple[int, Any]:
        sent.append(body)
        stored.update(body)
        return 200, answer()

    hub.hooks[("GET", path)] = lambda body, request: (200, answer())
    hub.hooks[("PUT", path)] = put
    code, shown = tool.run("cost-warning", "--org", org)
    assert code == 0, shown
    assert shown == {"ok": True, "org_id": org, **answer()}
    assert sent == []
    # 12.5 USD; the requests keep their default
    code, shown = tool.run("cost-warning", "--org", org, "--usd", "12.5")
    assert code == 0, shown
    assert sent[-1] == {"usd_micro": 12_500_000, "requests": None}
    assert (shown["usd_micro"], shown["usd_micro_default"], shown["requests_default"]) == (12_500_000, False, True)
    # the requests; the chosen USD threshold is kept
    assert tool.run("cost-warning", "--org", org, "--requests", "500")[1]["requests"] == 500
    assert sent[-1] == {"usd_micro": 12_500_000, "requests": 500}
    # back to the default, one or both
    assert tool.run("cost-warning", "--org", org, "--default", "usd")[1]["usd_micro_default"] is True
    assert sent[-1] == {"usd_micro": None, "requests": 500}
    tool.run("cost-warning", "--org", org, "--usd", "1", "--default", "requests")
    assert sent[-1] == {"usd_micro": 1_000_000, "requests": None}
    tool.run("cost-warning", "--org", org, "--default", "usd", "--default", "requests")
    assert sent[-1] == {"usd_micro": None, "requests": None}
    count = len(sent)
    # refused before anything is sent: not a positive amount of micro-USD, no positive count, a threshold set and reset
    for argv in (
        ("--usd", "0"),
        ("--usd", "-3"),
        ("--usd", "x"),
        ("--usd", "0.0000001"),
        ("--usd", "inf"),
        ("--requests", "0"),
        ("--usd", "5", "--default", "usd"),
        ("--requests", "5", "--default", "requests"),
    ):
        assert tool.run("cost-warning", "--org", org, *argv)[1]["error"] == "invalid_argument", argv
    assert tool.run("cost-warning", "--org", "x")[1]["error"] == "invalid_argument"
    assert len(sent) == count
    # an answer without the thresholds' form is refused, also a boolean for a number
    for broken in ({"usd_micro": 1}, {**answer(), "requests": True}, {**answer(), "usd_micro_default": 1}):

        def malformed(body: Any, request: Any, broken: dict[str, Any] = broken) -> tuple[int, Any]:
            return 200, broken

        hub.hooks[("GET", path)] = malformed
        assert tool.run("cost-warning", "--org", org)[1]["reason"] == "response_invalid"
    hub.hooks[("GET", path)] = lambda body, request: (404, {"error": "not_found"})
    assert tool.run("cost-warning", "--org", org)[1]["hub_error"] == "not_found"


def test_the_consumption_orders_of_the_task_lists() -> None:
    rows: list[dict[str, Any]] = [
        {"task_id": "a", "consumption": {"tokens": 5, "runtime": 1}},
        {"task_id": "b", "consumption": {"tokens": 9, "runtime": 1}},
        {"task_id": "c"},
        {"task_id": "d", "consumption": {"tokens": True}},
    ]
    assert [row["task_id"] for row in sorted(rows, key=tickets.sort_key("tokens"), reverse=True)] == [
        "b",
        "a",
        "d",
        "c",
    ]
    assert [row["task_id"] for row in sorted(rows, key=tickets.sort_key("runtime"), reverse=True)] == [
        "b",
        "a",
        "d",
        "c",
    ]
    assert tickets.figure({"consumption": None}, "tokens") == -1
    assert set(tickets.FIGURES) < set(tickets.ORDERS)
