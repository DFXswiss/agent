"""The device request `kas.call` on the device (`agent_runner.login.kas_call`, ADR-5505): the one call of the mail
provider, its answer, and that nothing of the login or of a new mailbox password leaves the call.

The provider is `tests.platform.tool.fakes.kas.KasFake` behind the client of `agent_platform.kas`, the same fake the
agent tool's own suites use: the device and the person's computer send the same calls."""

from __future__ import annotations

import asyncio
import json
from typing import Any, cast

import httpx
import pytest

from agent_platform import kas, kas_device
from agent_runner.login import kas_call, requests
from agent_runner.requests.service import ORG_KINDS, UNREACHABLE, Flow, RequestClosed
from tests.platform.contracts.harness import Contracts
from tests.platform.tool.fakes.kas import LOGIN, PASSWORD, TOKEN, KasFake, account

NEW_PASSWORD = "MAILCANARY0123456789"
SECRETS = (PASSWORD, TOKEN, NEW_PASSWORD, "KASCANARY-listed-password")
CONTRACTS = Contracts.load()


def valid(name: str, body: Any) -> bool:
    return not list(CONTRACTS.validator(f"requests/kas.call.{name}.json").iter_errors(body))


@pytest.fixture
def provider(monkeypatch: pytest.MonkeyPatch) -> KasFake:
    fake = KasFake(accounts=[account("m0000001", "Ada@Example.org", "ada@example.net"), account("m0000002")])
    clock = {"now": 100.0}

    def pause(seconds: float) -> None:
        fake.pauses.append(seconds)
        clock["now"] += seconds

    monkeypatch.setattr(kas, "client", lambda: httpx.Client(transport=httpx.MockTransport(fake.handle)))
    monkeypatch.setattr(kas, "sleep", pause)
    monkeypatch.setattr(kas, "monotonic", lambda: clock["now"])
    return fake


def listing() -> dict[str, Any]:
    return {"action": "mail_accounts", "login": LOGIN, "password": PASSWORD}


def setting(**changed: object) -> dict[str, Any]:
    return {
        "action": "set_password",
        "login": LOGIN,
        "password": PASSWORD,
        "mail_login": "m0000001",
        "mail_password": NEW_PASSWORD,
        "autologin": "N",
        **changed,
    }


class FlowFake:
    """What the handler uses of a flow: the opened body, the hub's word before the call, the answers and the log."""

    id = "0192f0c0-0000-7000-8000-00000000c0de"

    def __init__(self, body: dict[str, Any], *, closed: str | None = None) -> None:
        self.body = body
        self.closed = closed
        self.answers: list[tuple[dict[str, Any], bool]] = []
        self.lines: list[str] = []
        self.confirmed = 0
        self.service = self

    def line(self, text: str) -> None:
        self.lines.append(text)

    async def confirm(self) -> None:
        self.confirmed += 1
        if self.closed is not None:
            raise RequestClosed(self.closed)

    async def respond(self, body: dict[str, Any], *, final: bool = False) -> None:
        self.answers.append((dict(body), final))


def handled(body: dict[str, Any], *, closed: str | None = None) -> FlowFake:
    flow = FlowFake(body, closed=closed)
    asyncio.run(kas_call.kas_call(cast(Flow, flow)))
    return flow


def test_the_kind_is_a_handler_of_the_device_and_may_name_an_organization() -> None:
    assert requests.HANDLERS[kas_call.KIND] is kas_call.kas_call
    assert kas_call.KIND == "kas.call"
    assert kas_call.KIND in ORG_KINDS


def test_the_list_answers_login_addresses_and_autologin_and_nothing_else(provider: KasFake) -> None:
    body = listing()
    assert valid("request", body)
    answer = kas_call.call(body)
    assert answer == {
        "step": "done",
        "accounts": [
            {"login": "m0000001", "addresses": ["ada@example.net", "ada@example.org"], "autologin": "N"},
            {"login": "m0000002", "addresses": [], "autologin": "N"},
        ],
        "delay": 0.5,
    }
    assert valid("response", answer)
    assert body == {}
    assert provider.actions() == ["KasAuth", "get_mailaccounts"]
    assert not any(secret in json.dumps(answer) for secret in SECRETS)


def test_the_password_is_set_with_the_autologin_as_it_was_read(provider: KasFake) -> None:
    body = setting()
    assert valid("request", body)
    answer = kas_call.call(body)
    assert answer == {"step": "done", "delay": 0.5}
    assert valid("response", answer)
    assert body == {}
    assert provider.passwords == {"m0000001": NEW_PASSWORD}
    assert provider.actions() == ["KasAuth", "update_mailaccount"]


@pytest.mark.parametrize(
    ("action", "fault", "code"),
    [
        ("KasAuth", "kas_password_incorrect", "kas_password_incorrect"),
        ("update_mailaccount", "password_syntax_incorrect", "password_syntax_incorrect"),
        ("update_mailaccount", "a fault the client does not know", "fault"),
    ],
)
def test_a_refusal_of_the_provider_is_the_answer_fault_with_its_code(
    provider: KasFake, action: str, fault: str, code: str
) -> None:
    provider.faults[action] = [fault]
    answer = kas_call.call(setting())
    assert (answer["step"], answer["code"]) == ("fault", code)
    assert valid("response", answer)
    assert provider.passwords == {}


