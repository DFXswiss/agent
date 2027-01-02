"""`subscriptions mailbox --from-kas` inside a session (ADR-5505, ADR-4749 D6): a session's guest reaches the hub alone,
so the device that checks the mailboxes makes every call of the mail provider (`agent_platform.kas_device`, the device
request `kas.call`).

The hub double relays the sealed requests as the hub does; the device of these tests is the runner's own handler code
(`agent_runner.login.kas_call.call`) behind a mocked KAS API, so the tool, the sealed request, the device's call and the
provider's answer are the real ones end to end. Who may send a `kas.call` the hub decides
(`tests/platform/hub/subscriptions/test_kas_call.py`); here its refusal is what the hub double answers. No test reaches the
provider."""

from __future__ import annotations

import json
import logging
from collections.abc import Callable
from typing import Any, cast

import httpx
import pytest

from agent_platform import devicereq, kas, kas_device, kas_mailbox, relay
from agent_platform.errors import PlatformError
from agent_runner.login import kas_call

from .conftest import Tool
from .fakes.kas import LOGIN, PASSWORD, KasFake
from .fakes.kas import account as mail_account
from .fakes.relay import opened
from .fakes.relay import relay as relayed
from .fakes.subscriptions import state_of
from .hubfake import HubFake, User
from .test_kas_mailbox import (  # noqa: F401 - `kas_api` and `mailboxes` are fixtures of these tests too
    BOX_HOST,
    DONE,
    TAKE,
    assert_no_secret,
    device_for,
    kas_api,
    mailboxes,
    store_kas,
    subscription,
)
from .test_subscriptions import stored

HUMAN_ONLY = (403, {"error": "forbidden", "detail": {"reason": "human_only"}})
"""What the hub answers a `kas.call` of the agent of an ordinary session (`agent_hub.requests.store`)."""


@pytest.fixture
def session(monkeypatch: pytest.MonkeyPatch) -> None:
    """Session mode: the guest reaches the hub alone."""
    monkeypatch.setattr(kas_device, "in_session", lambda: True)


def device(hub: HubFake, calls: int = 8) -> list[dict[str, Any]]:
    """The device answers the next `calls` requests `kas.call` with the runner's own handler code; the bodies it opened,
    each checked against the form the handler takes."""
    seen: list[dict[str, Any]] = []

    def play(body: object) -> dict[str, object]:
        assert isinstance(body, dict)
        assert kas_call.formed(body), sorted(body)
        seen.append(dict(body))
        answer = kas_call.call(dict(body))
        assert devicereq.response_body(kas_call.KIND, dict(answer)) is not None, answer
        return answer

    relayed(hub).script[kas_call.KIND] = [[(play, True)] for _ in range(calls)]
    return seen


def calls_of(hub: HubFake) -> list[dict[str, Any]]:
    return [item for item in relayed(hub).requests.values() if item["kind"] == kas_call.KIND]


def test_a_session_refuses_the_option_no_more() -> None:
    """ADR-4749 D6: the tool refuses `--from-kas` in no session itself; the hub decides by the agent that sends the
    calls. The steps of a login on the person's computer stay refused there."""
    assert not relay.refused_in_session(["subscriptions", "mailbox", "--from-kas", "--all-missing"])
    assert not relay.refused_in_session(["subscriptions", "mailbox", "--from-kas", "--id", "x", "--dry-run"])
    assert ("subscriptions", "mailbox") not in relay.LOCAL_OPTIONS
    assert relay.refused_in_session(["subscriptions", "check", "--click", "1,1"])
    assert "--from-kas" in relay.ORG_KAS_IN_SESSION


