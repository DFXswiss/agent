"""The gateway routes of the further programs' families (``agent_guest.relay_gateway``, ADR-1027 sections 7 and 9).

A checked request goes to the central model relay (``through_relay``, the relay form of ADR-538 section 3a): with the
session grant as its one credential header, the body unchanged, the answer streamed back. For the second program's
family it goes in the direct form to the provider with the injected key or login token (owner decision of
2026-12-14). Without such a provisioning - none, a plaintext one of another form or another wire - it ends ``503
combination_unavailable`` detail ``relay`` and nothing leaves the VM. A recording ``FORWARD`` shows what the upstream
gets; a local double what goes over the wire.
"""

from __future__ import annotations

import http.client
import io
import json
import sys
import threading
import time
from collections.abc import Callable, Iterator
from dataclasses import replace
from email.message import Message
from functools import partial
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from types import SimpleNamespace
from typing import Any, Self

import pytest

from agent_guest import relay_gateway, responses_usage, routing
from agent_guest.api_routes import model as model_routes
from agent_guest.apisock import ApiSockError, AuthLimited
from agent_guest.gateway import Gateway, append_record, attempted
from agent_guest.gateway_credentials import SUBSCRIPTION_HEADER, Credential, parse_credential
from agent_guest.responses_usage import MAX_ANSWER_BYTES, ResponsesMeter
from agent_guest.routing import Request, Response, json_response
from agent_guest.state import Session
from agent_guest.wires import wire_for
from tests.platform.guest.conftest import SESSION_ID, SESSION_TOKEN

GRANT_TOKEN = "G" * 43
"""The token of the session grant (``relay_grant.TOKEN_RE``) the control process opened."""

OPENAI = "/model/openai/v1/responses"
GOOGLE = "/model/google/v1beta/models/gemini-4-neon:streamGenerateContent?alt=sse"
RESPONSES = {"model": "gpt-6-codex", "store": False, "stream": True, "input": "hi"}


def post(port: int, target: str, body: object, headers: dict[str, str] | None = None) -> tuple[int, bytes]:
    connection = http.client.HTTPConnection("127.0.0.1", port, timeout=30)
    try:
        sent = {"Content-Type": "application/json", **(headers or {"Authorization": f"Bearer {SESSION_TOKEN}"})}
        data = body if isinstance(body, bytes) else json.dumps(body).encode()
        connection.request("POST", target, body=data, headers=sent)
        response = connection.getresponse()
        return response.status, response.read()
    finally:
        connection.close()


def post_full(
    port: int, target: str, body: object, headers: dict[str, str]
) -> tuple[int, list[tuple[str, str]], bytes]:
    """`post` with the answer's headers as the program reads them."""
    connection = http.client.HTTPConnection("127.0.0.1", port, timeout=30)
    try:
        sent = {"Content-Type": "application/json", **headers}
        connection.request("POST", target, body=json.dumps(body).encode(), headers=sent)
        response = connection.getresponse()
        return response.status, response.getheaders(), response.read()
    finally:
        connection.close()


def error(raw: bytes) -> dict[str, Any]:
    found: dict[str, Any] = json.loads(raw)["error"]
    return found


@pytest.fixture
def recorded(monkeypatch: pytest.MonkeyPatch) -> list[tuple[Any, ...]]:
    calls: list[tuple[Any, ...]] = []

    def record(call: relay_gateway.RelayCall) -> Response:
        calls.append(
            (
                call.session_id,
                call.wire.name,
                call.checked.model,
                sorted(call.checked.forwarded_query),
                call.path,
                call.raw,
            )
        )
        return json_response({"relayed": True})

    monkeypatch.setattr(relay_gateway, "FORWARD", [record])
    return calls


class Relayed:
    """A local double of the central model relay: records each request, answers a streamed body."""

    def __init__(self) -> None:
        self.seen: list[tuple[str, dict[str, str], bytes]] = []
        self.raw: list[list[tuple[str, str]]] = []
        """Every header line of each request, also a name sent twice."""
        self.answer = b'data: {"type":"response.completed"}\n\n'
        self.status = 200
        self.content_type: str | None = "text/event-stream"
        """The answer's ``Content-Type``; None: it names none."""
        self.served_by: str | None = None
        """The subscription record the answer names (``SUBSCRIPTION_HEADER``)."""
        self.broken: bytes | None = None
        """Set: the double reads the request, writes these bytes (none, or no HTTP status line) and closes the
        connection without an HTTP answer - the connect succeeded, the request breaks after it."""
        owner = self

        class Handler(BaseHTTPRequestHandler):
            def do_POST(self) -> None:
                body = self.rfile.read(int(self.headers["Content-Length"]))
                owner.seen.append((self.path, {name.lower(): value for name, value in self.headers.items()}, body))
                owner.raw.append([(name.lower(), value) for name, value in self.headers.items()])
                if owner.broken is not None:
                    self.wfile.write(owner.broken)
                    self.close_connection = True
                    return
                answer = owner.answer
                self.send_response(owner.status)
                if owner.content_type is not None:
                    self.send_header("Content-Type", owner.content_type)
                self.send_header("Content-Length", str(len(answer)))
                self.send_header("x-request-id", "req_1")
                if owner.served_by is not None:
                    self.send_header(SUBSCRIPTION_HEADER, owner.served_by)
                self.end_headers()
                self.wfile.write(answer)

            def log_message(self, format: str, *args: Any) -> None:
                del format, args

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.port = self.server.server_address[1]
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def close(self) -> None:
        self.server.shutdown()
        self.server.server_close()


@pytest.fixture
def relayed() -> Iterator[Relayed]:
    found = Relayed()
    yield found
    found.close()


def provisioning(port: int, wire: str, *, relay: bool = True) -> Credential:
    """The provisioning the control process hands the gateway: the relay form (``relay_grant.credential_body``), or a
    plaintext one with a provider key (which the credential route refuses for these families; it never gets here)."""
    body: dict[str, Any] = {
        "upstream_base_url": f"http://127.0.0.1:{port}/relay/v1/{wire}",
        "auth_header": "authorization",
        "auth_value": f"Bearer {GRANT_TOKEN}",
        "extra_headers": [],
        "access": "api_key",
        "models_allowed": [
            {"model_id": "gpt-6-codex", "context_window": 400000},
            {"model_id": "gemini-4-neon", "context_window": 1000000},
        ],
    }
    if relay:
        body["relay"] = True
    else:
        body["auth_header"], body["auth_value"] = "x-api-key", "sk-provider-key"
    return parse_credential(body)


class Slots:
    """The VM's model-request slots of the fake gateway: how many are free, how often one was taken and given back."""

    def __init__(self, free: int = 4) -> None:
        self.free = free
        self.taken = 0
        self.given = 0

    def slot(self) -> Any:
        slots = self

        class Slot:
            held = False

            def take(self) -> bool:
                if slots.free <= 0:
                    return False
                slots.free -= 1
                slots.taken += 1
                self.held = True
                return True

            def give_back(self) -> None:
                if self.held:
                    slots.free += 1
                    slots.given += 1
                    self.held = False

        return Slot()


class Provisioned:
    """The API process's gateway as ``through_relay`` uses it: the session's current provisioning, its model-request
    slots, its turn check and its journal."""

    def __init__(self, credential: Credential | None, observed: float = 0.0) -> None:
        self.credential = credential
        self.observed = observed
        self.asked: list[str] = []
        self.slots = Slots()
        self.confirmed = True
        self.compacting = False
        self.journaled: list[tuple[str, dict[str, Any], str]] = []
        self.control: Any = None
        """The control process of the last request, which takes the records of answered requests."""

    def provisioned(self, session_id: str) -> tuple[Credential, float] | None:
        self.asked.append(session_id)
        return None if self.credential is None else (self.credential, self.observed)

    def model_slot(self) -> Any:
        return self.slots.slot()

    def turn(self, session_id: str) -> tuple[bool, bool]:
        return self.confirmed, self.compacting

    def journal(self, kind: str, body: dict[str, Any], session_id: str) -> int | None:
        self.journaled.append((kind, body, session_id))
        return len(self.journaled)

    def journal_usage(self, session_id: str, body: dict[str, Any], *, answers: Callable[[], bool]) -> int | None:
        del answers
        return append_record(self.control, "usage", body, session_id)

    def overflowed(self, session_id: str) -> None:
        append_record(self.control, "guest.error", {"code": "context_overflow"}, session_id)


def gateway(monkeypatch: pytest.MonkeyPatch, credential: Credential | None) -> Provisioned:
    found = Provisioned(credential)

    def gateway_for(control: Any, _table: str = "") -> Provisioned:
        found.control = control
        return found

    monkeypatch.setattr(relay_gateway, "gateway_for", gateway_for)
    return found


