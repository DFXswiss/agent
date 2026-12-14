"""The dedicated Macs of a session (17-dedicated-mac.md sections 8 and 9, ADR-325): `session mac` against the hub
double (current state per Mac, newest first, runtime of the session and of the task), the contract check of the
`mac.state` body, and a command on the Mac in `session workvm`."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import Any

import pytest

from agent_platform import devicereq, mac, workvm
from agent_runner.crypto.encoding import format_time
from agent_runner.crypto.ids import uuid7

from .conftest import Tool
from .fakes.relay import opened, relay
from .fakes.sessions import add_session, device_event, state_of
from .hubfake import HubFake, User
from .seeding import assign_device, new_task

NOW = datetime(2026, 11, 26, 18, 0, 0, tzinfo=UTC)
NOW_MS = int(NOW.timestamp() * 1000)


def at(seconds: float) -> str:
    return format_time(NOW - timedelta(seconds=seconds))


def body(mac_id: str = "mac-0a1b2c3d", **changes: Any) -> dict[str, Any]:
    value = {
        "mac_id": mac_id,
        "state": "assigned",
        "scope": "task",
        "purpose": "Build the iOS app",
        "box": "mini-01",
        "model": "Mac mini (M6)",
        "chip": "Apple M6",
        "position": None,
        "reason": None,
        "until": at(-3600),
        "started_at": at(60),
        "ended_at": None,
        "runtime_ms": 0,
    }
    return {**value, **changes}


@pytest.fixture
def fixed_now(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(mac, "now_ms", lambda: NOW_MS)


@pytest.mark.usefixtures("fixed_now")
def test_the_macs_of_a_session(tool: Tool, hub: HubFake, account: User) -> None:
    org, wg, device = assign_device(tool, hub, account)
    task = new_task(tool, wg)
    session = add_session(hub, task, device=device)
    place = {"wg": wg, "task": task, "session": session}
    code, shown = tool.run("session", "mac", "--session", session)
    assert code == 0, shown
    assert (shown["macs"], shown["runtime"], shown["task_id"]) == ([], {"session_ms": 0, "task_ms": 0}, task)
    assert shown["url"] == f"{hub.origin}/o/{org}/t/{task}"  # the task's page (`agent_platform.weblinks`)
    waiting = body(state="waiting", box=None, model=None, chip=None, position=2, reason="erasing", until=None)
    device_event(hub, account, device, "mac.state", waiting, **place)
    assert tool.run("session", "mac", "--session", session)[1]["macs"][0]["position"] == 2
    device_event(hub, account, device, "mac.state", body(), **place)
    assigned = tool.run("session", "mac", "--session", session)[1]
    assert [(m["state"], m["box"]) for m in assigned["macs"]] == [("assigned", "mini-01")]
    assert assigned["runtime"] == {"session_ms": 60_000, "task_ms": 60_000}
    released = body(state="released", reason="idle", ended_at=at(0), runtime_ms=90_000)
    device_event(hub, account, device, "mac.state", released, **place)
    device_event(hub, account, device, "mac.state", body(), **place)  # nothing follows a release
    other = add_session(hub, task, device=device)
    device_event(
        hub, account, device, "mac.state", body("mac-0000000b", started_at=at(10)), wg=wg, task=task, session=other
    )
    device_event(hub, account, device, "mac.state", {**body(), "extra": 1}, **place)
    shown = tool.run("session", "mac", "--session", session)[1]
    assert [(m["state"], m["reason"]) for m in shown["macs"]] == [("released", "idle")]
    assert shown["runtime"] == {"session_ms": 90_000, "task_ms": 100_000}
    assert shown["invalid"] == 1
    # a command on the Mac is a work VM run of the mac_id
    run = {
        "workvm_id": "mac-0a1b2c3d",
        "job_id": "j-000000000001",
        "kind": "exec",
        "command": "xcodebuild test",
        "state": "exited",
        "exit_code": 0,
        "started_at": at(30),
        "ended_at": at(20),
        "duration_ms": 10_000,
        "output": "ok",
        "output_bytes": 2,
    }
    device_event(hub, account, device, "workvm.run", run, **place)
    assert tool.run("session", "workvm", "--session", session)[1]["runs"][0]["workvm_id"] == "mac-0a1b2c3d"
    # an event of another task the hub slips in is left out; without the key every event is locked
    stranger = new_task(tool, wg, "Other")
    slipped = device_event(hub, account, device, "mac.state", body(), wg=wg, task=stranger, session=session)
    everything = [*hub.events[wg], slipped]
    hub.hooks[("GET", f"/v1/scopes/{wg}/events")] = lambda request_body, request: (
        200,
        {"events": everything, "next_after": None},
    )
    assert tool.run("session", "mac", "--session", session)[1]["unverified"] >= 1
    del hub.hooks[("GET", f"/v1/scopes/{wg}/events")]
    hub.wraps[:] = [wrap for wrap in hub.wraps if wrap["scope"] != "wg" or wrap["recipient_id"] != account.id]
    locked = tool.run("session", "mac", "--session", session)[1]
    assert (locked["macs"], locked["locked"] > 0) == ([], True)


def test_session_mac_refusals(tool: Tool, hub: HubFake, account: User) -> None:
    _org, wg, device = assign_device(tool, hub, account)
    task = new_task(tool, wg)
    session = add_session(hub, task, device=device)
    assert tool.run("session", "mac", "--session", "x")[1]["error"] == "invalid_argument"
    assert tool.run("session", "mac", "--session", uuid7())[1]["hub_error"] == "not_found"
    state_of(hub).rows[session]["task_id"] = None
    assert tool.run("session", "mac", "--session", session)[1]["reason"] == "response_invalid"


def test_mac_restore_asks_the_device(tool: Tool, hub: HubFake, account: User) -> None:
    """The emergency path (ADR-325 section 6b): the device request `mac.restore` with the box's name."""
    assign_device(tool, hub, account)
    done = {"step": "done", "box": "mini-01", "state": "erasing", "problem": None}
    relay(hub).script["mac.restore"] = [[(done, True)], [({"step": "failed", "code": "forbidden"}, True)]]
    code, shown = tool.run("mac", "restore", "--box", "mini-01", "--wait", "5")
    assert code == 0, shown
    assert (shown["box"], shown["step"], shown["state"]) == ("mini-01", "done", "erasing")
    assert opened(hub, shown["request_id"]) == {"box": "mini-01"}
    code, refused = tool.run("mac", "restore", "--box", "mini-01", "--wait", "5")
    assert (code, refused["error"], refused["failure"]) == (1, "device_request_failed", "forbidden")


