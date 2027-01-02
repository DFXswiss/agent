"""U-RUN-mailbox-signin: the device request `mailbox.signin` (ADR-4749 section 4, D15; ADR-904 stage S2c) and the
parts of the flow it shares with the agent tool (`agent_runner.mail.signin`).

- phase one answers the provider's page with a state and a PKCE challenge the device made and keeps; phase two takes
  the redirected address from the sender of the root only, compares its state, exchanges the code and answers the
  refresh token with the client and the tool's note;
- an agent with a session's access is answered `forbidden`; a follow-up of another sender is left unanswered; a hub
  that no longer serves the request ends the sign-in before anything is exchanged;
- no secret, code, state, verifier, token or address is in a journal line or an exception.

Against the handler with the flow of `signin_kit`; the token endpoint is the one external part and is stood in for."""

from __future__ import annotations

import asyncio
import base64
import hashlib
from collections.abc import Callable, Coroutine
from typing import Any
from urllib.parse import parse_qs, urlsplit

import pytest

from agent_runner.mail import oauth, requests, signin
from agent_runner.operations.extensions import OperationFailed
from agent_runner.requests.service import RequestClosed
from agent_runner.vaultuse import web

from .signin_kit import OTHER, SCHEMAS, Flow

KIND = "mailbox.signin"
SECRET = "OAUTHCANARY-client-secret"
REFRESH = "REFRESHCANARY-token-0123"
ACCESS = "ACCESSCANARY-token"
GRANT = "GRANTCANARY-code"
NOTE = {"id": "0190f000-0000-7000-8000-0000000000b1"}
CLIENT = {
    "authorize_url": "https://login.example.org/authorize",
    "token_url": "https://login.example.org/token",
    "client_id": "client-1",
    "scope": "imap offline_access",
    "redirect_host": "127.0.0.1",
    "client_secret": SECRET,
    "extra": {"access_type": "offline"},
    "provider": "google",
}
Answer = tuple[int, dict[str, Any]] | Exception


class Endpoint:
    """The provider's token endpoint as `oauth.token_request` reaches it."""

    def __init__(self, answer: Answer) -> None:
        self.answer = answer
        self.calls: list[tuple[Any, dict[str, str]]] = []

    async def __call__(self, target: Any, form: dict[str, str]) -> tuple[int, dict[str, Any]]:
        self.calls.append((target, dict(form)))
        if isinstance(self.answer, Exception):
            raise self.answer
        return self.answer[0], dict(self.answer[1])


@pytest.fixture
def endpoint(monkeypatch: pytest.MonkeyPatch) -> Endpoint:
    found = Endpoint((200, {"refresh_token": REFRESH, "access_token": ACCESS, "token_type": "Bearer"}))
    monkeypatch.setattr(oauth, "token_request", found)
    return found


def root(**client: Any) -> dict[str, Any]:
    body = {"client": {**CLIENT, **client}, "mailbox": dict(NOTE)}
    return body


async def started(flow: Flow) -> tuple[asyncio.Task[None], dict[str, list[str]], str]:
    """The handler after phase one: its task, the query of the page and the redirect of the attempt."""
    task = asyncio.create_task(requests.mailbox_signin(flow))
    page = await flow.answered(1)
    assert page["step"] == "authorize", page
    query = parse_qs(urlsplit(page["url"]).query)
    return task, query, query["redirect_uri"][0]


def secrets_of(query: dict[str, list[str]], endpoint: Endpoint) -> list[str]:
    """Every value of the attempt that no journal line may hold."""
    found = [SECRET, REFRESH, ACCESS, GRANT, query["state"][0], query["code_challenge"][0], query["redirect_uri"][0]]
    found += [form["code_verifier"] for _target, form in endpoint.calls if "code_verifier" in form]
    return found


def run(body: Callable[[], Coroutine[Any, Any, None]]) -> None:
    asyncio.run(body())