def test_in_a_session_the_mailboxes_are_taken_over_through_the_device(
    tool: Tool,
    hub: HubFake,
    account: User,
    kas_api: KasFake,  # noqa: F811
    session: None,
    *,
    capsys: pytest.CaptureFixture[str],
    caplog: pytest.LogCaptureFixture,
) -> None:
    """End to end: the list of the mail accounts and every new password go to the provider through the device, each
    as its own sealed request, and the mailboxes are stored and checked as on the person's computer."""
    caplog.set_level(logging.DEBUG)
    chosen = device_for(tool, hub, account)
    store_kas(tool)
    kas_api.accounts = [
        mail_account("m0000001", "ada@example.org", autologin="N"),
        mail_account("m0000002", "ben@example.org", autologin="Y"),
        mail_account("m0000009", "other@example.org"),
    ]
    ada = subscription(hub, account, "Ada@Example.org", 1.0, name="Ada")
    ben = subscription(hub, account, "ben@example.org", 2.0, name="Ben")
    seen = device(hub)
    relayed(hub).script["mailbox.check"] = [[(DONE, True)], [(DONE, True)]]
    code, answer = tool.run(*TAKE, "--all-missing", "--wait", "5")
    assert code == 0, answer
    assert [(row["subscription_id"], row["result"]) for row in answer["subscriptions"]] == [
        (ada, "set_checked"),
        (ben, "set_checked"),
    ]
    assert (answer["dry_run"], answer["kas_login"]) == (False, LOGIN)
    # every call of the provider was one request to the device that checks the mailboxes, and nothing else was sent
    assert [body["action"] for body in seen] == ["mail_accounts", "set_password", "set_password"]
    assert {(body["login"], body["password"]) for body in seen} == {(LOGIN, PASSWORD)}
    assert [(body["mail_login"], body["autologin"]) for body in seen[1:]] == [("m0000001", "N"), ("m0000002", "Y")]
    assert [body["mail_password"] for body in seen[1:]] == [
        kas_api.passwords["m0000001"],
        kas_api.passwords["m0000002"],
    ]
    sent = calls_of(hub)
    assert {item["device_id"] for item in sent} == {chosen}
    assert [item["state"] for item in sent] == ["answered"] * 3
    sealed = [cast(dict[str, Any], opened(hub, item["request_id"])) for item in sent]
    assert [body["action"] for body in sealed] == [body["action"] for body in seen]
    assert set(kas_api.passwords) == {"m0000001", "m0000002"}
    assert "m0000009" not in json.dumps([params for _method, params in kas_api.calls if "KasRequestParams" in params])
    # each request is a call of its own at the provider; the wait it asks for is kept between them
    assert kas_api.actions() == [
        "KasAuth",
        "get_mailaccounts",
        "KasAuth",
        "update_mailaccount",
        "KasAuth",
        "update_mailaccount",
    ]
    assert kas_api.pauses == [0.5, 0.5]
    for record_id, login, email in ((ada, "m0000001", "Ada@Example.org"), (ben, "m0000002", "ben@example.org")):
        assert stored(hub, account, record_id)["mailbox"] == {
            "imap_host": BOX_HOST,
            "imap_port": 993,
            "imap_user": login,
            "imap_password": kas_api.passwords[login],
            "email": email,
        }
    # the passwords leave the guest only inside the sealed requests: not in the output, a log, or what the hub holds
    captured = capsys.readouterr()
    assert_no_secret(kas_api, json.dumps(answer), captured.out, captured.err, caplog.text)
    assert_no_secret(kas_api, json.dumps(relayed(hub).requests), json.dumps(state_of(hub).records))
    assert_no_secret(kas_api, json.dumps([[request.path, request.query] for request in hub.requests]))


def test_in_a_session_the_dry_run_asks_the_device_and_changes_nothing(
    tool: Tool,
    hub: HubFake,
    account: User,
    kas_api: KasFake,  # noqa: F811
    session: None,
) -> None:
    store_kas(tool)
    kas_api.accounts = [mail_account("m0000001", "ada@example.org")]
    ada = subscription(hub, account, "ada@example.org", name="Ada")
    # no device can be asked: nothing is read at the provider
    code, none = tool.run(*TAKE, "--all-missing", "--dry-run")
    assert (code, none["error"]) == (1, "no_device"), none
    assert kas_api.calls == []
    device_for(tool, hub, account)
    seen = device(hub)
    code, answer = tool.run(*TAKE, "--all-missing", "--dry-run")
    assert code == 0, answer
    (row,) = answer["subscriptions"]
    assert (row["subscription_id"], row["result"], row["mail_login"]) == (ada, "planned", "m0000001")
    assert [body["action"] for body in seen] == ["mail_accounts"]
    assert kas_api.actions() == ["KasAuth", "get_mailaccounts"]
    assert kas_api.passwords == {}
    assert_no_secret(kas_api, json.dumps(answer), json.dumps(relayed(hub).requests))


def test_the_agent_of_an_ordinary_session_is_refused_and_nothing_reaches_the_provider(
    tool: Tool,
    hub: HubFake,
    account: User,
    kas_api: KasFake,  # noqa: F811
    session: None,
) -> None:
    """The hub's refusal of the sender is the command's refusal, with the hub's reason; no call is made."""
    device_for(tool, hub, account)
    store_kas(tool)
    kas_api.accounts = [mail_account("m0000001", "ada@example.org")]
    subscription(hub, account, "ada@example.org", name="Ada")
    device(hub)
    for argv in (("--all-missing",), ("--all-missing", "--dry-run")):
        relayed(hub).refusals[kas_call.KIND] = [HUMAN_ONLY]
        code, answer = tool.run(*TAKE, *argv)
        assert code == 1, answer
        assert (answer["error"], answer["hub_error"], answer["reason"]) == ("hub_refused", "forbidden", "human_only")
        assert_no_secret(kas_api, json.dumps(answer))
    assert (kas_api.calls, calls_of(hub)) == ([], [])