def test_the_restore_answer_follows_its_contract() -> None:
    done = {"step": "done", "box": "mini-01", "state": "failed", "problem": "DFU restore: no ECID"}
    assert devicereq.response_body("mac.restore", done) == done
    for bad in (
        {**done, "state": "free"},
        {**done, "box": "Mini 01"},
        {**done, "problem": "x" * 501},
        {**done, "problem": 5},
        {**done, "extra": 1},
        {"step": "progress"},
    ):
        assert devicereq.response_body("mac.restore", bad) is None, bad


def test_contract_check_and_runtime_rules() -> None:
    assert mac.parse_state(body()) is not None
    for bad in (
        body(state="erased"),
        body(position=0),
        body(box="Mini 01"),
        body(purpose=""),
        body(model=""),
        body(reason="gone"),
        {k: v for k, v in body().items() if k != "until"},
        "x",
    ):
        assert mac.parse_state(bad) is None, bad
    states = [
        body("mac-00000001", state="waiting", box=None, model=None, chip=None, position=1, reason="all_assigned"),
        body("mac-00000002", state="released", reason="timeout", runtime_ms=0),
        body("mac-00000003", started_at=at(5)),
    ]
    assert mac.mac_runtime(states, NOW_MS) == 5000
    assert workvm.parse_run({**_run(), "workvm_id": "mac-0a1b2c3d"}) is not None
    assert workvm.parse_run({**_run(), "workvm_id": "box-0a1b2c3d"}) is None


def _run() -> dict[str, Any]:
    return {
        "workvm_id": "wvm-0a1b2c3d",
        "job_id": "j-000000000001",
        "kind": "exec",
        "command": "x",
        "state": "running",
        "exit_code": None,
        "started_at": at(1),
        "ended_at": None,
        "duration_ms": 0,
        "output": "",
        "output_bytes": 0,
    }