def test_the_two_phases_sign_a_mailbox_in_and_the_journal_holds_no_value(endpoint: Endpoint) -> None:
    async def body() -> None:
        flow = Flow(KIND, root())
        assert SCHEMAS.errors("requests/mailbox.signin.request.json", flow.body) == []
        task, query, redirect = await started(flow)
        address = urlsplit(redirect)
        assert (address.scheme, address.hostname, address.path) == ("http", "127.0.0.1", "")
        assert requests.PORTS[0] <= (address.port or 0) <= requests.PORTS[1]
        assert {name: value[0] for name, value in query.items() if name not in ("state", "code_challenge")} == {
            "response_type": "code",
            "client_id": "client-1",
            "redirect_uri": redirect,
            "scope": "imap offline_access",
            "code_challenge_method": "S256",
            "access_type": "offline",
        }
        assert len(query["state"][0]) >= 32
        assert endpoint.calls == []
        assert flow.confirmed == []
        callback = {"callback": f"{redirect}/?code={GRANT}&state={query['state'][0]}&session_state=x"}
        assert SCHEMAS.errors("requests/mailbox.signin.request.json", callback) == []
        follow = flow.follow(callback)
        await task
        ((target, form),) = endpoint.calls
        assert (target.host, target.port, target.path) == ("login.example.org", 443, "/token")
        verifier = form.pop("code_verifier")
        challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).decode().rstrip("=")
        assert challenge == query["code_challenge"][0]
        assert form == {
            "grant_type": "authorization_code",
            "code": GRANT,
            "redirect_uri": redirect,
            "client_id": "client-1",
            "client_secret": SECRET,
        }
        assert flow.answers[1:] == [
            ({"step": "done", "refresh_token": REFRESH, "client": CLIENT, "mailbox": NOTE}, True, follow)
        ]
        assert flow.confirmed == [follow]  # the hub is asked once more, right before the exchange
        journal = flow.journal()
        assert journal.splitlines() == [
            f"runner.mailbox_signin authorize request_id={flow.id}",
            f"runner.mailbox_signin done request_id={flow.id}",
        ]
        for value in (*secrets_of(query, endpoint), verifier):
            assert value not in journal

    run(body)


def test_a_public_client_and_the_redirect_by_name(endpoint: Endpoint) -> None:
    async def body() -> None:
        client = {name: value for name, value in CLIENT.items() if name not in ("client_secret", "extra", "provider")}
        new = {
            "imap_host": "imap.example.org",
            "imap_port": 993,
            "imap_user": "owner@example.org",
            "email": "owner@example.org",
            "name": "work",
        }
        flow = Flow(KIND, {"client": {**client, "redirect_host": "localhost"}, "mailbox": {"new": new}})
        task, query, redirect = await started(flow)
        assert urlsplit(redirect).hostname == "localhost"
        flow.follow({"callback": f"{redirect}?code={GRANT}&state={query['state'][0]}"})
        await task
        assert "client_secret" not in endpoint.calls[0][1]
        assert flow.answers[-1][0]["mailbox"] == {"new": new}

    run(body)


def test_every_attempt_has_a_state_a_verifier_and_a_port_of_its_own(endpoint: Endpoint) -> None:
    async def body() -> None:
        seen: list[tuple[str, str, str]] = []
        for _attempt in range(3):
            flow = Flow(KIND, root(), lifetime=requests.MARGIN_S + 0.01)
            task, query, redirect = await started(flow)
            seen.append((query["state"][0], query["code_challenge"][0], redirect))
            await task
        assert len({state for state, _challenge, _redirect in seen}) == 3
        assert len({challenge for _state, challenge, _redirect in seen}) == 3

    run(body)


WRONG: list[tuple[str, Callable[[str, str], Any], tuple[str, str]]] = [
    ("another state", lambda redirect, state: f"{redirect}/?code={GRANT}&state={state}x", ("code_invalid", "state")),
    ("no state", lambda redirect, _state: f"{redirect}/?code={GRANT}", ("code_invalid", "state")),
    (
        "a state that is no ASCII",
        lambda redirect, _s: f"{redirect}/?code={GRANT}&state=%C3%A4",
        ("code_invalid", "state"),
    ),
    ("denied", lambda redirect, state: f"{redirect}/?error=access_denied&state={state}", ("code_invalid", "denied")),
    ("another port", lambda _r, state: f"http://127.0.0.1:1/?code={GRANT}&state={state}", ("code_invalid", "callback")),
    (
        "another host",
        lambda redirect, state: f"{redirect.replace('127.0.0.1', 'localhost')}/?code={GRANT}&state={state}",
        ("code_invalid", "callback"),
    ),
    (
        "another scheme",
        lambda redirect, state: f"{redirect.replace('http:', 'https:')}/?code={GRANT}&state={state}",
        ("code_invalid", "callback"),
    ),
    ("a path", lambda redirect, state: f"{redirect}/other?code={GRANT}&state={state}", ("code_invalid", "callback")),
    (
        "user information",
        lambda redirect, state: f"{redirect.replace('//', '//u@')}/?code={GRANT}&state={state}",
        ("code_invalid", "callback"),
    ),
    ("no text", lambda _redirect, _state: 5, ("code_invalid", "callback")),
    ("too long", lambda redirect, state: f"{redirect}/?code={'c' * 9000}&state={state}", ("code_invalid", "callback")),
]


