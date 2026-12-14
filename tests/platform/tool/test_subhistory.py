"""`subscriptions limits` against the hub double (SUB-LIMITS): the limits of an own subscription as the hub names them,
newest first, a page at a time with the command of the next one, `not_found` for a record that is not the user's and
`response_invalid` for a malformed answer."""

from __future__ import annotations

from typing import Any

import pytest

from agent_runner.crypto.ids import uuid7

from .conftest import Tool
from .fakes.subscriptions import add, state_of
from .hubfake import HubFake, User
from .test_subscriptions import body, sealed

BLOCKED = {
    "id": "0190f000-0000-7000-8000-000000000701",
    "at": "2026-12-01T12:30:00.000Z",
    "kind": "blocked",
    "status": "401",
    "model": None,
    "reason": None,
    "identity": "3",
    "until": None,
    "session_id": "0190f000-0000-7000-8000-000000000801",
    "task_id": "0190f000-0000-7000-8000-000000000901",
    "readable": True,
    "wg_id": "0190f000-0000-7000-8000-000000000a01",
    "org_id": "0190f000-0000-7000-8000-000000000b01",
    "device_id": "0190f000-0000-7000-8000-000000000c01",
    "end": None,
}
REFUSED = {
    **BLOCKED,
    "id": "0190f000-0000-7000-8000-000000000702",
    "at": "2026-12-01T10:00:00.000Z",
    "kind": "runner_refused",
    "status": None,
    "reason": "record_unreadable",
    "until": "2026-12-01T10:05:00.000Z",
    "readable": False,
    "wg_id": None,
    "org_id": None,
    "device_id": None,
    "end": {"cause": "until", "at": "2026-12-01T10:05:00.000Z"},
}
OLDER = {**BLOCKED, "id": "0190f000-0000-7000-8000-000000000703", "end": {"cause": "version", "at": None}}
AHEAD = {**BLOCKED, "id": "0190f000-0000-7000-8000-000000000704", "end": {"cause": "other_version", "at": None}}


def _page(record: str, limits: list[Any], after: str | None) -> dict[str, Any]:
    return {
        "subscription_id": record,
        "primary": False,
        "version": 3,
        "at": "2026-12-01T13:00:00.000Z",
        "limits": limits,
        "next_cursor": after,
    }


def _record(hub: HubFake, account: User) -> str:
    return add(hub, account.id, sealed(hub, account, body(name="Team")))


def test_the_limits_of_an_own_subscription_page_by_page(tool: Tool, hub: HubFake, account: User) -> None:
    record = _record(hub, account)
    state = state_of(hub)
    state.limits[record] = {
        "": _page(record, [BLOCKED, REFUSED], "next-1"),
        "next-1": _page(record, [OLDER, AHEAD], None),
    }
    code, found = tool.run("subscriptions", "limits", "--id", record)
    assert code == 0
    assert found == {
        "ok": True,
        "subscription_id": record,
        "primary": False,
        "version": 3,
        "at": "2026-12-01T13:00:00.000Z",
        "limits": [BLOCKED, REFUSED],
        "next_cursor": "next-1",
        "next": f"agent-platform subscriptions limits --id {record} --cursor next-1",
    }
    code, found = tool.run("subscriptions", "limits", "--id", record, "--cursor", "next-1")
    assert (code, found["limits"], found["next_cursor"]) == (0, [OLDER, AHEAD], None)
    assert "next" not in found
    assert state.limits_queries == [(record, {}), (record, {"cursor": "next-1"})]


def test_a_record_of_version_zero(tool: Tool, hub: HubFake, account: User) -> None:
    """Version 0 is a version like any other (the contract's minimum)."""
    record = _record(hub, account)
    state_of(hub).limits[record] = {"": {**_page(record, [], None), "version": 0}}
    code, found = tool.run("subscriptions", "limits", "--id", record)
    assert (code, found["version"], found["limits"]) == (0, 0, [])


def test_a_record_that_is_not_the_users_is_not_found(tool: Tool, hub: HubFake, account: User) -> None:
    other = hub.add_user()
    foreign = add(hub, other.id, sealed(hub, other, body(name="Other")))
    state_of(hub).limits[foreign] = {"": _page(foreign, [], None)}
    for record in (foreign, uuid7()):
        found = tool.run("subscriptions", "limits", "--id", record)[1]
        assert (found["error"], found["hub_error"]) == ("hub_refused", "not_found")
    assert tool.run("subscriptions", "limits", "--id", "not-a-uuid")[1]["error"] == "invalid_argument"


@pytest.mark.parametrize(
    "change",
    [
        {"limits": None},
        {"subscription_id": "0190f000-0000-7000-8000-000000000999"},
        {"subscription_id": None},
        {"primary": "no"},
        {"version": "3"},
        {"version": None},
        {"version": True},
        {"version": -1},
        {"at": "yesterday"},
        {"next_cursor": 5},
        {"next_cursor": ""},
        {"limits": ["noise"]},
        {"limits": [{**BLOCKED, "id": None}]},
        {"limits": [{**BLOCKED, "id": ""}]},
        {"limits": [{**BLOCKED, "session_id": 5}]},
        {"limits": [{**BLOCKED, "kind": "guessed"}]},
        {"limits": [{**BLOCKED, "status": "500"}]},
        {"limits": [{**BLOCKED, "at": None}]},
        {"limits": [{**BLOCKED, "until": "later"}]},
        {"limits": [{**BLOCKED, "readable": "yes"}]},
        {"limits": [{**BLOCKED, "model": ""}]},
        {"limits": [{key: value for key, value in BLOCKED.items() if key != "end"}]},
        {"limits": [{**BLOCKED, "end": "until"}]},
        {"limits": [{**BLOCKED, "end": {"cause": "guessed", "at": None}}]},
        {"limits": [{**BLOCKED, "end": {"cause": "until", "at": "soon"}}]},
        {"limits": [{**BLOCKED, "end": {"cause": "until"}}]},
    ],
)
def test_a_malformed_answer_is_refused(tool: Tool, hub: HubFake, account: User, change: dict[str, Any]) -> None:
    record = _record(hub, account)
    state_of(hub).limits[record] = {"": {**_page(record, [BLOCKED], None), **change}}
    assert tool.run("subscriptions", "limits", "--id", record)[1]["reason"] == "response_invalid"
