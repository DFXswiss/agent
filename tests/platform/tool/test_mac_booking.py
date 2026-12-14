"""`agent-platform wg mac-booking` (ADR-1106): the workgroup's booking of a dedicated Mac as the hub serves it, its end
by a member, and the `mac.state` events of a booked Mac (scope `workgroup`, reason `moved`)."""

from __future__ import annotations

from typing import Any

import pytest

from agent_platform import mac
from agent_platform.errors import PlatformError
from agent_runner.crypto.ids import uuid7

from .conftest import Tool
from .hubfake import HubFake, User
from .seeding import default_wg

TIME = "2026-12-14T10:00:00.000Z"


def booking(**changes: Any) -> dict[str, Any]:
    found: dict[str, Any] = {
        "booking_id": uuid7(),
        "state": "active",
        "device_id": uuid7(),
        "booked_by": None,
        "minimum_hours": 24,
        "created_at": TIME,
        "started_at": TIME,
        "minimum_until": "2026-12-15T10:00:00.000Z",
        "ends_at": "2026-12-15T10:00:00.000Z",
        "ended_at": None,
        "ended_by": None,
        "minimum_charged": True,
        "holders": [
            {
                "session_id": uuid7(),
                "task_id": uuid7(),
                "assigned_by": None,
                "assigned_at": TIME,
                "unassigned_at": None,
                "reason": None,
            }
        ],
        "holders_truncated": False,
    }
    found.update(changes)
    return found


def view(held: dict[str, Any] | None, *agents: str) -> dict[str, Any]:
    return {
        "booking": held,
        "can_end": False,
        "agents": [
            {
                "session_id": agent,
                "task_id": uuid7(),
                "task_number": 1,
                "subagent": False,
                "device_id": uuid7(),
                "takes_mac": True,
            }
            for agent in agents
        ],
        "hours": {"minimum": 24, "maximum": 168},
        "mac_hour_micro_usd": 864000,
        "minimum_charge_micro_usd": 20736000,
    }


def test_the_booking_is_shown_and_ended(tool: Tool, hub: HubFake, account: User) -> None:
    wg = default_wg(hub, account)
    path = f"/v1/workgroups/{wg}/mac-booking"
    held = booking()
    sent: list[Any] = []
    hub.hooks[("GET", path)] = lambda body, request: (200, view(None))
    assert tool.run("wg", "mac-booking", "--wg", wg)[1] == {"ok": True, "wg_id": wg, **view(None)}
    hub.hooks[("GET", path)] = lambda body, request: (200, view(held))
    shown = tool.run("wg", "mac-booking", "--wg", wg)[1]
    assert (shown["booking"]["booking_id"], shown["booking"]["holders"]) == (held["booking_id"], held["holders"])
    assert shown["minimum_charge_micro_usd"] == 20736000

    def end(body: Any, request: Any) -> tuple[int, Any]:
        sent.append(body)
        return 200, {"booking": {**held, "state": "ended", "ended_by": account.id}}

    hub.hooks[("POST", f"{path}/end")] = end
    ended = tool.run("wg", "mac-booking", "--wg", wg, "--end", held["booking_id"])[1]
    assert (ended["booking"]["state"], ended["booking"]["ended_by"]) == ("ended", account.id)
    assert sent == [{"booking_id": held["booking_id"]}]


def test_a_member_books_the_mac_for_an_agent_and_gives_it_to_another(tool: Tool, hub: HubFake, account: User) -> None:
    wg = default_wg(hub, account)
    path = f"/v1/workgroups/{wg}/mac-booking"
    first, second = uuid7(), uuid7()
    held = booking()
    sent: list[tuple[str, Any]] = []

    def answer(method: str) -> Any:
        def served(body: Any, request: Any) -> tuple[int, Any]:
            sent.append((method, body))
            return 200, view(held, first, second)

        return served

    hub.hooks[("POST", path)] = answer("POST")
    hub.hooks[("PUT", f"{path}/holder")] = answer("PUT")
    booked = tool.run("wg", "mac-booking", "--wg", wg, "--book", first, "--hours", "48")[1]
    assert booked["booking"]["booking_id"] == held["booking_id"]
    assert [agent["session_id"] for agent in booked["agents"]] == [first, second]
    # the move reads the live booking first and names it
    hub.hooks[("GET", path)] = lambda body, request: (200, view(held, first, second))
    tool.run("wg", "mac-booking", "--wg", wg, "--assign", second)
    assert sent == [
        ("POST", {"session_id": first, "hours": 48}),
        ("PUT", {"booking_id": held["booking_id"], "session_id": second}),
    ]
    # nothing to give without a booking
    hub.hooks[("GET", path)] = lambda body, request: (200, view(None, first))
    assert tool.run("wg", "mac-booking", "--wg", wg, "--assign", second)[1]["error"] == "not_found"