@pytest.mark.parametrize(("name", "callback", "expected"), WRONG, ids=[case[0] for case in WRONG])
def test_an_address_that_is_not_this_attempts_redirect_exchanges_nothing(
    endpoint: Endpoint, name: str, callback: Callable[[str, str], Any], expected: tuple[str, str]
) -> None:
    async def body() -> None:
        flow = Flow(KIND, root())
        task, query, redirect = await started(flow)
        follow = flow.follow({"callback": callback(redirect, query["state"][0])})
        await task
        code, reason = expected
        assert flow.answers[1:] == [({"step": "failed", "code": code, "reason": reason}, True, follow)], name
        assert endpoint.calls == []
        journal = flow.journal()
        assert f"runner.mailbox_signin failed reason={reason} request_id={flow.id}" in journal
        for value in secrets_of(query, endpoint):
            assert value not in journal

    run(body)


def test_a_follow_up_with_more_than_the_address_is_refused(endpoint: Endpoint) -> None:
    async def body() -> None:
        flow = Flow(KIND, root())
        task, query, redirect = await started(flow)
        address = f"{redirect}/?code={GRANT}&state={query['state'][0]}"
        follow = flow.follow({"callback": address, "client": CLIENT})
        await task
        assert flow.answers[1:] == [({"step": "failed", "code": "code_invalid", "reason": "callback"}, True, follow)]
        assert endpoint.calls == []

    run(body)


ENDPOINTS: list[tuple[Answer, tuple[str, str]]] = [
    ((400, {"error": "invalid_client", "error_description": SECRET}), ("token_refused", "token_refused")),
    ((200, {}), ("token_invalid", "no_refresh_token")),
    ((200, {"refresh_token": 5}), ("token_invalid", "no_refresh_token")),
    ((200, {"refresh_token": "a b"}), ("token_invalid", "no_refresh_token")),
    (OperationFailed("rights_denied", message=f"private {SECRET}"), ("upstream_error", "address")),
    (OperationFailed("upstream_error", retryable=True, message="unresolved"), ("upstream_unreachable", "unreachable")),
    (OperationFailed("timeout", retryable=True, message="slow"), ("upstream_unreachable", "unreachable")),
]


@pytest.mark.parametrize(
    ("answer", "expected"), ENDPOINTS, ids=[f"{case[1][1]}-{n}" for n, case in enumerate(ENDPOINTS)]
)
def test_a_token_endpoint_that_gives_no_refresh_token_ends_the_sign_in(
    endpoint: Endpoint, answer: Answer, expected: tuple[str, str]
) -> None:
    async def body() -> None:
        endpoint.answer = answer
        flow = Flow(KIND, root())
        task, query, redirect = await started(flow)
        follow = flow.follow({"callback": f"{redirect}/?code={GRANT}&state={query['state'][0]}"})
        await task
        code, reason = expected
        assert flow.answers[1:] == [({"step": "failed", "code": code, "reason": reason}, True, follow)]
        assert len(endpoint.calls) == 1
        journal = flow.journal()
        for value in secrets_of(query, endpoint):
            assert value not in journal

    run(body)


BODIES: list[tuple[str, dict[str, Any]]] = [
    ("no note", {"client": CLIENT}),
    ("a key more", {**root(), "callback": "http://127.0.0.1:1/"}),
    ("a token address without TLS", root(token_url="http://login.example.org/token")),
    ("a page address without TLS", root(authorize_url="http://login.example.org/authorize")),
    ("a page address with a query", root(authorize_url="https://login.example.org/authorize?state=fixed")),
    ("another redirect host", root(redirect_host="example.org")),
    ("a parameter of the flow as extra", root(extra={"state": "fixed"})),
    ("a redirect of the caller as extra", root(extra={"redirect_uri": "https://example.org/"})),
    ("a challenge of the caller as extra", root(extra={"code_challenge": "fixed"})),
    ("an unknown provider", root(provider="other")),
    ("a scope with a leading blank", root(scope=" imap")),
    ("a secret with a blank", root(client_secret="a b")),
    ("an unknown field", root(refresh_token="r")),
    ("a note that is no object", {"client": CLIENT, "mailbox": "work"}),
]


@pytest.mark.parametrize(("name", "request_body"), BODIES, ids=[case[0] for case in BODIES])
def test_a_root_out_of_form_is_answered_before_anything_is_made(
    endpoint: Endpoint, name: str, request_body: dict[str, Any]
) -> None:
    async def body() -> None:
        flow = Flow(KIND, request_body)
        await requests.mailbox_signin(flow)
        assert flow.answers == [({"step": "failed", "code": "upstream_error", "reason": "request"}, True, None)], name
        assert endpoint.calls == []
        assert SECRET not in flow.journal()

    run(body)


def test_an_agent_with_a_sessions_access_is_served_nothing(endpoint: Endpoint) -> None:
    async def body() -> None:
        flow = Flow(KIND, root(), session_agent=True)
        await requests.mailbox_signin(flow)
        assert flow.answers == [({"step": "failed", "code": "forbidden"}, True, None)]
        assert flow.journal() == f"runner.mailbox_signin refused reason=session_agent request_id={flow.id}\n"
        assert endpoint.calls == []

    run(body)