def test_a_provider_that_cannot_be_reached_is_unreachable_and_no_failure_of_the_request(
    monkeypatch: pytest.MonkeyPatch, provider: KasFake
) -> None:
    def down(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("no route", request=request)

    monkeypatch.setattr(kas, "client", lambda: httpx.Client(transport=httpx.MockTransport(down)))
    for body in (listing(), setting()):
        answer = kas_call.call(body)
        assert (answer["step"], answer["code"]) == ("fault", "unreachable")
        assert valid("response", answer)
    flow = handled(setting())
    ((answer, final),) = flow.answers
    assert (answer["step"], answer["code"], final) == ("fault", "unreachable", True)
    assert provider.calls == []


@pytest.mark.parametrize("status", [429, 500, 503])
def test_an_answer_of_the_provider_that_is_no_soap_answer_is_never_a_refusal(provider: KasFake, status: int) -> None:
    provider.raw["get_mailaccounts"] = [(status, b"busy")]
    answer = kas_call.call(listing())
    assert answer["step"] == "fault"
    assert answer["code"] in {"unreachable", "response_invalid"}
    assert valid("response", answer)


def test_a_list_longer_than_the_answer_takes_is_response_invalid(provider: KasFake) -> None:
    provider.accounts = [account(f"m{index:07d}") for index in range(kas_call.MAX_ACCOUNTS + 1)]
    assert kas_call.call(listing())["code"] == "response_invalid"
    provider.accounts = [account("m0000001", *(f"a{index}@example.org" for index in range(kas_call.MAX_ADDRESSES + 1)))]
    assert kas_call.call(listing())["code"] == "response_invalid"


def test_the_wait_the_provider_asks_for_is_part_of_the_answer(provider: KasFake) -> None:
    provider.delay = 7
    assert kas_call.call(listing())["delay"] == 7.0
    provider.delay = 100_000
    assert kas_call.call(listing())["delay"] == kas.MAX_DELAY_S


@pytest.mark.parametrize(
    "body",
    [
        {},
        {"action": "delete_mailaccount", "login": LOGIN, "password": PASSWORD},
        {**listing(), "mail_login": "m0000001"},
        {**listing(), "login": "W0000000"},
        {**listing(), "password": ""},
        {**listing(), "password": "x" * 1025},
        {**listing(), "password": 7},
        setting(mail_login="../m0000001"),
        setting(mail_password="short"),
        setting(mail_password="with space 0123456789"),
        setting(autologin=None),
        setting(autologin="J"),
        setting(forward="eve@example.org"),
        {key: value for key, value in setting().items() if key != "autologin"},
    ],
)
def test_a_body_outside_the_contract_reaches_no_provider(provider: KasFake, body: dict[str, Any]) -> None:
    assert not kas_call.formed(body)
    assert not valid("request", body)
    flow = handled(dict(body))
    assert flow.answers == [({"step": "failed", "code": "upstream_error"}, True)]
    assert flow.confirmed == 0
    assert provider.calls == []


def test_the_contract_and_the_handler_take_the_same_bodies() -> None:
    for body in (listing(), setting(), setting(autologin="Y")):
        assert kas_call.formed(body)
        assert valid("request", body)
    # the organization's request names it in the sealed body; the service takes the field off before the handler
    assert valid("request", {**listing(), "owner": "0192f0c0-0000-7000-8000-000000000001"})


def test_a_request_the_hub_no_longer_serves_changes_nothing_at_the_provider(provider: KasFake) -> None:
    """The hub's word directly before the call: a request of an agent revoked meanwhile ends the flow without a call
    and without an answer."""
    body = setting()
    flow = FlowFake(body, closed="not_found")
    with pytest.raises(RequestClosed):
        asyncio.run(kas_call.kas_call(cast(Flow, flow)))
    assert (flow.confirmed, flow.answers, body) == (1, [], {})
    assert provider.calls == []
    assert provider.passwords == {}


def test_a_hub_without_an_answer_refuses_nobody_and_changes_nothing_at_the_provider(provider: KasFake) -> None:
    """A hub that gives no answer to the question before the call refused nobody: the device sends nothing to the
    provider and answers the failure `upstream_unreachable`, which the sender reads as nothing sent."""
    body = setting()
    flow = handled(body, closed=UNREACHABLE)
    assert (flow.confirmed, body) == (1, {})
    assert flow.answers == [({"step": "failed", "code": "upstream_unreachable"}, True)]
    assert flow.lines == [f"kas_call request_id={FlowFake.id} refused=hub_unanswered"]
    assert provider.calls == []
    assert provider.passwords == {}
    assert "upstream_unreachable" in kas_device.NOT_SENT


def test_the_handler_answers_once_and_logs_no_secret(provider: KasFake) -> None:
    body = setting()
    flow = handled(body)
    assert flow.answers == [({"step": "done", "delay": 0.5}, True)]
    assert flow.confirmed == 1
    assert body == {}
    assert flow.lines == [f"kas_call request_id={FlowFake.id} step=done"]
    listed = handled(listing())
    written = json.dumps([flow.answers, flow.lines, listed.answers, listed.lines])
    assert not any(secret in written for secret in SECRETS)
    assert LOGIN not in json.dumps([flow.lines, listed.lines])
