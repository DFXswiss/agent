"""The agent tool and the switch of work management (ADR-906 section 11 item 3, work package WM-01) against the hub
double: a command of work management reads `features.work_management` of the hub's `GET /v1/config` with its signed
request, once per run and before its work - outside a platform session and inside one, through the relay. Off, or a
hub that names no `features`, ends the command as `hub_refused` with `reason` `work_management_off` and its sentence,
and no request reaches a route of the feature; on, the work runs and the hub's answers mean what they say."""

from __future__ import annotations

from collections.abc import Iterator
from typing import Any

import pytest

from agent_platform import relay, work
from agent_platform.account import Account
from agent_platform.errors import NEXT, NEXT_FOR_REASON, PlatformError
from agent_platform.state import Home

from .conftest import Tool
from .hubfake import HubFake, Json, Request, User
from .test_session import RelayFake, relay_fake, short_dir

__all__ = ["relay_fake", "short_dir"]

BOARDS = "/v1/orgs/o1/boards"
SENTENCE = {
    "ok": False,
    "error": "hub_refused",
    "reason": "work_management_off",
    "next": NEXT_FOR_REASON[("hub_refused", "work_management_off")],
}


@pytest.fixture
def paired(tool: Tool, hub: HubFake, account: User) -> Iterator[Account]:
    """The paired agent's account on the hub double, which serves one route of work management."""

    def boards(request: Request, body: Any) -> tuple[int, Json]:
        return 200, {"boards": [], "query": dict(request.query)}

    hub.add_route("GET", r"/v1/orgs/o1/boards", boards)
    found = Account.open(Home.from_env(tool.env))
    try:
        yield found
    finally:
        found.close()


def targets(hub: HubFake, start: int = 0) -> list[tuple[str, str]]:
    return [(request.method, request.path) for request in hub.requests[start:]]


def list_boards(account: Account, args: Any, context: Any) -> dict[str, Any]:
    """The work of a command of work management: one request to a route of the feature."""
    return {"args": args, "context": context, **account.call("GET", f"{BOARDS}?limit=10")}


def test_on_the_command_runs_after_one_question(hub: HubFake, paired: Account) -> None:
    seen = len(hub.requests)
    assert work.enabled(paired)
    work.require(paired)
    assert targets(hub, seen) == [("GET", "/v1/config"), ("GET", "/v1/config")]
    # the questions were signed by the agent's key (the signed client accepts only an answer the hub key signed)
    assert all(request.agent is not None for request in hub.requests[seen:])
    seen = len(hub.requests)
    answer = work.command(list_boards)(paired, "args", "context")
    assert answer == {"args": "args", "context": "context", "boards": [], "query": {"limit": "10"}}
    assert targets(hub, seen) == [("GET", "/v1/config"), ("GET", BOARDS)]


@pytest.mark.parametrize(
    "features",
    [{"work_management": False}, None, {}, {"other": True}, {"work_management": "true"}, {"work_management": 1}],
    ids=["off", "older-hub", "no-switch", "another-feature", "text", "number"],
)
def test_off_or_an_older_hub_ends_with_the_sentence_before_any_work(
    hub: HubFake, paired: Account, features: Json | None
) -> None:
    hub.features = features
    seen = len(hub.requests)
    assert not work.enabled(paired)
    with pytest.raises(PlatformError) as required:
        work.require(paired)
    with pytest.raises(PlatformError) as ran:
        work.command(list_boards)(paired, None, None)
    assert (required.value.to_json(), ran.value.to_json()) == (SENTENCE, SENTENCE)
    assert str(SENTENCE["next"]).startswith("Work management is switched off on this hub")
    assert SENTENCE["next"] != NEXT["hub_refused"]
    # the hub was asked for its configuration only: no request reached the route of the feature
    assert targets(hub, seen) == [("GET", "/v1/config")] * 3


def test_features_that_are_no_object_are_off(hub: HubFake, paired: Account) -> None:
    hub.override("r_config", lambda request, body: (200, {"features": ["work_management"]}))
    assert not work.enabled(paired)
    hub.restore("r_config")
    assert work.enabled(paired)


def test_on_a_not_found_is_what_the_hub_says(hub: HubFake, paired: Account) -> None:
    """With the switch on a `404` is an object that does not exist or cannot be read - never the switch."""

    def unknown(account: Account, args: Any, context: Any) -> dict[str, Any]:
        return account.call("GET", "/v1/orgs/o1/boards/b9")

    with pytest.raises(PlatformError) as error:
        work.command(unknown)(paired, None, None)
    assert (error.value.code, error.value.fields.get("hub_error"), error.value.fields.get("reason")) == (
        "hub_refused",
        "not_found",
        None,
    )


def test_a_hub_that_cannot_be_asked_is_not_a_switched_off_one(hub: HubFake, paired: Account) -> None:
    hub.override("r_config", lambda request, body: (503, {"error": "unavailable"}))
    ran: list[str] = []

    def never(account: Account, args: Any, context: Any) -> dict[str, Any]:
        ran.append("work")
        return {}

    with pytest.raises(PlatformError) as error:
        work.command(never)(paired, None, None)
    assert (error.value.fields.get("hub_error"), error.value.fields.get("reason")) == ("unavailable", None)
    assert ran == []


def test_inside_a_session_the_question_goes_through_the_relay(
    tool: Tool, hub: HubFake, account: User, relay_fake: RelayFake
) -> None:
    """Session mode: the tool has no network of its own; the relay forwards its signed `GET /v1/config` like every
    `GET`, and the answer is verified the same way."""
    with relay.session_mode({**tool.env, relay.RELAY_ENV: relay_fake.path}):
        inside = Account.open(Home.from_env(tool.env))
        try:
            assert work.enabled(inside)
            assert [line["args"]["target"] for line in relay_fake.lines] == ["/v1/config"]
            assert "Agent-Signature" in relay_fake.lines[0]["args"]["headers"]
            hub.features = {"work_management": False}
            with pytest.raises(PlatformError) as error:
                work.require(inside)
            assert error.value.to_json() == SENTENCE
            hub.features = None
            assert not work.enabled(inside)
            assert [line["args"]["target"] for line in relay_fake.lines] == ["/v1/config"] * 3
        finally:
            inside.close()


def test_the_refusal_names_no_detail_of_the_hub() -> None:
    refusal = work.switched_off()
    assert (refusal.code, refusal.fields, refusal.detail) == ("hub_refused", {"reason": work.REASON}, {})