def test_only_the_sender_of_the_root_hands_the_address_in(endpoint: Endpoint) -> None:
    async def body() -> None:
        flow = Flow(KIND, root())
        task, query, redirect = await started(flow)
        address = {"callback": f"{redirect}/?code={GRANT}&state={query['state'][0]}"}
        foreign = flow.follow(dict(address), sender=OTHER)
        wrong = flow.follow({"callback": f"{redirect}/?code=x&state=y"}, sender=OTHER)
        follow = flow.follow(address)
        await task
        assert [to for _body, _final, to in flow.answers] == [None, follow]
        assert flow.answers[-1][0]["step"] == "done"
        journal = flow.journal()
        assert f"follow_ignored follow_id={foreign} request_id={flow.id}" in journal
        assert f"follow_ignored follow_id={wrong} request_id={flow.id}" in journal
        assert len(endpoint.calls) == 1

    run(body)


def test_a_request_the_hub_no_longer_serves_exchanges_nothing(endpoint: Endpoint) -> None:
    """The agent was revoked after phase one (ADR-4880): the hub's answer to `Flow.confirm` ends the sign-in."""

    async def body() -> None:
        flow = Flow(KIND, root())
        task, query, redirect = await started(flow)
        flow.closed = True
        flow.follow({"callback": f"{redirect}/?code={GRANT}&state={query['state'][0]}"})
        with pytest.raises(RequestClosed):
            await task
        assert endpoint.calls == []
        assert len(flow.answers) == 1

    run(body)


def test_no_address_in_time_ends_the_sign_in(endpoint: Endpoint) -> None:
    async def body() -> None:
        flow = Flow(KIND, root(), lifetime=requests.MARGIN_S + 0.05)
        task, _query, _redirect = await started(flow)
        await task
        assert flow.answers[1:] == [({"step": "failed", "code": "timeout", "reason": "timeout"}, True, None)]
        assert endpoint.calls == []

    run(body)


def test_the_token_request_goes_to_a_public_address_only(monkeypatch: pytest.MonkeyPatch) -> None:
    """`oauth.token_request` resolves the host under the rule of the mail operations before anything is sent."""

    async def body() -> None:
        sent: list[Any] = []

        async def post(*args: Any) -> tuple[int, dict[str, Any]]:
            sent.append(args)
            return 200, {}

        monkeypatch.setattr(oauth, "_post", post)
        with pytest.raises(OperationFailed) as refused:
            await oauth.token_request(web.Target("127.0.0.1", 8443, "/token"), {"code": GRANT})
        assert (refused.value.code, sent) == ("rights_denied", [])
        assert GRANT not in str(refused.value)

    run(body)


def test_the_parts_of_the_flow_without_a_network() -> None:
    verifier, challenge = signin.pkce()
    assert 43 <= len(verifier) <= 128
    assert challenge == base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).decode().rstrip("=")
    assert signin.new_state() != signin.new_state()
    redirect = signin.redirect_address("localhost", 50000)
    assert redirect == "http://localhost:50000"
    assert signin.returned_code(f"{redirect}?code=c&state=s", redirect, "s") == "c"
    assert signin.returned_code(f"{redirect}/?state=s&code=c", redirect, "s") == "c"
    for address, reason in (
        ("", "callback"),
        ("http://localhost:50000/?code=c&state=s\n", "callback"),
        ("http://localhost:50000/?code=ä&state=s", "callback"),
        ("http://localhost:x/?code=c&state=s", "callback"),
        ("http://localhost/?code=c&state=s", "callback"),
        ("http://localhost:50000/?state=s", "denied"),
        ("http://localhost:50000/?code=c&state=S", "state"),
    ):
        with pytest.raises(signin.SignInFailed) as failed:
            signin.returned_code(address, redirect, "s")
        assert (failed.value.reason, str(failed.value)) == (reason, reason), address
        assert failed.value.reason in signin.REASONS
    assert "client_secret" not in signin.exchange_form("c", None, "code", redirect, verifier)
    assert signin.refresh_token(200, {"refresh_token": "r"}) == "r"
    for status, answer, reason in (
        (401, {"refresh_token": "r"}, "token_refused"),
        (200, ["r"], "token_refused"),
        (200, {"refresh_token": ""}, "no_refresh_token"),
        (200, {"refresh_token": "ä"}, "no_refresh_token"),
        (200, {"access_token": "a"}, "no_refresh_token"),
    ):
        with pytest.raises(signin.SignInFailed) as failed:
            signin.refresh_token(status, answer)
        assert failed.value.reason == reason
