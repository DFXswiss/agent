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
                "assigned_at": TIME,
                "unassigned_at": None,
                "reason": None,
            }
        ],
    }
    found.update(changes)
    return found


def test_the_booking_is_shown_and_ended(tool: Tool, hub: HubFake, account: User) -> None:
    wg = default_wg(hub, account)
    path = f"/v1/workgroups/{wg}/mac-booking"
    held = booking()
    sent: list[Any] = []
    hub.hooks[("GET", path)] = lambda body, request: (200, {"booking": None})
    assert tool.run("wg", "mac-booking", "--wg", wg)[1] == {"ok": True, "wg_id": wg, "booking": None}
    hub.hooks[("GET", path)] = lambda body, request: (200, {"booking": held})
    shown = tool.run("wg", "mac-booking", "--wg", wg)[1]
    assert (shown["booking"]["booking_id"], shown["booking"]["holders"]) == (held["booking_id"], held["holders"])

    def end(body: Any, request: Any) -> tuple[int, Any]:
        sent.append(body)
        return 200, {"booking": {**held, "state": "ended", "ended_by": account.id}}

    hub.hooks[("POST", f"{path}/end")] = end
    ended = tool.run("wg", "mac-booking", "--wg", wg, "--end", held["booking_id"])[1]
    assert (ended["booking"]["state"], ended["booking"]["ended_by"]) == ("ended", account.id)
    assert sent == [{"booking_id": held["booking_id"]}]


def test_refusals_and_answers_outside_the_contract(tool: Tool, hub: HubFake, account: User) -> None:
    wg = default_wg(hub, account)
    path = f"/v1/workgroups/{wg}/mac-booking"
    assert tool.run("wg", "mac-booking", "--wg", "x")[1]["error"] == "invalid_argument"
    assert tool.run("wg", "mac-booking", "--wg", wg, "--end", "x")[1]["error"] == "invalid_argument"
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
        {"booking": None, "more": 1},
        {"booking": 1},
        {"booking": {"state": "active"}},
        {"booking": booking(holders=1)},
    ):

        def served(body: Any, request: Any, answer: Any = answer) -> tuple[int, Any]:
            return 200, answer

        hub.hooks[("GET", path)] = served
        assert tool.run("wg", "mac-booking", "--wg", wg)[1]["reason"] == "response_invalid", answer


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
