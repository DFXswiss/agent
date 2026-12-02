"""`task usage --task` against the hub double (ADR-477): the hub's consumption of the task with the runtime of its work
VMs and dedicated Macs from their sealed state events, the checks of the answer, and the consumption orders of the
task lists (`tickets.sort_key`)."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest

from agent_platform import tickets, workvm
from agent_runner.crypto.encoding import format_time
from agent_runner.crypto.ids import uuid7

from .conftest import Tool
from .fakes.consumption import consumption, empty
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


@pytest.fixture
def fixed_now(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(workvm, "now_ms", lambda: NOW_MS)


@pytest.mark.usefixtures("fixed_now")
def test_task_usage(tool: Tool, hub: HubFake, account: User, tmp_path: Path) -> None:
    _org, wg, device = assign_device(tool, hub, account)
    task = new_task(tool, wg)
    code, shown = tool.run("task", "usage", "--task", task)
    assert code == 0, shown
    assert shown == {
        "ok": True,
        **empty(task) | {"at": shown["at"]},
        "runtime": {"sessions_ms": 0, "workvms_ms": 0, "workvms": 0, "macs_ms": 0, "macs": 0, "running": False},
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
    # only released Macs and deleted VMs: nothing runs any more
    device_event(hub, account, device, "workvm.state", {**vm_state("wvm-0a1b2c3d"), "state": "deleted"}, **place)
    device_event(hub, account, device, "mac.state", {**mac_state("mac-0a1b2c3d"), "state": "released"}, **place)
    assert tool.run("task", "usage", "--task", task)[1]["runtime"]["running"] is False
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
    other_kinds = [item for item in everything if item["event"]["header"]["kind"] not in ("workvm.state", "mac.state")]
    assert tool.run("task", "usage", "--task", task)[1]["unverified"] == 2 + len(other_kinds)
    del hub.hooks[("GET", f"/v1/scopes/{wg}/events")]
    hub.wraps[:] = [wrap for wrap in hub.wraps if wrap["scope"] != "wg" or wrap["recipient_id"] != account.id]
    locked = tool.run("task", "usage", "--task", task)[1]
    assert (locked["locked"], locked["runtime"]["workvms"]) == (7, 0)
    # refusals: malformed, unknown and foreign IDs, an answer of another task or without its counts
    assert tool.run("task", "usage", "--task", "x")[1]["error"] == "invalid_argument"
    assert tool.run("task", "usage", "--task", uuid7())[1]["hub_error"] == "not_found"
    other, _bob, _org, _wg = reader(tool, hub, tmp_path)
    assert other.run("task", "usage", "--task", task)[1]["hub_error"] == "not_found"
    for broken in ({**answer, "task_id": uuid7()}, {**answer, "total": None}, {**answer, "total": {"tokens": 1}}):
        consumption(hub).answers[task] = broken
        assert tool.run("task", "usage", "--task", task)[1]["reason"] == "response_invalid"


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