def test_a_request_goes_to_the_relay_with_the_grant_only(
    api_port: int, session: Session, relayed: Relayed, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Responses wire: path ``<relay>/<wire>/v1/responses``, the grant as the one credential header, the session token
    never forwarded, the body unchanged, the relay's answer streamed back."""
    asked = gateway(monkeypatch, provisioning(relayed.port, "openai-responses"))
    status, raw = post(
        api_port, OPENAI, RESPONSES, {"Authorization": f"Bearer {SESSION_TOKEN}", "x-api-key": SESSION_TOKEN}
    )
    assert (status, raw) == (200, b'data: {"type":"response.completed"}\n\n')
    assert asked.asked == [SESSION_ID]
    [(path, headers, body)] = relayed.seen
    assert path == "/relay/v1/openai-responses/v1/responses"
    assert headers["authorization"] == f"Bearer {GRANT_TOKEN}"
    assert "x-api-key" not in headers
    assert all(SESSION_TOKEN not in value for value in headers.values())
    assert headers["accept-encoding"] == "identity"
    assert body == json.dumps(RESPONSES).encode()


def test_the_gemini_wire_forwards_only_alt_and_never_its_key_header(
    api_port: int, session: Session, relayed: Relayed, monkeypatch: pytest.MonkeyPatch
) -> None:
    gateway(monkeypatch, provisioning(relayed.port, "gemini"))
    target = GOOGLE + "&key=leak"
    status, _ = post(api_port, target, {"contents": []}, {"x-goog-api-key": SESSION_TOKEN})
    assert status == 200
    [(path, headers, body)] = relayed.seen
    assert path == "/relay/v1/gemini/v1beta/models/gemini-4-neon:streamGenerateContent?alt=sse"
    assert "x-goog-api-key" not in headers
    assert headers["authorization"] == f"Bearer {GRANT_TOKEN}"
    assert body == b'{"contents": []}'


@pytest.mark.parametrize("credential", ["none", "plaintext"])
def test_without_a_relay_provisioning_both_routes_are_combination_unavailable_relay(
    api_port: int, session: Session, relayed: Relayed, monkeypatch: pytest.MonkeyPatch, credential: str
) -> None:
    """No provisioning, or one that is not the relay form: nothing leaves the VM - there is no other upstream. The
    second program's request is journaled as the gateway's own refusal, as the first program's is."""
    held = None if credential == "none" else provisioning(relayed.port, "openai-responses", relay=False)
    found = gateway(monkeypatch, held)
    for target, body in ((OPENAI, RESPONSES), (GOOGLE, {"contents": []})):
        status, raw = post(api_port, target, body)
        assert status == 503
        assert error(raw)["code"] == "combination_unavailable"
        assert error(raw)["detail"] == "relay"
    assert relayed.seen == []
    [(kind, usage, sid)] = found.journaled  # the relay-only program's is not (known gap, issue #1398)
    assert (kind, sid, usage["status"], usage["gateway_refusal"]) == ("usage", SESSION_ID, 503, True)
    assert (usage["model"], usage["context_window_tokens"]) == (RESPONSES["model"], 0)
    assert "subscription_id" not in usage


def test_a_model_outside_the_provisioning_never_reaches_the_relay(
    api_port: int, session: Session, relayed: Relayed, monkeypatch: pytest.MonkeyPatch
) -> None:
    found = gateway(monkeypatch, provisioning(relayed.port, "openai-responses"))
    status, raw = post(api_port, OPENAI, {**RESPONSES, "model": "gpt-other"})
    assert (status, error(raw)["code"]) == (400, "model_not_allowed")
    assert relayed.seen == []
    # the second program's relay form journals the gateway's own refusal, as its direct form and as the first
    # program's gateway in both forms (ADR-538 section 3a, steps 5 and 7)
    [(kind, usage, sid)] = found.journaled
    assert (kind, sid, usage["model"], usage["status"], usage["gateway_refusal"]) == (
        "usage",
        SESSION_ID,
        "gpt-other",
        400,
        True,
    )
    # the relay form of the relay-only program journals nothing: the known gap of issue #1398, pinned until fixed
    only = gateway(monkeypatch, provisioning(relayed.port, "gemini"))
    target = "/model/google/v1beta/models/gemini-other:streamGenerateContent?alt=sse"
    status, raw = post(api_port, target, {"contents": []}, {"x-goog-api-key": SESSION_TOKEN})
    assert (status, error(raw)["code"]) == (400, "model_not_allowed")
    assert relayed.seen == []
    assert only.journaled == []


def test_an_unreachable_relay_is_unavailable(api_port: int, session: Session, monkeypatch: pytest.MonkeyPatch) -> None:
    gone = Relayed()
    port = gone.port
    gone.close()
    found = gateway(monkeypatch, provisioning(port, "openai-responses"))
    status, raw = post(api_port, OPENAI, RESPONSES)
    assert (status, error(raw)["code"]) == (502, "unavailable")
    assert error(raw)["message"] == "The central model relay could not be reached."
    # the second program's relay form: the gateway's own answer, journaled, its slot given back
    [(kind, usage, sid)] = found.journaled
    assert (kind, sid, usage["status"], usage["gateway_refusal"]) == ("usage", SESSION_ID, 502, True)
    assert (found.slots.taken, found.slots.given, found.slots.free) == (1, 1, 4)
    # the relay-only program's relay form journals nothing and takes no slot (known gap, issue #1398)
    only = gateway(monkeypatch, provisioning(port, "gemini"))
    status, raw = post(api_port, GOOGLE, {"contents": []}, {"x-goog-api-key": SESSION_TOKEN})
    assert (status, error(raw)["code"]) == (502, "unavailable")
    assert only.journaled == []
    assert only.slots.taken == 0


def test_the_gateway_forwards_through_the_relay() -> None:
    assert [relay_gateway.through_relay] == relay_gateway.FORWARD


def test_a_checked_request_is_handed_to_the_relay_upstream_only(
    api_port: int, session: Session, recorded: list[tuple[Any, ...]]
) -> None:
    assert post(api_port, OPENAI, RESPONSES) == (200, b'{"relayed":true}')
    status, _ = post(api_port, GOOGLE, {"contents": []}, {"x-goog-api-key": SESSION_TOKEN})
    assert status == 200
    assert recorded == [
        (SESSION_ID, "openai-responses", "gpt-6-codex", [], "/v1/responses", json.dumps(RESPONSES).encode()),
        (
            SESSION_ID,
            "gemini",
            "gemini-4-neon",
            ["alt"],
            "/v1beta/models/gemini-4-neon:streamGenerateContent",
            b'{"contents": []}',
        ),
    ]


@pytest.mark.parametrize(
    ("target", "body", "status", "code"),
    [
        (OPENAI, {**RESPONSES, "store": True}, 400, "request_invalid"),
        (OPENAI, b"not json", 400, "request_invalid"),
        ("/model/google/v1beta/models/gemini-4-neon:deleteEverything", {}, 404, "not_found"),
    ],
)
def test_requests_outside_the_wire_never_reach_the_relay(
    *,
    api_port: int,
    session: Session,
    recorded: list[tuple[Any, ...]],
    target: str,
    body: object,
    status: int,
    code: str,
) -> None:
    answer, raw = post(api_port, target, body)
    assert (answer, error(raw)["code"]) == (status, code)
    assert recorded == []


@pytest.mark.parametrize(
    "headers",
    [
        {"X-None": "1"},
        {"Authorization": "Bearer wrong-token-0123456789abcdef"},
        {"Authorization": "Basic abc"},
        {"Authorization": f"Bearer {SESSION_TOKEN}", "x-goog-api-key": "other-token-0123456789abcd"},
    ],
)
def test_without_the_session_token_the_answer_is_unauthorized(
    api_port: int, session: Session, recorded: list[tuple[Any, ...]], headers: dict[str, str]
) -> None:
    status, raw = post(api_port, GOOGLE, {"contents": []}, headers)
    assert (status, error(raw)["code"]) == (401, "unauthorized")
    assert recorded == []


def test_the_session_token_takes_exactly_one_distinct_value() -> None:
    def headers(*pairs: tuple[str, str]) -> Any:
        message = http.client.HTTPMessage()
        for name, value in pairs:
            message[name] = value
        return message

    google, openai = wire_for("google"), wire_for("openai")
    assert relay_gateway.session_token(headers(("Authorization", "Bearer a"), ("x-api-key", "a")), openai) == "a"
    assert relay_gateway.session_token(headers(("x-goog-api-key", "b")), google) == "b"
    assert relay_gateway.session_token(headers(("x-goog-api-key", "b")), openai) is None
    assert relay_gateway.session_token(headers(("x-api-key", "a"), ("x-api-key", "a")), openai) is None
    assert (
        relay_gateway.session_token(headers(("Authorization", "Bearer a"), ("Authorization", "Bearer a")), openai)
        is None
    )
    assert relay_gateway.session_token(headers(("Authorization", "Bearer  ")), openai) is None
    assert relay_gateway.session_token(headers(("x-api-key", " ")), openai) is None


class Control:
    def resolve_session(self, token: object, uid: object) -> object:
        raise AuthLimited(7)


def test_a_rate_limited_uid_is_refused() -> None:
    message = http.client.HTTPMessage()
    message["Authorization"] = "Bearer x"
    answer = relay_gateway.forward(Control(), "", Request("POST", OPENAI, {}, message), "openai", "/v1/responses")  # type: ignore[arg-type]
    assert (answer.status, json.loads(answer.body)["error"]["code"]) == (429, "rate_limited")  # type: ignore[arg-type]


# --- the direct form of the second program (owner decision of 2026-12-14) ----------------------------------------

PROGRAM_KEY = "sk-test-not-a-real-program-key"
ACCESS_TOKEN = "test-not-a-real-access-token"
ACCOUNT = "test-account-1"


def direct(port: int, access: str) -> Credential:
    """The direct form the runner provisions for the family (``agent_runner.model.provision.owner_credential``)."""
    secret = PROGRAM_KEY if access == "api_key" else ACCESS_TOKEN
    extra = [] if access == "api_key" else [{"name": "chatgpt-account-id", "value": ACCOUNT}]
    return parse_credential(
        {
            "upstream_base_url": f"http://127.0.0.1:{port}/provider",
            "auth_header": "authorization",
            "auth_value": f"Bearer {secret}",
            "extra_headers": extra,
            "wire": "openai-responses",
            "access": access,
            "models_allowed": [{"model_id": "gpt-6-codex", "context_window": 400000}],
        }
    )


SENT = {
    "Authorization": f"Bearer {SESSION_TOKEN}",
    "x-api-key": SESSION_TOKEN,
    "chatgpt-account-id": "forged-by-the-program",
    "anthropic-beta": "oauth-2025-04-20",
    "originator": "codex_cli_rs",
}
"""What the program may send: its session token twice, a forged account, a beta of the other family, its own header."""


@pytest.mark.parametrize(
    ("access", "path", "secret"),
    [("api_key", "/provider/v1/responses", PROGRAM_KEY), ("subscription", "/provider/responses", ACCESS_TOKEN)],
)
def test_the_direct_form_injects_the_owners_secret_on_the_programs_route(
    *,
    api_port: int,
    session: Session,
    relayed: Relayed,
    monkeypatch: pytest.MonkeyPatch,
    access: str,
    path: str,
    secret: str,
) -> None:
    """The gateway injects the key or the login's token (and the login's account) and drops the session token: the
    program's process sends only its session token, the secret exists only in the gateway (module docstring of
    ``relay_gateway``, step 3). The subscription goes to the backend's ``/responses`` (pinned program, tag
    ``rust-v0.166.0``, ``codex-rs/codex-api/src/endpoint/responses.rs`` line 67)."""
    gateway(monkeypatch, direct(relayed.port, access))
    status, raw = post(api_port, OPENAI, RESPONSES, SENT)
    assert (status, raw) == (200, b'data: {"type":"response.completed"}\n\n')
    [(seen_path, headers, body)] = relayed.seen
    assert seen_path == path
    assert headers["authorization"] == f"Bearer {secret}"
    assert "x-api-key" not in headers
    assert all(SESSION_TOKEN not in value for value in headers.values())
    assert "anthropic-beta" not in headers  # the first program's beta never goes to this family
    assert headers["originator"] == "codex_cli_rs"  # the program's own end-to-end headers pass
    assert headers["accept-encoding"] == "identity"
    assert body == json.dumps(RESPONSES).encode()
    if access == "subscription":
        # the login's account, never the program's: exactly one such header line reaches the provider
        assert [value for name, value in relayed.raw[-1] if name == "chatgpt-account-id"] == [ACCOUNT]


def test_the_secret_never_reaches_the_program(
    api_port: int, session: Session, relayed: Relayed, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The answer the program reads carries neither the key nor the token: the gateway streams the provider's body and
    end-to-end headers only, and its own error answers name no credential."""
    for access, secret in (("api_key", PROGRAM_KEY), ("subscription", ACCESS_TOKEN)):
        gateway(monkeypatch, direct(relayed.port, access))
        for body in (RESPONSES, {**RESPONSES, "model": "gpt-other"}):
            status, headers, raw = post_full(api_port, OPENAI, body, SENT)
            assert status in (200, 400)
            seen = raw + json.dumps(headers).encode()  # the status line aside, everything the program reads
            assert secret.encode() not in seen
            assert ACCOUNT.encode() not in seen
    gone = Relayed()
    port = gone.port
    gone.close()
    gateway(monkeypatch, direct(port, "subscription"))
    status, raw = post(api_port, OPENAI, RESPONSES, SENT)
    assert (status, error(raw)["code"]) == (502, "unavailable")
    assert ACCESS_TOKEN.encode() not in raw


USAGE = {
    "input_tokens": 120,
    "input_tokens_details": {"cached_tokens": 20},
    "output_tokens": 30,
    "output_tokens_details": {"reasoning_tokens": 7},
}


def usage_records(context: Any) -> list[tuple[str | None, dict[str, Any]]]:
    deadline = time.monotonic() + 10
    while time.monotonic() < deadline:
        records, _ = context.journal.read(0, 1000)
        found = [(record["session_id"], record["body"]) for record in records if record["kind"] == "usage"]
        if found:
            return found
        time.sleep(0.02)
    return []


def test_the_direct_form_journals_the_usage_of_each_request(
    api_port: int, session: Session, context: Any, relayed: Relayed, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Parity with the first program's direct path (``gateway.Gateway._usage``): one ``usage`` record per forwarded
    request, with the tokens the Responses answer names - cached input apart, reasoning as thinking."""
    relayed.answer = (
        b'data: {"type":"response.created"}\n\n'
        + b"data: "
        + json.dumps({"type": "response.completed", "response": {"usage": USAGE}}).encode()
        + b"\n\n"
    )
    gateway(monkeypatch, direct(relayed.port, "subscription"))
    status, raw = post(api_port, OPENAI, RESPONSES, SENT)
    assert status == 200
    assert raw == relayed.answer
    [(sid, body)] = usage_records(context)
    assert sid == SESSION_ID
    assert {name: body[name] for name in ("model", "input_tokens", "cache_read_tokens", "output_tokens")} == {
        "model": "gpt-6-codex",
        "input_tokens": 100,
        "cache_read_tokens": 20,
        "output_tokens": 30,
    }
    assert (body["thinking_tokens"], body["cache_write_tokens"], body["status"]) == (7, 0, 200)
    assert (body["context_window_tokens"], body["response_bytes"]) == (400000, len(relayed.answer))
    assert body["request_bytes"] == len(json.dumps(RESPONSES).encode())
    assert ACCESS_TOKEN not in json.dumps(body)
    assert ACCOUNT not in json.dumps(body)


def test_the_relay_form_of_the_second_program_journals_the_usage_of_each_request(
    api_port: int, session: Session, context: Any, relayed: Relayed, monkeypatch: pytest.MonkeyPatch
) -> None:
    """ADR-538 section 3a step 7: the usage of a request for billing stays the guest's usage record, in the relay form
    as in the direct form and as the first program's gateway journals it in both forms. The relay reports only what
    the provider answered about the access (`access_observation`, `quota`), never tokens, so nothing counts twice."""
    relayed.answer = (
        b'data: {"type":"response.created"}\n\n'
        + b"data: "
        + json.dumps({"type": "response.completed", "response": {"usage": USAGE}}).encode()
        + b"\n\n"
    )
    found = gateway(monkeypatch, provisioning(relayed.port, "openai-responses"))
    status, raw = post(api_port, OPENAI, RESPONSES)
    assert (status, raw) == (200, relayed.answer)
    [(sid, body)] = usage_records(context)
    assert sid == SESSION_ID
    assert {name: body[name] for name in ("model", "input_tokens", "cache_read_tokens", "output_tokens")} == {
        "model": "gpt-6-codex",
        "input_tokens": 100,
        "cache_read_tokens": 20,
        "output_tokens": 30,
    }
    assert (body["thinking_tokens"], body["status"], body["context_window_tokens"]) == (7, 200, 400000)
    assert "gateway_refusal" not in body  # the relay's answer, not the gateway's own
    assert GRANT_TOKEN not in json.dumps(body)
    deadline = time.monotonic() + 5  # the handler closes a streamed answer just after the client read it
    while found.slots.given < 1 and time.monotonic() < deadline:
        time.sleep(0.01)
    assert (found.slots.taken, found.slots.given, found.slots.free) == (1, 1, 4)  # the slot was taken and came back


@pytest.mark.parametrize("form", ["direct", "relay"])
@pytest.mark.parametrize("named", [None, "text/event-stream; charset=utf-8", "application/json"])
def test_the_usage_is_read_whatever_content_type_the_answer_names(
    *,
    api_port: int,
    session: Session,
    context: Any,
    relayed: Relayed,
    monkeypatch: pytest.MonkeyPatch,
    form: str,
    named: str | None,
) -> None:
    """A stream that names no ``Content-Type`` (inferred of the provider's endpoint for a subscription login) or a wrong
    one: the tokens count all the same, and the program is told the form it asked for when none was named."""
    relayed.content_type = named
    relayed.answer = (
        b"event: response.completed\ndata: "
        + json.dumps({"type": "response.completed", "response": {"usage": USAGE}}).encode()
        + b"\n\n"
    )
    direct_form = form == "direct"
    gateway(
        monkeypatch,
        direct(relayed.port, "subscription") if direct_form else provisioning(relayed.port, "openai-responses"),
    )
    status, headers, raw = post_full(api_port, OPENAI, RESPONSES, SENT)
    assert (status, raw) == (200, relayed.answer)
    assert {name.lower(): value for name, value in headers}["content-type"] == (named or "text/event-stream")
    [(_sid, body)] = usage_records(context)
    assert (body["input_tokens"], body["cache_read_tokens"], body["output_tokens"]) == (100, 20, 30)


def test_a_refusal_without_a_content_type_is_read_as_json(
    api_port: int, session: Session, context: Any, relayed: Relayed, monkeypatch: pytest.MonkeyPatch
) -> None:
    relayed.status, relayed.content_type = 403, None
    relayed.answer = json.dumps({"error": {"message": "This model is not available for your plan."}}).encode()
    gateway(monkeypatch, direct(relayed.port, "subscription"))
    status, headers, _raw = post_full(api_port, OPENAI, RESPONSES, SENT)
    assert status == 403
    assert {name.lower(): value for name, value in headers}["content-type"] == "application/json"
    [(_sid, body)] = usage_records(context)
    assert (body["status"], body["refusal"], body["input_tokens"]) == (403, "model_not_in_plan", 0)


SERVED_A = "01a269d0-0000-7000-8000-0000000000a1"
SERVED_B = "01a269d0-0000-7000-8000-0000000000b2"
ABSENT = "absent"


@pytest.mark.parametrize(
    ("form", "own", "named", "expected"),
    [
        ("direct", SERVED_A, None, SERVED_A),
        ("direct", SERVED_A, SERVED_B, SERVED_A),  # a provider names no record of ours
        ("direct", None, SERVED_B, None),  # an access without a record
        ("direct", ABSENT, SERVED_B, ABSENT),  # an older runner, or one that does not know the record
        ("relay", ABSENT, SERVED_B, SERVED_B),  # the relay follows the session's order under one grant
        ("relay", ABSENT, "none", None),  # the relay says that the access has none
        ("relay", ABSENT, None, ABSENT),  # an older relay
        ("relay", ABSENT, "sub-1", ABSENT),
    ],
)
def test_the_usage_names_the_subscription_that_served_the_request(
    *,
    api_port: int,
    session: Session,
    context: Any,
    relayed: Relayed,
    monkeypatch: pytest.MonkeyPatch,
    form: str,
    own: str | None,
    named: str | None,
    expected: str | None,
) -> None:
    """The direct form names the record of its provisioning, the relay form the one the relay's answer names; the
    header is the platform's own and never reaches the program."""
    relayed.served_by = named
    if form == "direct":
        known = own != ABSENT
        credential = replace(
            direct(relayed.port, "subscription"), subscription_id=own if known else None, names_subscription=known
        )
    else:
        credential = provisioning(relayed.port, "openai-responses")
    gateway(monkeypatch, credential)
    status, headers, _raw = post_full(api_port, OPENAI, RESPONSES, SENT)
    assert status == 200
    assert SUBSCRIPTION_HEADER not in {name.lower() for name, _value in headers}
    [(_sid, body)] = usage_records(context)
    assert body.get("subscription_id", ABSENT) == expected


def test_the_relay_form_of_the_relay_only_program_journals_no_usage_known_gap(
    api_port: int, session: Session, context: Any, relayed: Relayed, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Pins today's behaviour, the known gap of issue #1398 (no rule: ADR-538 section 3a steps 5 and 7 require the
    checks and the usage record); the fix of that issue changes this test."""
    found = gateway(monkeypatch, provisioning(relayed.port, "gemini"))
    assert post(api_port, GOOGLE, {"contents": []}, {"x-goog-api-key": SESSION_TOKEN})[0] == 200
    time.sleep(0.2)
    records, _ = context.journal.read(0, 1000)
    assert [record for record in records if record["kind"] == "usage"] == []
    assert found.slots.taken == 0


def test_the_relay_form_of_the_second_program_forwards_an_acting_request_only_in_a_confirmed_turn(
    api_port: int, session: Session, relayed: Relayed, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The turn gate of the first program's gateway in the relay form too (ADR-538 section 3a step 5): outside a
    confirmed turn a request that can make the agent act never reaches the relay; it is refused, journaled
    `turn_unconfirmed` and as the gateway's own `usage`, and its slot comes back."""
    found = gateway(monkeypatch, provisioning(relayed.port, "openai-responses"))
    found.confirmed = False
    status, raw = post(api_port, OPENAI, ACTING)
    assert (status, error(raw)["code"]) == (403, "turn_unconfirmed")
    assert relayed.seen == []
    assert found.journaled[0][:2] == ("guest.error", {"code": "turn_unconfirmed"})
    assert found.journaled[1][0] == "usage"
    assert (found.journaled[1][1]["status"], found.journaled[1][1]["gateway_refusal"]) == (403, True)
    assert len(found.journaled) == 2
    assert (found.slots.taken, found.slots.given, found.slots.free) == (1, 1, 4)
    found.confirmed = True
    assert post(api_port, OPENAI, ACTING)[0] == 200
    assert len(relayed.seen) == 1


def test_the_relay_form_of_the_second_program_takes_a_model_request_slot(
    api_port: int, session: Session, relayed: Relayed, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The VM's model-request slots of the first program's gateway bound the relay form too: none free, nothing goes
    to the relay (`529 overloaded`)."""
    found = gateway(monkeypatch, provisioning(relayed.port, "openai-responses"))
    found.slots.free = 0
    status, raw = post(api_port, OPENAI, RESPONSES)
    assert (status, error(raw)["code"]) == (529, "overloaded")
    assert relayed.seen == []
    assert found.slots.taken == 0


def test_the_relay_form_of_the_second_program_refuses_a_spent_budget(
    api_port: int, session: Session, relayed: Relayed, monkeypatch: pytest.MonkeyPatch
) -> None:
    body = {
        "upstream_base_url": f"http://127.0.0.1:{relayed.port}/relay/v1/openai-responses",
        "auth_header": "authorization",
        "auth_value": f"Bearer {GRANT_TOKEN}",
        "extra_headers": [],
        "relay": True,
        "access": "api_key",
        "models_allowed": [{"model_id": "gpt-6-codex", "context_window": 400000}],
        "budget": {"usd_per_day": 1.0, "spent_usd": 0.5},
    }
    found = gateway(monkeypatch, parse_credential(body))
    found.observed = 0.5
    status, raw = post(api_port, OPENAI, RESPONSES)
    assert (status, error(raw)["code"]) == (429, "budget_exceeded")
    assert relayed.seen == []
    [(kind, usage, sid)] = found.journaled
    assert (kind, sid, usage["status"], usage["gateway_refusal"]) == ("usage", SESSION_ID, 429, True)
    assert found.slots.free == 4


def test_the_meter_of_a_responses_answer() -> None:
    stream = ResponsesMeter(status=200)
    data = json.dumps({"type": "response.incomplete", "response": {"usage": USAGE}}).encode()
    # white space first, split anywhere, lines ending in \r\n, no final newline
    for chunk in (b"\r\n", b" \n", b"event: x\r\ndata: {bad\r\n\r\n", b"data: " + data[:10], data[10:]):
        stream.feed(chunk)
    stream.finish()
    assert stream.tokens() == {
        "input_tokens": 100,
        "output_tokens": 30,
        "cache_read_tokens": 20,
        "cache_write_tokens": 0,
        "thinking_tokens": 7,
    }
    plain = ResponsesMeter(status=200)
    plain.feed(json.dumps({"usage": {"input_tokens": 5, "output_tokens": True}}).encode())
    plain.finish()
    assert plain.tokens()["input_tokens"] == 5
    assert plain.tokens()["output_tokens"] == 0
    refused = ResponsesMeter(status=403)
    refused.feed(json.dumps({"error": {"message": "This model is not available for your plan."}}).encode())
    refused.finish()
    assert refused.refusal == "model_not_in_plan"
    big = ResponsesMeter(status=200)
    big.feed(b"{" + b"x" * MAX_ANSWER_BYTES)
    big.feed(b"more")  # a JSON answer too large to read is only counted from then on
    big.finish()
    assert (big.size, big.unread, big.usage) == (MAX_ANSWER_BYTES + 5, True, None)
    nothing = ResponsesMeter(status=200)
    nothing.finish()
    assert nothing.tokens()["input_tokens"] == 0
    long = ResponsesMeter(status=200)
    long.feed(b"data: " + b"x" * MAX_ANSWER_BYTES)  # a line too long to read, no line end yet
    assert long.unread
    long.feed(b"its rest\n\ndata: " + data + b"\n\n")  # only that line is lost, as in the first program's meter
    long.finish()
    assert long.tokens()["input_tokens"] == 100
    whole = ResponsesMeter(status=200)  # the event that ends the answer carries all of it: above 1 MiB it is read
    output = [{"type": "message", "text": "x" * (1024 * 1024)}]
    ended = {"type": "response.completed", "response": {"output": output, "usage": USAGE}}
    whole.feed(b"data: " + json.dumps(ended).encode() + b"\n\n")
    whole.finish()
    assert (whole.unread, whole.tokens()["output_tokens"]) == (False, 30)
    # no JSON object, or one that broke off, names no usage
    for raw in (b"not json", b"[1, 2]", b'{"usage": {"input_tokens": 5'):
        odd = ResponsesMeter(status=500)
        odd.feed(raw)
        odd.finish()
        assert (odd.usage, odd.refusal) == (None, None)


MARK = b"\xef\xbb\xbf"
"""A UTF-8 byte order mark."""
ENDED = json.dumps({"type": "response.completed", "response": {"usage": USAGE}}).encode()
SPREAD = json.dumps(json.loads(ENDED), indent=1).encode().split(b"\n")
"""The same event as the lines of a readable JSON text."""
READ = {"input_tokens": 100, "output_tokens": 30, "cache_read_tokens": 20, "cache_write_tokens": 0}
NONE_READ = dict.fromkeys(READ, 0)


class Pieces:
    """The connection to an upstream and its answer in one, whose body arrives in exactly these pieces."""

    def __init__(self, pieces: list[bytes], status: int, named: dict[str, str]) -> None:
        self.pieces = [piece for piece in pieces if piece]
        self.status = status
        self.named = named

    def putrequest(self, *_args: Any, **_options: Any) -> None:
        return None

    putheader = endheaders = close = putrequest

    def getresponse(self) -> Pieces:
        return self

    def getheader(self, name: str) -> str | None:
        return self.named.get(name)

    def getheaders(self) -> list[tuple[str, str]]:
        return list(self.named.items())

    def read1(self, _size: int) -> bytes:
        return self.pieces.pop(0) if self.pieces else b""


class Through:
    """Sends answers through the gateway in one form (`direct`, `relay`)."""

    def __init__(self, monkeypatch: pytest.MonkeyPatch, form: str) -> None:
        direct_form = form == "direct"
        self.found = gateway(
            monkeypatch, direct(9, "subscription") if direct_form else provisioning(9, "openai-responses")
        )
        self.upstream: Pieces | None = None
        self.records: list[dict[str, Any]] = []
        self.fails: Exception | None = None
        """What the journal raises."""
        monkeypatch.setattr(relay_gateway, "_connect", lambda _credential: self.upstream)

    def append(self, _kind: str, body: dict[str, Any], _session_id: str) -> int:
        if self.fails is not None:
            raise self.fails
        self.records.append(body)
        return len(self.records)

    def send(self, pieces: list[bytes], status: int = 200, named: dict[str, str] | None = None) -> bytes:
        """What the program receives of the answer; the slot came back."""
        self.upstream = Pieces(pieces, status, named or {})
        raw = json.dumps(RESPONSES).encode()
        wire = wire_for("openai")
        request: Any = SimpleNamespace(headers=Message(), query={})
        control: Any = self
        path = "/v1/responses"
        call = relay_gateway.RelayCall(SESSION_ID, wire, wire.request(path, raw), request, path, raw, control)
        answer = relay_gateway.through_relay(call)
        assert not isinstance(answer.body, bytes)
        got = b"".join(answer.body)
        assert self.found.slots.free == 4
        return got

    def record(self, pieces: list[bytes], status: int = 200) -> dict[str, Any]:
        """The one record of an answer that reached the program unchanged."""
        self.records.clear()
        assert self.send(pieces, status) == b"".join(pieces)
        [body] = self.records
        assert (body["response_bytes"], body["status"]) == (len(b"".join(pieces)), status)
        return body


RETIRED = "The 'gpt-5.2-codex' model is not supported when using Codex with a ChatGPT account."
"""The subscription endpoint's answer for a model its provider retired for its own sign-in (the case of 2026-12-28)."""
NEWER = "The 'gpt-6.1-sol' model requires a newer version of Codex. Please upgrade to the latest app or CLI."
"""Its answer for a model the pinned program's version is too old for."""


@pytest.mark.parametrize(
    ("text", "answer"),
    [
        pytest.param(RETIRED, {"detail": RETIRED}, id="retired-detail"),
        pytest.param(RETIRED, {"error": {"message": RETIRED, "type": "invalid_request_error"}}, id="retired-message"),
        pytest.param(NEWER, {"detail": NEWER}, id="newer-detail"),
        pytest.param(NEWER, {"error": {"message": NEWER, "type": "invalid_request_error"}}, id="newer-message"),
    ],
)
def test_a_retired_model_of_a_subscription_is_a_refused_model_and_its_text_stays_unjournaled(
    text: str, answer: dict[str, Any]
) -> None:
    """The refusal of the second program's subscription endpoint - a model retired for its sign-in, or one that needs a
    newer program than the pinned one - is a refused model, as the first program's gateway reads its provider's
    (`gateway.refusal_of`): the record carries `model_not_in_plan`, never the message itself."""
    meter = ResponsesMeter(status=400)
    meter.feed(json.dumps(answer).encode())
    meter.finish()
    assert meter.refusal == "model_not_in_plan"
    assert text not in json.dumps(vars(meter), default=str)
    plain = ResponsesMeter(status=400)
    plain.feed(json.dumps({"detail": "Invalid request body."}).encode())
    plain.finish()
    assert plain.refusal is None  # another 400 is no refused model
    answered = ResponsesMeter(status=200)
    answered.feed(json.dumps({"detail": RETIRED}).encode())
    answered.finish()
    assert answered.refusal is None  # only an error answer refuses


def tokens_of(record: dict[str, Any]) -> dict[str, int]:
    return {name: record[name] for name in READ}


@pytest.fixture(params=["direct", "relay"])
def through(request: pytest.FixtureRequest, monkeypatch: pytest.MonkeyPatch) -> Through:
    return Through(monkeypatch, request.param)


@pytest.mark.parametrize(
    "answer",
    [
        pytest.param(b'data: {"type": ["response.completed"]}\n\ndata: ' + ENDED + b"\n\n", id="type-is-an-array"),
        pytest.param(b'data: {"type": {"a": 1}}\n\ndata: ' + ENDED + b"\n\n", id="type-is-an-object"),
        pytest.param(MARK + b"data: " + ENDED + b"\n\n", id="mark-before-a-stream"),
        pytest.param(MARK + json.dumps({"usage": USAGE}).encode(), id="mark-before-json"),
        pytest.param(MARK + b"\r\n {" + json.dumps({"usage": USAGE}).encode()[1:], id="mark-and-space-before-json"),
        pytest.param(b"event: response.completed\ndata: " + ENDED + b"\n\n", id="lf"),
        pytest.param(b"event: response.completed\rdata: " + ENDED + b"\r\r", id="cr"),
        pytest.param(b"event: response.completed\r\ndata: " + ENDED + b"\r\n\r\n", id="crlf"),
        pytest.param(b": x\r\ndata: {}\r\n\rdata:" + ENDED + b"\r\n\n", id="mixed-line-ends"),
        pytest.param(b"".join(b"data: " + line + b"\r\n" for line in SPREAD) + b"\r\n", id="several-data-lines"),
        pytest.param(b'data: {"type": "x"}\n\ndata: ' + ENDED, id="no-line-end-at-the-end"),
    ],
)
def test_the_usage_is_read_wherever_the_answer_is_split(through: Through, answer: bytes) -> None:
    """In both forms, split at every byte and into single bytes: the program receives every byte unchanged, the one
    record is written and holds the usage."""
    splits = [[answer[:at], answer[at:]] for at in range(len(answer))]
    for pieces in (*splits, [answer[at : at + 1] for at in range(len(answer))]):
        assert tokens_of(through.record(pieces)) == READ, pieces[0]


def test_a_refusal_behind_a_byte_order_mark_is_read_wherever_it_is_split(through: Through) -> None:
    answer = MARK + json.dumps({"error": {"message": "This model is not available for your plan."}}).encode()
    for at in range(len(answer)):
        record = through.record([answer[:at], answer[at:]], 403)
        assert (record["refusal"], tokens_of(record)) == ("model_not_in_plan", NONE_READ)


DEEP = b"[" * 200_000


@pytest.mark.parametrize(
    ("answer", "expected"),
    [
        pytest.param(b"data: " + DEEP + b"\n\ndata: " + ENDED + b"\n\n", READ, id="an-event-before-the-last"),
        pytest.param(b'data: {"type": "response.completed", "response": ' + DEEP + b"\n\n", NONE_READ, id="the-last"),
        pytest.param(b"data: " + DEEP, NONE_READ, id="an-event-without-its-end"),
        pytest.param(b'{"usage": ' + DEEP, NONE_READ, id="json"),
    ],
)
def test_json_nested_too_deeply_never_interrupts_the_answer(
    through: Through, answer: bytes, expected: dict[str, int]
) -> None:
    for at in (0, 1, 7, len(answer) // 2, len(answer) - 1):
        assert tokens_of(through.record([answer[:at], answer[at:]])) == expected


@pytest.mark.parametrize(
    "answer",
    [
        pytest.param(b"data: " + ENDED + b"\n\n: more after it\n\n", id="stream"),
        pytest.param(json.dumps({"usage": USAGE}).encode(), id="json"),
    ],
)
def test_a_meter_that_fails_never_interrupts_the_answer(
    through: Through, monkeypatch: pytest.MonkeyPatch, answer: bytes
) -> None:
    """Whatever fails while the answer is read (an event) or at its end (JSON): every byte arrives, the record is
    written with zero tokens and the size of the answer, and a line without any of its content says so."""

    def fails(_data: bytes) -> None:
        raise RuntimeError("some of the content")

    monkeypatch.setattr(responses_usage, "json", SimpleNamespace(loads=fails))
    errors = io.StringIO()
    monkeypatch.setattr(sys, "stderr", errors)
    for at in range(len(answer)):
        assert tokens_of(through.record([answer[:at], answer[at:]])) == NONE_READ
    lines = errors.getvalue().splitlines()
    assert lines.count("agent-guest-api: reading the usage of an answer failed: RuntimeError") == len(answer)
    assert "content" not in errors.getvalue().replace("content_type", "").replace("Content-Type", "")
    closed = io.StringIO()
    closed.close()
    monkeypatch.setattr(sys, "stderr", closed)  # nor does a line that cannot be written
    assert tokens_of(through.record([answer])) == NONE_READ


def test_a_journal_that_fails_never_interrupts_the_answer(through: Through, monkeypatch: pytest.MonkeyPatch) -> None:
    errors = io.StringIO()
    monkeypatch.setattr(sys, "stderr", errors)
    through.fails = RuntimeError("unexpected")
    assert through.send([ENDED], named={"Content-Type": "application/json"}) == ENDED
    assert errors.getvalue().splitlines() == [
        "agent-guest-api: journal usage failed: RuntimeError",
        "agent-guest-api: an answered model request named no usage content_type=application/json",
    ]


def test_a_wait_that_is_no_ascii_number_costs_no_record(through: Through) -> None:
    """``"²".isdigit()`` is true and ``int`` refuses it: the record is written without the wait."""
    assert through.send([b"{}"], 429, {"Retry-After": "\u00b2"}) == b"{}"
    [record] = through.records
    assert (record["status"], "retry_after" in record) == (429, False)


def test_what_the_meter_keeps_of_an_answer_is_bounded(monkeypatch: pytest.MonkeyPatch) -> None:
    """At the limit all of it is read, one byte above nothing: a JSON answer with the white space before it, an event
    without its line ends. The buffer never grows beyond the limit, and the next event is read again."""

    class Watched(bytearray):
        largest = 0

        def __iadd__(self, more: Any) -> Self:  # type: ignore[misc]
            self.extend(more)
            self.largest = max(self.largest, len(self))
            return self

    def read(limit: int, *chunks: bytes) -> ResponsesMeter:
        monkeypatch.setattr(responses_usage, "MAX_ANSWER_BYTES", limit)
        meter = ResponsesMeter(status=200)
        line, data = Watched(), Watched()
        meter._reader._buffer, meter._reader._data = line, data
        for chunk in chunks:
            meter.feed(chunk)
        meter.finish()
        assert max(line.largest, data.largest) <= limit
        return meter

    plain = b" \r\n " + json.dumps({"usage": USAGE}).encode()
    line = b"data: " + ENDED
    parts = [b"data: " + part + b"\n" for part in SPREAD]
    # the most that is kept: the values so far, joined by `\n`, and the last line as it stands
    joined = sum(len(part) + 1 for part in SPREAD) - 2 + len(b"data: ")
    for limit, whole in (
        (len(plain), [plain]),
        (len(plain), [plain[:3], plain[3:]]),
        (len(line), [line + b"\r\n\r\n"]),
        (len(line), [line + b"\r", b"\n\r\n"]),
        (joined, [*parts, b"\n"]),
    ):
        found = read(limit, *whole)
        assert (found.unread, found.usage) == (False, USAGE), whole
    for limit, whole in (
        (len(plain) - 1, [plain]),
        (len(plain) - 1, [plain[:3], plain[3:]]),
        (len(line) - 1, [line + b"\r\n\r\n"]),
        (len(line) - 1, [line[:9], line[9:], b"\n\n"]),
        (joined - 1, [*parts, b"\n"]),
    ):
        found = read(limit, *whole)
        assert (found.unread, found.usage) == (True, None), whole
    after = read(len(line), line + b"x", b"y\r", b"\nid: 1\r\n\r", b"\n" + line + b"\n\n")
    assert (after.unread, after.usage) == (True, USAGE)


def test_a_count_too_large_for_a_record_is_no_count() -> None:
    meter = ResponsesMeter(status=200)
    meter.feed(json.dumps({"usage": {**USAGE, "output_tokens": 10**400}}).encode())
    meter.finish()
    assert (meter.tokens()["output_tokens"], meter.tokens()["input_tokens"]) == (0, 100)


def test_the_usage_record_of_a_refused_or_unjournaled_answer(monkeypatch: pytest.MonkeyPatch) -> None:
    """A refusal the answer names is kept with a status from 400 on, the provider's wait in whole seconds; a journal
    the control process does not take is reported on stderr, never raised into the answer."""
    credential = direct(9, "api_key")
    appended: list[tuple[str, dict[str, Any], str]] = []

    class Control:
        fail = False

        def append(self, kind: str, body: dict[str, Any], session_id: str) -> None:
            if self.fail:
                raise ApiSockError("journal_full")
            appended.append((kind, body, session_id))

    control: Any = Control()
    found = Gateway(control)
    call = SimpleNamespace(
        checked=SimpleNamespace(model="gpt-6-codex"), raw=b"{}", control=control, session_id=SESSION_ID
    )
    meter = ResponsesMeter(status=403)
    meter.feed(json.dumps({"error": {"message": "This model is not available for your plan."}}).encode())
    meter.finish()
    body = relay_gateway.usage_body(call, credential, 403, meter)  # type: ignore[arg-type]
    assert (body["refusal"], body["status"]) == ("model_not_in_plan", 403)
    assert "gateway_refusal" not in body  # the provider's answer
    own = relay_gateway.usage_body(call, credential, 403, meter, own=True)  # type: ignore[arg-type]
    assert own == {**body, "request_id": own["request_id"], "gateway_refusal": True}
    assert "refusal" not in relay_gateway.usage_body(call, credential, 200, meter)  # type: ignore[arg-type]
    for wait, kept in (("30", 30), ("soon", None), ("1234567890", None)):
        upstream = SimpleNamespace(status=429, getheader=lambda _name, _wait=wait: _wait)
        relay_gateway._journal(found, call, credential, upstream)(meter)  # type: ignore[arg-type]
        assert appended[-1][1].get("retry_after") == kept
    calm = SimpleNamespace(status=200, getheader=lambda _name: "30")
    relay_gateway._journal(found, call, credential, calm)(meter)  # type: ignore[arg-type]
    assert "retry_after" not in appended[-1][1]  # a wait only with a refusal
    control.fail = True
    errors = io.StringIO()
    monkeypatch.setattr(sys, "stderr", errors)
    relay_gateway._journal(found, call, credential, calm)(meter)  # type: ignore[arg-type]
    unnamed = "agent-guest-api: an answered model request named no usage content_type=malformed\n"
    failed = "agent-guest-api: journal usage failed: journal_full\n"
    assert errors.getvalue() == failed + unnamed  # the record first
    meter.usage = dict(USAGE)  # an answer whose usage was read says nothing
    relay_gateway._journal(found, call, credential, calm)(meter)  # type: ignore[arg-type]
    assert errors.getvalue() == failed + unnamed + failed


@pytest.mark.parametrize(
    ("named", "kind"),
    [
        (None, "absent"),
        ("text/event-stream; charset=utf-8", "text/event-stream"),
        ("Application/JSON", "application/json"),
        (f"text/plain {ACCESS_TOKEN}", "malformed"),
    ],
)
def test_an_answer_without_a_readable_usage_says_which_content_type_it_named(
    monkeypatch: pytest.MonkeyPatch, named: str | None, kind: str
) -> None:
    """The line names the media type or that there was none, never another value of the header. An answer without a
    ``Content-Type`` leaves a line of its own once per process, also when its usage was read."""
    monkeypatch.setattr(relay_gateway, "_UNTYPED", threading.Event())
    errors = io.StringIO()
    monkeypatch.setattr(sys, "stderr", errors)
    appended: list[str] = []
    control: Any = SimpleNamespace(append=lambda record, _body, _session: appended.append(record))
    call = SimpleNamespace(
        checked=SimpleNamespace(model="gpt-6-codex"), raw=b"{}", control=control, session_id=SESSION_ID
    )
    upstream = SimpleNamespace(status=200, getheader=lambda name: named if name == "Content-Type" else None)
    credential = direct(9, "subscription")
    journal = relay_gateway._journal(Gateway(control), call, credential, upstream)  # type: ignore[arg-type]
    read = ResponsesMeter(status=200)
    read.usage = dict(USAGE)
    untyped = "agent-guest-api: an answered model request came without a Content-Type\n" if named is None else ""
    journal(read)
    assert errors.getvalue() == untyped
    journal(ResponsesMeter(status=200))
    line = f"agent-guest-api: an answered model request named no usage content_type={kind}\n"
    assert errors.getvalue() == untyped + line
    assert appended == ["usage", "usage"]


OVERFLOW = {"error": {"code": "context_length_exceeded", "message": "some of the content"}}


def event(kind: str, **response: Any) -> bytes:
    return b"data: " + json.dumps({"type": kind, "response": response}).encode() + b"\n\n"


@pytest.mark.parametrize(
    ("status", "answer", "overflow", "accepted"),
    [
        pytest.param(200, event("response.failed", **OVERFLOW), True, False, id="stream"),
        pytest.param(400, json.dumps(OVERFLOW).encode(), True, False, id="json"),
        pytest.param(413, json.dumps(OVERFLOW).encode(), True, False, id="json-413"),
        pytest.param(
            200,
            event("response.failed", error={"code": "server_error", "message": "context_length_exceeded"}),
            False,
            False,
            id="another-code-with-its-text",
        ),
        pytest.param(400, json.dumps({"error": "context_length_exceeded"}).encode(), False, False, id="no-object"),
        pytest.param(200, event("response.completed", usage=USAGE, **OVERFLOW), False, True, id="completed"),
        pytest.param(200, event("response.incomplete", usage=USAGE), False, True, id="incomplete"),
        pytest.param(200, json.dumps({"usage": USAGE}).encode(), False, True, id="json-answer"),
        pytest.param(200, b'data: {"type":"response.created"}\n\n', False, False, id="broken-off"),
    ],
)
def test_the_meter_knows_a_refusal_as_too_long_and_an_accepted_request(
    status: int, answer: bytes, overflow: bool, accepted: bool
) -> None:
    meter = ResponsesMeter(status=status)
    meter.feed(answer)
    meter.finish()
    assert (meter.overflow, meter.accepted) == (overflow, accepted)
    assert "some of the content" not in json.dumps(vars(meter), default=str)


@pytest.mark.parametrize("form", ["direct", "relay"])
@pytest.mark.parametrize("refused", ["stream", "json"])
def test_an_overflow_is_journaled_once_and_the_next_answer_of_the_agents_loop_ends_it(
    monkeypatch: pytest.MonkeyPatch, form: str, refused: str
) -> None:
    """The order the pinned program takes: a request refused as too long, its summary request without tools but with a
    tool choice, then the turn's own request again. Each refusal is one fact; only the request with tools says that the
    conversation fits again, and only the first one after the refusal."""
    records: list[tuple[str, dict[str, Any], str]] = []
    control: Any = SimpleNamespace(append=lambda *record: records.append(record))
    found = Gateway(control)
    credential = direct(9, "subscription") if form == "direct" else provisioning(9, "openai-responses")
    done = event("response.completed", usage=USAGE)
    too_long = (400, json.dumps(OVERFLOW).encode())
    if refused == "stream":
        too_long = (200, event("response.failed", **OVERFLOW))
    tools = {"tools": [{"type": "function", "name": "shell"}], "tool_choice": "auto"}
    summary = {"tools": [], "tool_choice": "auto"}
    for request, (status, answer) in (
        (tools, (200, done)),
        (tools, too_long),
        (summary, (200, done)),
        (tools, (200, b"data: {}\n\n")),  # broken off before its end
        (tools, (200, done)),
        (tools, (200, done)),
        (tools, too_long),
        (summary, too_long),
    ):
        call = SimpleNamespace(
            checked=SimpleNamespace(model="gpt-6-codex"),
            raw=json.dumps({**RESPONSES, **request}).encode(),
            control=control,
            session_id=SESSION_ID,
        )
        upstream = SimpleNamespace(status=status, getheader=lambda _name: None)
        meter = ResponsesMeter(status=status)
        meter.feed(answer)
        meter.finish()
        relay_gateway._journal(found, call, credential, upstream)(meter)  # type: ignore[arg-type]
    assert {session for _kind, _body, session in records} == {SESSION_ID}
    overflow = ("guest.error", "context_overflow")
    assert [(kind, body.get("context_answered", body.get("code"))) for kind, body, _session in records] == [
        ("usage", True),  # the first one since the process started
        *(("usage", None), overflow),
        ("usage", None),
        ("usage", None),
        ("usage", True),
        ("usage", None),
        *(("usage", None), overflow),
        *(("usage", None), overflow),
    ]


def test_a_refusal_as_too_long_reaches_the_program_unchanged_and_the_journal_once(through: Through) -> None:
    answer = json.dumps(OVERFLOW).encode()
    assert through.send([answer[:9], answer[9:]], 400) == answer
    usage, overflow = through.records
    assert (usage["status"], overflow) == (400, {"code": "context_overflow"})


UNTYPED = "agent-guest-api: an answered model request came without a Content-Type\n"


def note_untyped() -> None:
    """The end of an answer without a ``Content-Type`` whose usage was read."""
    meter = ResponsesMeter(status=200)
    meter.usage = dict(USAGE)
    attempted(partial(relay_gateway._note, meter, "absent"), "journaling")


def test_two_answers_without_a_content_type_that_end_together_leave_one_line(monkeypatch: pytest.MonkeyPatch) -> None:
    """The second answer ends between the first one's look at the flag and its line: it writes none of its own and does
    not wait for the first."""
    waited: list[bool] = []

    class Between(threading.Event):
        def is_set(self) -> bool:
            found = super().is_set()
            if not waited:
                waited.append(True)
                second = threading.Thread(target=note_untyped, daemon=True)
                second.start()
                second.join(10)
                waited[0] = second.is_alive()
            return found

    errors = io.StringIO()
    monkeypatch.setattr(sys, "stderr", errors)
    monkeypatch.setattr(relay_gateway, "_UNTYPED", Between())
    note_untyped()
    assert waited == [False]
    note_untyped()
    assert errors.getvalue() == UNTYPED


def test_a_line_about_a_missing_content_type_that_fails_is_written_with_the_next_answer(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    class Output(io.StringIO):
        broken = True

        def write(self, text: str) -> int:
            if self.broken:
                raise OSError("no space")
            return super().write(text)

    errors = Output()
    monkeypatch.setattr(sys, "stderr", errors)
    monkeypatch.setattr(relay_gateway, "_UNTYPED", threading.Event())
    note_untyped()  # never raised into the answer
    errors.broken = False
    for _ in range(2):
        note_untyped()
    assert errors.getvalue() == UNTYPED


@pytest.mark.parametrize(
    ("raw", "acts"),
    [
        (b"not json", True),  # fail closed
        (b"\xff", True),
        (b"[1]", True),
        (json.dumps(RESPONSES).encode(), False),
        (json.dumps({**RESPONSES, "tool_choice": "none"}).encode(), False),
        (json.dumps({**RESPONSES, "tool_choice": "auto"}).encode(), True),
        (json.dumps({**RESPONSES, "tools": [{"type": "function"}]}).encode(), True),
    ],
)
def test_what_can_make_the_program_act(raw: bytes, acts: bool) -> None:
    assert relay_gateway._acts(raw) is acts


ACTING = {**RESPONSES, "tools": [{"type": "function", "name": "exec_command"}]}
"""A request that can make the agent act (it offers a tool)."""


def test_the_direct_form_forwards_an_acting_request_only_in_a_confirmed_turn(
    api_port: int, session: Session, relayed: Relayed, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Parity with the first program's gateway (step 4, ADR-064 section 1): outside a confirmed turn a request that can
    make the agent act is refused and journaled ``turn_unconfirmed``; one without tools passes."""
    found = gateway(monkeypatch, direct(relayed.port, "api_key"))
    found.confirmed = False
    status, raw = post(api_port, OPENAI, ACTING, SENT)
    assert (status, error(raw)["code"]) == (403, "turn_unconfirmed")
    assert relayed.seen == []
    assert found.journaled[0][:1] == ("guest.error",)
    assert found.journaled[0][1] == {"code": "turn_unconfirmed"}
    assert found.journaled[1][0] == "usage"
    assert found.journaled[1][1]["status"] == 403
    assert found.journaled[1][1]["gateway_refusal"] is True  # the gateway's own answer, never the provider's
    assert len(found.journaled) == 2
    assert post(api_port, OPENAI, {**ACTING, "tool_choice": "none", "tools": []}, SENT)[0] == 200  # cannot act
    found.confirmed = True
    assert post(api_port, OPENAI, ACTING, SENT)[0] == 200
    assert len(relayed.seen) == 2
    deadline = time.monotonic() + 5  # the handler closes a streamed answer just after the client read it
    while found.slots.given < 3 and time.monotonic() < deadline:
        time.sleep(0.01)
    assert (found.slots.taken, found.slots.given, found.slots.free) == (3, 3, 4)  # every slot came back


SUMMARY = {**RESPONSES, "tools": [], "tool_choice": "auto"}
"""The program's request for a summary of the conversation, as the pinned version sends it."""


def spoken(*items: dict[str, Any]) -> bytes:
    """A streamed answer with ``items``, in the provider's own spelling (spaces, a comment, CRLF)."""
    lines = [b": keep-alive\r\n\r\n"]
    for found in items:
        done = json.dumps({"type": "response.output_item.done", "item": found})
        lines.append(f"event: response.output_item.done\r\ndata: {done}\r\n\r\n".encode())
    last = json.dumps({"type": "response.completed", "response": {"usage": USAGE, "output": list(items)}})
    return b"".join([*lines, f"data: {last}\r\n\r\n".encode()])


TEXT = {"type": "message", "role": "assistant", "content": [{"type": "output_text", "text": "the summary"}]}
THOUGHT = {"type": "reasoning", "summary": []}


@pytest.fixture(params=["direct", "relay"])
def shortened(request: pytest.FixtureRequest, relayed: Relayed, monkeypatch: pytest.MonkeyPatch) -> Provisioned:
    """The gateway of a session without a confirmed turn whose program shortens the conversation."""
    form = (
        provisioning(relayed.port, "openai-responses") if request.param == "relay" else direct(relayed.port, "api_key")
    )
    found = gateway(monkeypatch, form)
    found.confirmed = False
    found.compacting = True
    return found


def slots_back(found: Provisioned) -> bool:
    deadline = time.monotonic() + 5
    while found.slots.given < found.slots.taken and time.monotonic() < deadline:
        time.sleep(0.01)
    return found.slots.free == 4


def test_the_request_for_a_summary_goes_out_while_the_guest_has_the_conversation_shortened(
    *, api_port: int, session: Session, relayed: Relayed, shortened: Provisioned, context: Any
) -> None:
    """Unchanged, and the program gets the gateway's own serialization of the checked answer with the upstream's
    end-to-end headers."""
    relayed.answer = spoken(THOUGHT, TEXT)
    status, headers, raw = post_full(api_port, OPENAI, SUMMARY, SENT)
    assert status == 200
    [(_path, _headers, body)] = relayed.seen
    assert body == json.dumps(SUMMARY).encode()
    named = {name.lower(): value for name, value in headers}
    assert named["content-type"] == "text/event-stream"
    assert named["x-request-id"] == "req_1"
    events = [json.loads(line[6:]) for line in raw.decode().splitlines() if line.startswith("data: ")]
    assert [found["type"] for found in events] == ["response.output_item.done"] * 2 + ["response.completed"]
    assert [found["item"] for found in events[:2]] == [THOUGHT, TEXT]
    assert b"keep-alive" not in raw
    assert b"\r" not in raw
    assert shortened.journaled == []  # no error, no answer of the gateway's own
    [(_, usage)] = usage_records(context)
    assert (usage["status"], usage["output_tokens"]) == (200, 30)
    assert slots_back(shortened)


@pytest.mark.parametrize(
    "body",
    [
        ACTING,
        {**ACTING, "tool_choice": "auto"},
        {**SUMMARY, "tool_choice": "required"},
        {**SUMMARY, "tool_choice": {"type": "function", "name": "exec_command"}},
        {**SUMMARY, "prompt": {"id": "pmpt_1"}},
    ],
    ids=["tools", "tools and auto", "required", "a named tool", "a stored prompt"],
)
def test_every_other_acting_request_is_refused_during_a_shortening(
    api_port: int, session: Session, relayed: Relayed, shortened: Provisioned, body: dict[str, Any]
) -> None:
    status, raw = post(api_port, OPENAI, body, SENT)
    assert status in (400, 403)
    if status == 403:
        assert error(raw)["code"] == "turn_unconfirmed"
        assert shortened.journaled[0][:2] == ("guest.error", {"code": "turn_unconfirmed"})
    assert relayed.seen == []


def errors_of(context: Any) -> list[str]:
    records, _ = context.journal.read(0, 1000)
    return [record["body"]["code"] for record in records if record["kind"] == "guest.error"]


@pytest.mark.parametrize("streamed", [True, False])
def test_a_summary_refused_as_too_long_during_a_shortening_is_no_overflow(
    *, api_port: int, session: Session, relayed: Relayed, shortened: Provisioned, context: Any, streamed: bool
) -> None:
    """The hub would take it for the overflow of an older turn that failed for another reason, and end the session.
    Inside a confirmed turn the same refusal is one, as it was before the window."""
    refused = event("response.failed", **OVERFLOW) if streamed else json.dumps(OVERFLOW).encode()
    relayed.answer, relayed.status = refused, 200 if streamed else 400
    assert post(api_port, OPENAI, SUMMARY, SENT)[0] == relayed.status
    assert slots_back(shortened)
    assert len(usage_records(context)) == 1
    assert errors_of(context) == []
    shortened.confirmed = True
    assert post(api_port, OPENAI, SUMMARY, SENT)[0] == relayed.status
    assert slots_back(shortened)
    assert errors_of(context) == ["context_overflow"]


def test_the_request_for_a_summary_is_refused_without_a_shortening(
    api_port: int, session: Session, relayed: Relayed, shortened: Provisioned
) -> None:
    shortened.compacting = False
    status, raw = post(api_port, OPENAI, SUMMARY, SENT)
    assert (status, error(raw)["code"]) == (403, "turn_unconfirmed")
    assert relayed.seen == []
    shortened.confirmed = True  # inside a turn it is streamed as it comes
    assert post(api_port, OPENAI, SUMMARY, SENT) == (200, relayed.answer)


def body_of(*fields: str) -> bytes:
    """A request body with exactly these fields after the ones every request has, spelled as no serializer does."""
    head = '"model": "gpt-6-codex",  "store":false, "stream":true, "input": "hi"'
    return ("{" + ", ".join([head, *fields]) + " }").encode()


OFFER = '"tools": [{"type": "function", "name": "exec_command"}]'
NO_OFFER = '"tools": []'
AUTO = '"tool_choice": "auto"'
REPEATED = {
    "tools, the empty one last": body_of(OFFER, NO_OFFER, AUTO),
    "tools, the empty one first": body_of(NO_OFFER, OFFER, AUTO),
    "tools, one name escaped": body_of(OFFER, '"\\u0074ools": []', AUTO),
    "tool_choice, auto last": body_of(NO_OFFER, '"tool_choice": "required"', AUTO),
    "tool_choice, auto first": body_of(NO_OFFER, AUTO, '"tool_choice": "required"'),
    "tool_choice, none last": body_of(NO_OFFER, AUTO, '"tool_choice": "none"'),
    "prompt": body_of(NO_OFFER, AUTO, '"prompt": {"id": "pmpt_1"}', '"prompt": null'),
    "model": body_of(NO_OFFER, AUTO, '"model": "gpt-6-codex"'),
    "stream": body_of(NO_OFFER, AUTO, '"stream": true'),
    "store": body_of(NO_OFFER, AUTO, '"store": false'),
    "in an item": body_of(NO_OFFER, AUTO, '"metadata": {"items": [{"type": "message", "type": "message"}]}'),
    "in a tool": body_of('"tools": [{"type": "web_search", "type": "function", "name": "a"}]', AUTO),
}


@pytest.mark.parametrize("confirmed", [False, True], ids=["shortening", "confirmed turn"])
@pytest.mark.parametrize("body", REPEATED.values(), ids=REPEATED.keys())
def test_a_request_body_with_a_repeated_field_is_refused(
    *, api_port: int, session: Session, relayed: Relayed, shortened: Provisioned, body: bytes, confirmed: bool
) -> None:
    """The answer of an unreadable body, in both forms of the route, and nothing leaves the VM."""
    shortened.confirmed = confirmed
    assert post(api_port, OPENAI, body, SENT) == post(api_port, OPENAI, b"not json", SENT)
    status, raw = post(api_port, OPENAI, body, SENT)
    assert (status, error(raw)["code"]) == (400, "request_invalid")
    assert relayed.seen == []
    assert shortened.slots.taken == 0


def test_a_request_body_with_a_repeated_field_is_refused_outside_a_turn_and_on_the_other_wire(
    api_port: int, session: Session, relayed: Relayed, monkeypatch: pytest.MonkeyPatch
) -> None:
    found = gateway(monkeypatch, direct(relayed.port, "api_key"))
    found.confirmed = False
    status, raw = post(api_port, OPENAI, body_of(OFFER, NO_OFFER), SENT)  # by the last field alone it could not act
    assert (status, error(raw)["code"]) == (400, "request_invalid")
    gateway(monkeypatch, provisioning(relayed.port, "gemini"))
    twice = b'{"contents": [], "tools": [{"googleSearch": {}}], "tools": []}'
    status, raw = post(api_port, GOOGLE, twice, {"x-goog-api-key": SESSION_TOKEN})
    assert (status, error(raw)["code"]) == (400, "request_invalid")
    assert relayed.seen == []


@pytest.mark.parametrize("confirmed", [False, True], ids=["shortening", "confirmed turn"])
def test_a_valid_request_body_goes_out_byte_for_byte(
    *, api_port: int, session: Session, relayed: Relayed, shortened: Provisioned, confirmed: bool
) -> None:
    """Also one in a spelling of its own and with the same name in two different objects."""
    shortened.confirmed = confirmed
    relayed.answer = spoken(TEXT)
    metadata = '"metadata": {"a": {"id": "\\u00e9\\ud800"}, "b": {"id": 1.0}}'
    sent = [body_of(NO_OFFER, AUTO, metadata)]
    if confirmed:
        sent.append(body_of(OFFER, AUTO, metadata))
    for body in sent:
        assert post(api_port, OPENAI, body, SENT)[0] == 200
    assert [body for _path, _headers, body in relayed.seen] == sent


def test_the_gate_takes_a_body_with_a_repeated_field_for_an_acting_one() -> None:
    for raw in REPEATED.values():
        assert relay_gateway._acts(raw)
        assert not relay_gateway._summary(raw)
        assert not relay_gateway._offers_tools(raw)


def test_a_large_request_that_holds_a_slot_waits_for_no_other_ones_reading() -> None:
    """The gate reads the body while the request holds a model-request slot (`_acts`, `_offers_tools`)."""
    big = json.dumps({**ACTING, "input": "x" * (routing.LARGE_JSON + 1)}).encode()
    held = [routing._large_parses.acquire(blocking=False) for _ in range(routing.LARGE_PARSES)]
    found: list[bool] = []
    reading = threading.Thread(target=lambda: found.append(relay_gateway._acts(big)), daemon=True)
    try:
        assert all(held)
        reading.start()
        reading.join(5)
        assert found == [True]
    finally:
        for _ in held:
            routing._large_parses.release()


def test_what_is_the_programs_request_for_a_summary() -> None:
    assert relay_gateway._summary(json.dumps(SUMMARY).encode())
    for raw in (b"no json", b"\xff", b"[1]", json.dumps(RESPONSES).encode()):
        assert not relay_gateway._summary(raw)
    others: list[dict[str, Any]] = [
        {"tools": [{}]},
        {"prompt": None},
        {"tool_choice": "none"},
        {"tool_choice": ["auto"]},
    ]
    for changes in others:
        assert not relay_gateway._summary(json.dumps({**SUMMARY, **changes}).encode())


def test_an_event_without_data_is_left_out_of_an_answer_during_a_shortening() -> None:
    meter = responses_usage.WindowMeter(status=200)
    meter.feed(b'event: ping\n\ndata: {"type":"response.completed"}\n\n')
    meter.finish()
    assert not meter.unread
    assert meter.events == [{"type": "response.completed"}]


@pytest.mark.parametrize(
    ("status", "answer", "unread"),
    [
        (200, b'event: ping\n\ndata: {"type":"response.created"}\n\n', True),
        (200, b"", True),
        (200, b'data: {"type":"response.created"}\n\ndata: {"type":"response.incomplete"}\n\n', False),
        (200, b'data: {"type":"response.failed"}\n\n', False),
        (500, b'data: {"type":"response.created"}\n\n', True),
        (500, b"", False),  # an error without a body keeps its status
    ],
)
def test_a_stream_without_the_end_of_its_response_is_cut_off(*, status: int, answer: bytes, unread: bool) -> None:
    """Review 2 of #5501: one that ended right after a whole `response.created` passed as a complete answer."""
    meter = responses_usage.WindowMeter(status=status)
    meter.feed(answer)
    meter.finish()
    assert meter.unread is unread


def test_an_event_too_large_to_read_makes_the_answer_unread(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(responses_usage, "MAX_ANSWER_BYTES", 40)
    meter = responses_usage.WindowMeter(status=200)
    meter.feed(b'data: {"type":"response.created","text":"' + b"x" * 80 + b'"}\n\ndata: {"type":"a"}\n\n')
    meter.finish()
    assert meter.unread
    assert meter.events == [{"type": "a"}]


def refused_answer(found: Provisioned, status: int, raw: bytes, reason: str, told: str) -> None:
    assert (status, error(raw)["code"]) == (502, "turn_unconfirmed")
    assert found.journaled == [("guest.error", {"code": "turn_unconfirmed"}, SESSION_ID)]
    assert f"window answer refused session_id={SESSION_ID} reason={reason}\n" in told
    assert slots_back(found)


CALL = {"type": "function_call", "name": "exec_command", "arguments": "{}", "call_id": "c"}


@pytest.mark.parametrize(
    ("answer", "reason"),
    [
        (spoken(TEXT, CALL), "tool_call"),
        (spoken({"type": "custom_tool_call", "name": "apply_patch", "input": ""}), "tool_call"),
        (spoken({"type": "mcp_call"}), "tool_call"),
        (spoken({"type": "something_new"}), "tool_call"),
        (b'data: {"type":"response.completed","response":{"output":[{"type":"function_call"}]}}\n\n', "tool_call"),
        (b'data: {"type":"response.completed","response":{"output":"function_call"}}\n\n', "tool_call"),
        (b'data: {"type":"response.function_call_arguments.delta","delta":"{"}\n\n', "tool_call"),
        (b'data: {"type":"response.mcp_list_tools.completed"}\n\n', "tool_call"),
        (b'data: {"type":"response.output_item.added","item":null}\n\n', "tool_call"),
        (b"data: no json\n\n", "unread"),
        (b'data: {"type":"response.completed","response":{"output":[],"output":[]}}\n\n', "unread"),
        (b'{"output":[],"output":[]}', "unread"),
        (b'data: {"item":1}\n\n', "unread"),
        (b'data: {"type":"Not A Type"}\n\n', "unread"),
        (b'data: {"type":"response.completed"}', "unread"),
        (b'data: {"type":"response.created"}\n\n', "unread"),
    ],
)
def test_an_answer_that_may_call_a_tool_never_reaches_the_program_during_a_shortening(
    *,
    api_port: int,
    session: Session,
    relayed: Relayed,
    shortened: Provisioned,
    capsys: pytest.CaptureFixture[str],
    answer: bytes,
    reason: str,
) -> None:
    relayed.answer = answer
    status, raw = post(api_port, OPENAI, SUMMARY, SENT)
    refused_answer(shortened, status, raw, reason, capsys.readouterr().err)


def test_a_json_answer_during_a_shortening_is_checked_as_well(
    *,
    api_port: int,
    session: Session,
    relayed: Relayed,
    shortened: Provisioned,
    capsys: pytest.CaptureFixture[str],
) -> None:
    relayed.content_type = "application/json"
    relayed.answer = json.dumps({"output": [TEXT], "usage": USAGE}, indent=2).encode()
    status, raw = post(api_port, OPENAI, SUMMARY, SENT)
    assert (status, json.loads(raw)) == (200, {"output": [TEXT], "usage": USAGE})
    assert raw != relayed.answer
    # an error keeps its status, so the program knows that the conversation is still too long
    relayed.status, relayed.answer = 400, json.dumps(OVERFLOW).encode()
    status, raw = post(api_port, OPENAI, SUMMARY, SENT)
    assert (status, json.loads(raw)) == (400, OVERFLOW)
    assert shortened.journaled == []
    relayed.status = 200
    relayed.answer = json.dumps({"output": [CALL]}).encode()
    status, raw = post(api_port, OPENAI, SUMMARY, SENT)
    refused_answer(shortened, status, raw, "tool_call", capsys.readouterr().err)
    for unread in (MARK + json.dumps({"output": []}).encode(), b'{"output": [', b"{}"):
        shortened.journaled.clear()
        relayed.answer = unread
        status, raw = post(api_port, OPENAI, SUMMARY, SENT)
        refused_answer(shortened, status, raw, "unread", capsys.readouterr().err)


@pytest.mark.parametrize(
    ("head", "reason"),
    [
        (b"Content-Encoding: gzip\r\nContent-Length: 2\r\n\r\nxx", "encoding"),
        (b"Content-Length: 900\r\n\r\ndata: {}\n\n", "incomplete"),
        (b"Transfer-Encoding: chunked\r\n\r\n5\r\nda", "read_error"),
        (b'Content-Length: 41\r\n\r\ndata: {"type":"response.created","n":NaN}\n', "unread"),
    ],
)
def test_an_answer_that_did_not_arrive_whole_or_plain_is_refused_during_a_shortening(
    *,
    api_port: int,
    session: Session,
    relayed: Relayed,
    shortened: Provisioned,
    capsys: pytest.CaptureFixture[str],
    head: bytes,
    reason: str,
) -> None:
    relayed.broken = b"HTTP/1.1 200 OK\r\nContent-Type: text/event-stream\r\n" + head
    status, raw = post(api_port, OPENAI, SUMMARY, SENT)
    refused_answer(shortened, status, raw, reason, capsys.readouterr().err)


@pytest.mark.parametrize(
    ("limit", "number", "reason"),
    [(10, b"1", "too_large"), (1000, b"1e999", "unrepresentable"), (1000, b"NaN", "unread")],
)
def test_an_answer_too_large_or_not_to_be_written_again_is_refused_during_a_shortening(
    *,
    api_port: int,
    session: Session,
    relayed: Relayed,
    shortened: Provisioned,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
    limit: int,
    number: bytes,
    reason: str,
) -> None:
    monkeypatch.setattr(relay_gateway, "WINDOW_ANSWER_BYTES", limit)
    relayed.answer = b'data: {"type":"response.completed","n":' + number + b"}\n\n"
    status, raw = post(api_port, OPENAI, SUMMARY, SENT)
    refused_answer(shortened, status, raw, reason, capsys.readouterr().err)


def test_the_direct_form_refuses_a_spent_budget(
    api_port: int, session: Session, relayed: Relayed, monkeypatch: pytest.MonkeyPatch
) -> None:
    body = {
        "upstream_base_url": f"http://127.0.0.1:{relayed.port}/provider",
        "auth_header": "authorization",
        "auth_value": f"Bearer {PROGRAM_KEY}",
        "extra_headers": [],
        "wire": "openai-responses",
        "access": "api_key",
        "models_allowed": [{"model_id": "gpt-6-codex", "context_window": 400000}],
        "budget": {"usd_per_day": 1.0, "spent_usd": 0.5},
    }
    found = gateway(monkeypatch, parse_credential(body))
    found.observed = 0.5  # spent plus observed reaches the daily limit
    status, raw = post(api_port, OPENAI, RESPONSES, SENT)
    assert (status, error(raw)["code"]) == (429, "budget_exceeded")
    assert relayed.seen == []
    assert found.slots.free == 4
    [(kind, usage, sid)] = found.journaled
    assert (kind, sid, usage["status"], usage["gateway_refusal"]) == ("usage", SESSION_ID, 429, True)
    assert usage["response_bytes"] == len(raw)


def test_the_direct_form_shares_the_vms_model_request_slots(
    api_port: int, session: Session, relayed: Relayed, monkeypatch: pytest.MonkeyPatch
) -> None:
    found = gateway(monkeypatch, direct(relayed.port, "api_key"))
    found.slots.free = 0
    status, raw = post(api_port, OPENAI, RESPONSES, SENT)
    assert (status, error(raw)["code"]) == (529, "overloaded")
    assert relayed.seen == []


def test_a_direct_form_of_the_family_is_never_forwarded_on_another_wire(
    api_port: int, session: Session, relayed: Relayed, monkeypatch: pytest.MonkeyPatch
) -> None:
    gateway(monkeypatch, direct(relayed.port, "api_key"))
    status, raw = post(api_port, GOOGLE, {"contents": []}, {"x-goog-api-key": SESSION_TOKEN})
    assert (status, error(raw)["code"], error(raw)["detail"]) == (503, "combination_unavailable", "relay")
    assert relayed.seen == []


def test_a_model_outside_the_direct_provisioning_never_reaches_the_provider(
    api_port: int, session: Session, relayed: Relayed, monkeypatch: pytest.MonkeyPatch
) -> None:
    found = gateway(monkeypatch, direct(relayed.port, "subscription"))
    status, raw = post(api_port, OPENAI, {**RESPONSES, "model": "gpt-other"})
    assert (status, error(raw)["code"]) == (400, "model_not_allowed")
    assert relayed.seen == []
    # journaled as the gateway's own refusal, like the first program's `model_not_allowed` (`Gateway._admit`)
    [(kind, usage, sid)] = found.journaled
    assert (kind, sid, usage["model"], usage["status"]) == ("usage", SESSION_ID, "gpt-other", 400)
    assert (usage["gateway_refusal"], usage["context_window_tokens"]) == (True, 0)


def test_the_direct_form_journals_an_unreachable_provider_as_its_own_answer(
    api_port: int, session: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Like the first program's gateway (``Gateway._send``): the ``502`` of a provider it could not reach is its own
    answer, journaled with ``gateway_refusal`` - no answer of the provider about the access."""
    gone = Relayed()
    port = gone.port
    gone.close()
    found = gateway(monkeypatch, direct(port, "api_key"))
    status, raw = post(api_port, OPENAI, RESPONSES, SENT)
    assert (status, error(raw)["code"]) == (502, "unavailable")
    [(kind, usage, sid)] = found.journaled
    assert (kind, sid, usage["status"], usage["gateway_refusal"]) == ("usage", SESSION_ID, 502, True)
    assert usage["response_bytes"] == len(raw)
    assert found.slots.free == 4  # the slot came back


def opened_connections(monkeypatch: pytest.MonkeyPatch) -> list[http.client.HTTPConnection]:
    """The real connections the gateway opens (``relay_gateway._connect`` unchanged), kept to see that each one was
    closed (``sock`` is None after ``close()``)."""
    opened: list[http.client.HTTPConnection] = []
    connect = relay_gateway._connect

    def spy(credential: Credential) -> http.client.HTTPConnection:
        connection = connect(credential)
        opened.append(connection)
        return connection

    monkeypatch.setattr(relay_gateway, "_connect", spy)
    return opened


@pytest.mark.parametrize("form", ["direct", "relay"])
@pytest.mark.parametrize("reply", [b"", b"garbled\r\n\r\n"], ids=["hang-up", "no-status-line"])
def test_an_upstream_that_breaks_after_the_connect_is_unavailable_and_its_connection_closed(
    *, api_port: int, session: Session, relayed: Relayed, monkeypatch: pytest.MonkeyPatch, form: str, reply: bytes
) -> None:
    """The upstream accepts the connection and drops it without an HTTP answer, so the connect succeeds and the request
    breaks after it (``getresponse``), unlike an unreachable upstream whose connect fails. The gateway closes its
    connection - ``http.client`` closes it itself only on a connection error, not on a line that is no HTTP status
    line - and answers ``502 unavailable``: in both forms of the second program it journals one ``usage`` record as
    its own answer and gives its model-request slot back."""
    relayed.broken = reply
    opened = opened_connections(monkeypatch)
    credential = direct(relayed.port, "api_key") if form == "direct" else provisioning(relayed.port, "openai-responses")
    found = gateway(monkeypatch, credential)
    status, raw = post(api_port, OPENAI, RESPONSES, SENT)
    assert (status, error(raw)["code"]) == (502, "unavailable")
    assert len(relayed.seen) == 1  # the request reached the upstream: the connect itself succeeded
    assert [connection.sock for connection in opened] == [None]  # closed
    expected = "The central model relay" if form == "relay" else "The model provider"
    assert error(raw)["message"] == f"{expected} could not be reached."
    [(kind, usage, sid)] = found.journaled
    assert (kind, sid, usage["status"], usage["gateway_refusal"]) == ("usage", SESSION_ID, 502, True)
    assert usage["response_bytes"] == len(raw)
    assert (found.slots.taken, found.slots.given, found.slots.free) == (1, 1, 4)  # the slot came back


@pytest.mark.parametrize(
    ("changes", "pointer"),
    [
        ({"wire": "gemini"}, "/wire"),
        ({"relay": True}, "/wire"),
        ({"auth_header": "x-api-key", "auth_value": PROGRAM_KEY}, "/auth_header"),
        ({"auth_value": PROGRAM_KEY}, "/auth_header"),
    ],
)
def test_a_direct_form_out_of_shape_is_refused(changes: dict[str, Any], pointer: str) -> None:
    from agent_guest.gateway_credentials import CredentialInvalid  # noqa: PLC0415

    body = {
        "upstream_base_url": "https://api.provider.example",
        "auth_header": "authorization",
        "auth_value": f"Bearer {PROGRAM_KEY}",
        "extra_headers": [],
        "wire": "openai-responses",
        "access": "api_key",
        "models_allowed": [],
        **changes,
    }
    with pytest.raises(CredentialInvalid) as invalid:
        parse_credential(body)
    assert invalid.value.pointer == pointer


def test_the_first_programs_route_never_sends_a_direct_form_of_another_wire() -> None:
    """Defence in depth behind the credential route's ``/wire`` check: the Messages route refuses such a credential
    (``503``) before it would connect anywhere."""
    from agent_guest.gateway import Gateway, _Call, _Refusal  # noqa: PLC0415

    found = Gateway.__new__(Gateway)
    call = _Call(SESSION_ID, "gpt-6-codex", b"{}", record_usage=False)
    with pytest.raises(_Refusal) as refused:
        found._admit(call, (direct(9, "api_key"), 0.0))
    answer = refused.value.response
    assert answer.status == 503
    assert isinstance(answer.body, bytes)
    assert PROGRAM_KEY.encode() not in answer.body


def test_the_routes_answer_unavailable_when_the_control_process_is_gone() -> None:
    def gone() -> Response:
        raise ApiSockError("gone")

    answer = model_routes._relayed(gone)
    assert (answer.status, json.loads(answer.body)["error"]["code"]) == (503, "unavailable")  # type: ignore[arg-type]
