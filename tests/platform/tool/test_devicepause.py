"""`agent-platform device pause|resume` (03-api.md section 4.11, ADR-075 addendum 11): a platform operator
closes a device for new sessions or opens it again through `PUT /v1/platform/devices/{device}/pause`; arguments are
checked before the hub is asked, with the hub's rule for the reason, the hub's refusal is passed on, and an answer that
does not fit the request is not taken."""

from __future__ import annotations

import json
from collections.abc import Callable
from typing import Any

from agent_runner.crypto.ids import uuid7

from .conftest import Tool
from .hubfake import HubFake, User

REASON = "Hardware maintenance until Friday"
NO_BREAK_SPACE = chr(0xA0)
"""A space that is not U+0020: a character of a reason at the hub (`common.json#/$defs/placement_pause_reason`)."""


def route(device: str) -> tuple[str, str]:
    return ("PUT", f"/v1/platform/devices/{device}/pause")


def answering(answer: Any) -> Callable[[Any, Any], tuple[int, Any]]:
    """A hook of the fake hub that answers 200 with `answer`."""

    def hook(body: Any, request: Any) -> tuple[int, Any]:
        return 200, answer

    return hook


def test_pause_and_resume(tool: Tool, hub: HubFake, account: User) -> None:
    device = uuid7()
    pause = {"at": "2026-12-07T19:00:00.000Z", "by": account.id, "reason": REASON}
    sent: list[Any] = []

    def answer(body: Any, request: Any) -> tuple[int, dict[str, Any]]:
        sent.append(body)
        if body["paused"]:
            return 200, {"device_id": device, "changed": True, "pause": pause}
        return 200, {"device_id": device, "changed": False, "pause": None}

    hub.hooks[route(device)] = answer
    code, shown = tool.run("device", "pause", "--device", device, "--reason", REASON)
    assert code == 0, shown
    assert (shown["device_id"], shown["changed"], shown["pause"]) == (device, True, pause)
    code, shown = tool.run("device", "resume", "--device", device)
    assert code == 0, shown
    assert (shown["changed"], shown["pause"]) == (False, None)
    assert sent == [{"paused": True, "reason": REASON}, {"paused": False}]


def test_arguments_are_checked_before_the_hub(tool: Tool, hub: HubFake, account: User) -> None:
    device = uuid7()
    for argv in (
        ("pause", "--device", "not-a-uuid", "--reason", REASON),
        ("resume", "--device", "not-a-uuid"),
        ("pause", "--device", device, "--reason", ""),
        ("pause", "--device", device, "--reason", "   "),
        ("pause", "--device", device, "--reason", "x" * 201),
        ("pause", "--device", device, "--reason", "two\nlines"),
        ("pause", "--device", device, "--reason", "tab\tseparated"),
        ("pause", "--device", device, "--reason", "del\x7f"),
    ):
        assert tool.run("device", *argv)[1]["error"] == "invalid_argument", argv
    assert not [request for request in hub.requests if request.path.startswith("/v1/platform/devices/")]
    hub.hooks[route(device)] = lambda body, request: (200, {"device_id": device, "changed": True, "pause": None})
    assert tool.run("device", "resume", "--device", device)[0] == 0
    # the hub's rule: these reach the hub (its answer here leaves the device open, which a pause cannot)
    reached = ("ä" * 200, " maintenance ", NO_BREAK_SPACE)
    for reason in reached:
        assert tool.run("device", "pause", "--device", device, "--reason", reason)[1]["reason"] == "response_invalid"
    sent = [json.loads(request.raw) for request in hub.requests if request.path == route(device)[1]]
    assert sent[-3:] == [{"paused": True, "reason": reason} for reason in reached]


def test_the_hub_refuses_and_wrong_answers_are_not_taken(tool: Tool, hub: HubFake, account: User) -> None:
    device = uuid7()
    hub.hooks[route(device)] = lambda body, request: (403, {"error": "forbidden"})
    assert tool.run("device", "pause", "--device", device, "--reason", REASON)[1]["hub_error"] == "forbidden"
    pause = {"at": "2026-12-07T19:00:00.000Z", "by": account.id, "reason": REASON}
    for wrong in (
        {"device_id": uuid7(), "changed": True, "pause": pause},  # another device
        {"device_id": device, "changed": "yes", "pause": pause},  # no flag
        {"device_id": device, "changed": True, "pause": None},  # a close that left it open
        {"device_id": device, "changed": True, "pause": "closed"},  # no object
    ):
        hub.hooks[route(device)] = answering(wrong)
        assert tool.run("device", "pause", "--device", device, "--reason", REASON)[1]["reason"] == "response_invalid"
    hub.hooks[route(device)] = lambda body, request: (200, {"device_id": device, "changed": True, "pause": pause})
    assert tool.run("device", "resume", "--device", device)[1]["reason"] == "response_invalid"  # still closed
