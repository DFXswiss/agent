"""The gateway routes of the further programs' families (``agent_guest.relay_gateway``, ADR-1027 sections 7 and 9).

A checked request goes only to the central model relay (``through_relay``, the relay form of ADR-538 section 3a):
with the session grant as its one credential header, the body unchanged, the answer streamed back. Without a relay
provisioning - none, or a plaintext one - it ends ``503 combination_unavailable`` detail ``relay`` and nothing leaves
the VM. A recording ``FORWARD`` shows what the relay upstream gets; a local relay double what goes over the wire.
"""

from __future__ import annotations

import http.client
import json
import threading
from collections.abc import Iterator
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any

import pytest

from agent_guest import relay_gateway
from agent_guest.api_routes import model as model_routes
from agent_guest.apisock import ApiSockError, AuthLimited
from agent_guest.gateway_credentials import Credential, parse_credential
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
        owner = self

        class Handler(BaseHTTPRequestHandler):
            def do_POST(self) -> None:
                body = self.rfile.read(int(self.headers["Content-Length"]))
                owner.seen.append((self.path, {name.lower(): value for name, value in self.headers.items()}, body))
                answer = b'data: {"type":"response.completed"}\n\n'
                self.send_response(200)
                self.send_header("Content-Type", "text/event-stream")
                self.send_header("Content-Length", str(len(answer)))
                self.send_header("x-request-id", "req_1")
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


class Provisioned:
    """The API process's gateway as ``through_relay`` uses it: the session's current provisioning."""

    def __init__(self, credential: Credential | None) -> None:
        self.credential = credential
        self.asked: list[str] = []

    def provisioned(self, session_id: str) -> tuple[Credential, float] | None:
        self.asked.append(session_id)
        return None if self.credential is None else (self.credential, 0.0)


def gateway(monkeypatch: pytest.MonkeyPatch, credential: Credential | None) -> Provisioned:
    found = Provisioned(credential)
    monkeypatch.setattr(relay_gateway, "gateway_for", lambda _control, _table="": found)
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
    """No provisioning, or one that is not the relay form: nothing leaves the VM - there is no other upstream."""
    gateway(monkeypatch, None if credential == "none" else provisioning(relayed.port, "openai-responses", relay=False))
    for target, body in ((OPENAI, RESPONSES), (GOOGLE, {"contents": []})):
        status, raw = post(api_port, target, body)
        assert status == 503
        assert error(raw)["code"] == "combination_unavailable"
        assert error(raw)["detail"] == "relay"
    assert relayed.seen == []


def test_a_model_outside_the_provisioning_never_reaches_the_relay(
    api_port: int, session: Session, relayed: Relayed, monkeypatch: pytest.MonkeyPatch
) -> None:
    gateway(monkeypatch, provisioning(relayed.port, "openai-responses"))
    status, raw = post(api_port, OPENAI, {**RESPONSES, "model": "gpt-other"})
    assert (status, error(raw)["code"]) == (400, "model_not_allowed")
    assert relayed.seen == []


def test_an_unreachable_relay_is_unavailable(api_port: int, session: Session, monkeypatch: pytest.MonkeyPatch) -> None:
    gone = Relayed()
    port = gone.port
    gone.close()
    gateway(monkeypatch, provisioning(port, "openai-responses"))
    status, raw = post(api_port, OPENAI, RESPONSES)
    assert (status, error(raw)["code"]) == (502, "unavailable")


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


def test_the_routes_answer_unavailable_when_the_control_process_is_gone() -> None:
    def gone() -> Response:
        raise ApiSockError("gone")

    answer = model_routes._relayed(gone)
    assert (answer.status, json.loads(answer.body)["error"]["code"]) == (503, "unavailable")  # type: ignore[arg-type]