def test_refusals_and_answers_outside_the_contract(tool: Tool, hub: HubFake, account: User) -> None:
    wg = default_wg(hub, account)
    path = f"/v1/workgroups/{wg}/mac-booking"
    assert tool.run("wg", "mac-booking", "--wg", "x")[1]["error"] == "invalid_argument"
    assert tool.run("wg", "mac-booking", "--wg", wg, "--end", "x")[1]["error"] == "invalid_argument"
    assert tool.run("wg", "mac-booking", "--wg", wg, "--book", "x")[1]["error"] == "invalid_argument"
    for hours in ("23", "169"):
        refused = tool.run("wg", "mac-booking", "--wg", wg, "--book", uuid7(), "--hours", hours)[1]
        assert refused["error"] == "invalid_argument"
    both = tool.run("wg", "mac-booking", "--wg", wg, "--book", uuid7(), "--assign", uuid7())[1]
    assert both["error"] == "invalid_argument"
    with pytest.raises(PlatformError):
        mac.wg_mac_booking(None, "x")  # type: ignore[arg-type]
    hub.hooks[("POST", f"{path}/end")] = lambda body, request: (
        409,
        {"error": "conflict", "detail": {"reason": "minimum_not_passed"}},
    )
    refused = tool.run("wg", "mac-booking", "--wg", wg, "--end", uuid7())[1]
    assert (refused["error"], refused["hub_error"]) == ("hub_refused", "conflict")
    for answer in (
        {},
        {"booking": None},
        {**view(None), "more": 1},
        {**view(None), "booking": 1},
        {**view(None), "booking": {"state": "active"}},
        {**view(None), "booking": booking(holders=1)},
        # the form before MAC-BOOKING-HOLDERS-CAP (no flag) and a flag that is no boolean
        {**view(None), "booking": {key: value for key, value in booking().items() if key != "holders_truncated"}},
        {**view(None), "booking": booking(holders_truncated="false")},
        {**view(None), "agents": 1},
    ):

        def served(body: Any, request: Any, answer: Any = answer) -> tuple[int, Any]:
            return 200, answer

        hub.hooks[("GET", path)] = served
        assert tool.run("wg", "mac-booking", "--wg", wg)[1]["reason"] == "response_invalid", answer


def test_an_older_tool_writes_before_it_refuses_the_answer(
    tool: Tool, hub: HubFake, account: User, monkeypatch: pytest.MonkeyPatch
) -> None:
    """An agent tool from before MAC-BOOKING-HOLDERS-CAP (its key set without `holders_truncated`) checks the answer
    after the hub carried out the write: `--book` and `--end` reach the hub and still end in `response_invalid`
    (contracts/changes/MAC-BOOKING-HOLDERS-CAP.md); `--assign` sends nothing after the read it refuses."""
    monkeypatch.setattr(mac, "BOOKING_KEYS", mac.BOOKING_KEYS - {"holders_truncated"})
    wg = default_wg(hub, account)
    path = f"/v1/workgroups/{wg}/mac-booking"
    agent, held = uuid7(), booking()
    sent: list[str] = []

    def answer(method: str, served: Any) -> Any:
        def hook(body: Any, request: Any) -> tuple[int, Any]:
            sent.append(method)
            return 200, served

        return hook

    hub.hooks[("POST", path)] = answer("book", view(held, agent))
    hub.hooks[("POST", f"{path}/end")] = answer("end", {"booking": {**held, "state": "ended"}})
    hub.hooks[("GET", path)] = answer("read", view(held, agent))
    hub.hooks[("PUT", f"{path}/holder")] = answer("assign", view(held, agent))
    for argv in (("--book", agent), ("--end", held["booking_id"]), (), ("--assign", agent)):
        assert tool.run("wg", "mac-booking", "--wg", wg, *argv)[1]["reason"] == "response_invalid", argv
    assert sent == ["book", "end", "read", "read"]


def test_a_booked_mac_state_is_read() -> None:
    body = {
        "mac_id": "mac-0000000a",
        "state": "released",
        "scope": "workgroup",
        "purpose": "Build the iOS app",
        "box": "mini-01",
        "model": "Mac mini (M6)",
        "chip": "Apple M6",
        "position": None,
        "reason": "moved",
        "until": TIME,
        "started_at": TIME,
        "ended_at": TIME,
        "runtime_ms": 0,
    }
    assert mac.parse_state(body) == body
    assert mac.parse_state({**body, "scope": "org"}) is None