def _unreachable(monkeypatch: pytest.MonkeyPatch) -> None:
    def down(_request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("no route")

    monkeypatch.setattr(kas, "client", lambda: httpx.Client(transport=httpx.MockTransport(down)))


def test_a_provider_the_device_cannot_reach_is_reported_as_such_and_never_as_a_refusal(  # noqa: PLR0917 - fixtures
    tool: Tool,
    hub: HubFake,
    account: User,
    kas_api: KasFake,  # noqa: F811
    session: None,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    device_for(tool, hub, account)
    store_kas(tool)
    kas_api.accounts = [mail_account("m0000001", "ada@example.org")]
    ada = subscription(hub, account, "ada@example.org", name="Ada")
    device(hub)
    working = kas.client
    _unreachable(monkeypatch)
    # the list: the provider's own failure, as on the person's computer
    code, answer = tool.run(*TAKE, "--all-missing")
    assert (code, answer["error"], answer["reason"]) == (1, "kas_refused", "unreachable"), answer
    assert "hub_error" not in answer
    assert [item["state"] for item in calls_of(hub)] == ["answered"]
    # a password: the provider may have set it, so the row says that it is not known
    monkeypatch.setattr(kas, "client", _after(working, 2))
    code, failed = tool.run(*TAKE, "--all-missing")
    assert (code, failed["error"]) == (1, "kas_incomplete"), failed
    (row,) = failed["subscriptions"]
    assert (row["subscription_id"], row["reason"], row["password_replaced"]) == (ada, "kas_unreachable", "unknown")
    assert "mailbox" not in stored(hub, account, ada)


def _after(working: Callable[[], httpx.Client], posts: int) -> Callable[[], httpx.Client]:
    """The provider answers the next `posts` requests (the session and the list) and cannot be reached after them."""
    left = {"posts": posts}

    def down(_request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("no route")

    def client() -> httpx.Client:
        if left["posts"] > 0:
            left["posts"] -= 1
            return working()
        return httpx.Client(transport=httpx.MockTransport(down))

    return client


@pytest.mark.parametrize(
    ("status", "body", "replaced"),
    [
        (503, {"error": "unavailable"}, False),
        (429, {"error": "rate_limited"}, "unknown"),
        (409, {"error": "peer_outdated", "detail": {"devices": []}}, False),
    ],
    ids=["hub-unavailable", "hub-rate-limit", "device-outdated"],
)
def test_a_failure_of_the_hub_is_no_refusal_of_the_provider(  # noqa: PLR0917 - the fixtures of one case
    tool: Tool,
    hub: HubFake,
    account: User,
    kas_api: KasFake,  # noqa: F811
    session: None,
    monkeypatch: pytest.MonkeyPatch,
    status: int,
    body: dict[str, Any],
    replaced: object,
) -> None:
    """A hub that answers `429` or `5xx`, or refuses for the device, ends the list with the hub's own error and a
    password with `call_failed`; neither is named a refusal of the provider or of the sender."""
    monkeypatch.setattr("agent_platform.hub.RATE_WAIT_MAX_S", 0.0)
    device_for(tool, hub, account)
    store_kas(tool)
    kas_api.accounts = [mail_account("m0000001", "ada@example.org")]
    ada = subscription(hub, account, "ada@example.org", name="Ada")
    device(hub)
    relayed(hub).refusals[kas_call.KIND] = [(status, body)]
    code, answer = tool.run(*TAKE, "--all-missing")
    assert (code, answer["error"], answer["hub_error"]) == (1, "hub_refused", body["error"]), answer
    assert answer.get("reason") != "human_only"
    assert kas_api.calls == []
    # the list is read, then the hub fails for the password
    relayed(hub).refusals[kas_call.KIND] = []
    original = devicereq.submit
    sent: list[str] = []

    def submit(*args: Any, **named: Any) -> dict[str, Any]:
        sent.append(args[3]["action"])
        if len(sent) == 2:
            relayed(hub).refusals[kas_call.KIND] = [(status, body)]
        return original(*args, **named)

    monkeypatch.setattr(kas_device, "submit", submit)
    code, failed = tool.run(*TAKE, "--all-missing")
    assert (code, failed["error"]) == (1, "kas_incomplete"), failed
    (row,) = failed["subscriptions"]
    assert (row["subscription_id"], row["result"], row["reason"]) == (ada, "failed", "call_failed")
    assert (row["error"], row["hub_error"], row["password_replaced"]) == ("hub_refused", body["error"], replaced)
    assert kas_api.passwords == {}
    assert "mailbox" not in stored(hub, account, ada)
    assert_no_secret(kas_api, json.dumps(failed))


def test_what_may_have_reached_the_provider_is_told_apart_from_what_did_not() -> None:
    """`kas_device.maybe_sent`: a request the hub may hold and a device that ended without an answer may have called
    the provider; a verified refusal of the hub and a device that refused or had no room did not."""
    unreachable = PlatformError("hub_unreachable")
    timeout = PlatformError("hub_timeout")
    stored_maybe = PlatformError("hub_refused", reason="response_invalid", request_id="r")
    refused = PlatformError("hub_refused", hub_error="forbidden", reason="human_only")
    assert [kas_device.maybe_sent(error) for error in (unreachable, timeout, stored_maybe, refused)] == [
        True,
        True,
        True,
        False,
    ]
    for failure, sent in (
        ("timeout", True),
        ("request_failed", True),
        ("device_shutdown", True),
        ("upstream_error", True),
        ("busy", False),
        ("forbidden", False),
    ):
        error = PlatformError("device_request_failed", failure=failure, request_id="r")
        assert kas_device.maybe_sent(error) is sent, failure
        row = kas_mailbox._call_failure(error)
        assert (row["reason"], row["failure"], row["request_id"]) == ("call_failed", failure, "r")
        assert row["password_replaced"] == ("unknown" if sent else False)


def test_a_device_that_does_not_finish_the_request_fails_the_call_with_its_code(
    tool: Tool,
    hub: HubFake,
    account: User,
    kas_api: KasFake,  # noqa: F811
    session: None,
) -> None:
    """A device that refuses the request (it is not served any more: the agent was revoked, `forbidden`) or has no
    handler for it (`upstream_error`) ends the command with the device's failure, not with one of the provider."""
    device_for(tool, hub, account)
    store_kas(tool)
    kas_api.accounts = [mail_account("m0000001", "ada@example.org")]
    subscription(hub, account, "ada@example.org", name="Ada")
    for failure in ("forbidden", "upstream_error"):
        relayed(hub).script[kas_call.KIND] = [[({"step": "failed", "code": failure}, True)]]
        code, answer = tool.run(*TAKE, "--all-missing")
        assert (code, answer["error"], answer["failure"]) == (1, "device_request_failed", failure), answer
        assert answer["request_id"] == calls_of(hub)[-1]["request_id"]
    assert kas_api.calls == []


def test_an_answer_that_breaks_the_contract_is_never_taken_as_the_providers(  # noqa: PLR0917 - fixtures
    tool: Tool,
    hub: HubFake,
    account: User,
    kas_api: KasFake,  # noqa: F811
    session: None,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A response with another field, a free fault text or a password is unverifiable: the call has no answer."""
    monkeypatch.setattr(kas_device, "WAIT_S", 0)
    device_for(tool, hub, account)
    store_kas(tool)
    subscription(hub, account, "ada@example.org", name="Ada")
    for body in (
        {"step": "done", "delay": 0, "accounts": [], "password": PASSWORD},
        {"step": "fault", "code": "free text of the provider", "delay": 0},
        {"step": "done", "delay": 61},
        {"step": "done", "delay": 0, "accounts": [{"login": "m1", "addresses": [], "autologin": "Y", "quota": 1}]},
    ):
        assert devicereq.response_body(kas_call.KIND, dict(body)) is None
        relayed(hub).script[kas_call.KIND] = [[(body, True)]]
        code, answer = tool.run(*TAKE, "--all-missing", "--dry-run")
        assert (code, answer["error"], answer["failure"]) == (1, "device_request_failed", "timeout"), answer
        assert PASSWORD not in json.dumps(answer)


def test_outside_a_session_the_provider_is_called_from_this_computer_as_before(
    tool: Tool,
    hub: HubFake,
    account: User,
    kas_api: KasFake,  # noqa: F811
) -> None:
    device_for(tool, hub, account)
    store_kas(tool)
    kas_api.accounts = [mail_account("m0000001", "ada@example.org")]
    ada = subscription(hub, account, "ada@example.org", name="Ada")
    relayed(hub).script["mailbox.check"] = [[(DONE, True)]]
    code, answer = tool.run(*TAKE, "--id", ada, "--wait", "5")
    assert (code, answer["subscriptions"][0]["result"]) == (0, "set_checked"), answer
    assert calls_of(hub) == []
    assert kas_api.actions() == ["KasAuth", "get_mailaccounts", "update_mailaccount"]
