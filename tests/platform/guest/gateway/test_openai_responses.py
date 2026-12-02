"""The OpenAI Responses wire of the peer-bound model gateway (GST-04, ADR-010)."""

from __future__ import annotations

import http.client
import json
import socket
import threading
from dataclasses import replace
from typing import Any

import pytest

from agent_guest.control import ControlContext
from agent_guest.gateway import Gateway
from agent_guest.gateway_credentials import OPENAI_ORIGIN, OPENAI_RESPONSES
from agent_guest.state import Session
from tests.platform.guest.conftest import SESSION_ID, SESSION_TOKEN, ControlClient
from tests.platform.guest.gateway.conftest import (
    KINDS,
    OPUS,
    SECRETS,
    Api,
    all_journal_text,
    credential_body,
    journal_bodies,
)

MODEL = "gpt-5.2-codex"
RESPONSES = "/model/v1/responses"


def request_body(**change: Any) -> dict[str, Any]:
    return {
        "model": MODEL,
        "store": False,
        "stream": True,
        "input": [{"role": "user", "content": "Hi"}],
        **change,
    }


class OpenAIUpstream:
    """One raw stdlib HTTP upstream; production policy remains pinned to ``OPENAI_ORIGIN``."""

    def __init__(self, status: int, body: bytes, headers: list[tuple[str, str]] | None = None) -> None:
        self.status = status
        self.body = body
        self.headers = headers or [("Content-Type", "text/event-stream"), ("x-request-id", "req_openai_1")]
        self.request = b""
        self.listener = socket.create_server(("127.0.0.1", 0))
        self.thread = threading.Thread(target=self._serve, daemon=True)
        self.thread.start()

    @property
    def port(self) -> int:
        return int(self.listener.getsockname()[1])

    def connect(self) -> http.client.HTTPConnection:
        connection = http.client.HTTPConnection("127.0.0.1", self.port, timeout=10)
        connection.connect()
        assert connection.sock is not None
        connection.sock.settimeout(10)
        return connection

    def close(self) -> None:
        self.listener.close()
        self.thread.join(10)

    def _serve(self) -> None:
        try:
            connection, _ = self.listener.accept()
        except OSError:
            return
        with connection:
            data = b""
            while b"\r\n\r\n" not in data:
                data += connection.recv(65536)
            head, _, body = data.partition(b"\r\n\r\n")
            length_line = next(line for line in head.split(b"\r\n") if line.lower().startswith(b"content-length:"))
            length = int(length_line.split(b":", 1)[1])
            while len(body) < length:
                body += connection.recv(65536)
            self.request = head + b"\r\n\r\n" + body
            phrase = b"OK" if self.status < 300 else b"Found" if self.status < 400 else b"Error"
            response_headers = [*self.headers, ("Content-Length", str(len(self.body))), ("Connection", "close")]
            encoded = b"".join(f"{name}: {value}\r\n".encode() for name, value in response_headers)
            connection.sendall(
                b"HTTP/1.1 " + str(self.status).encode() + b" " + phrase + b"\r\n" + encoded + b"\r\n" + self.body
            )


def sse(event: dict[str, Any]) -> bytes:
    return f"event: {event['type']}\ndata: {json.dumps(event)}\n\n".encode()


def provision_openai(control_client: ControlClient, kind: str = "api_key") -> None:
    body = credential_body(kind, OPENAI_ORIGIN, models={MODEL: 400_000}, wire_api=OPENAI_RESPONSES)
    reply = control_client.request("PUT", f"/v1/sessions/{SESSION_ID}/credential", body)
    assert (reply.status, reply.json()) == (200, {})


def use_upstream(monkeypatch: pytest.MonkeyPatch, upstream: OpenAIUpstream) -> None:
    monkeypatch.setattr(Gateway, "_connect", lambda self, credential: upstream.connect())


@pytest.mark.parametrize("kind", ["api_key", "subscription"])
def test_streamed_response_uses_the_pinned_transport_and_journals_completed_usage(
    kind: str,
    *,
    monkeypatch: pytest.MonkeyPatch,
    control_client: ControlClient,
    api: Api,
    context: ControlContext,
    session: Session,
) -> None:
    completed = {
        "type": "response.completed",
        "response": {
            "id": "resp_synthetic",
            "usage": {
                "input_tokens": 12,
                "input_tokens_details": {"cached_tokens": 5},
                "output_tokens": 7,
                "output_tokens_details": {"reasoning_tokens": 3},
            },
        },
    }
    upstream = OpenAIUpstream(200, sse({"type": "response.created", "response": {}}) + sse(completed))
    try:
        use_upstream(monkeypatch, upstream)
        provision_openai(control_client, kind)
        answer = api.request(
            "POST",
            RESPONSES,
            request_body(),
            headers={
                "OpenAI-Organization": "tenant-chosen-by-session",
                "OpenAI-Project": "project-chosen-by-session",
                "Cookie": "session=cookie",
                "Connection": "x-hop",
                "X-Hop": "secret-hop-value",
            },
        )
        assert (answer.status, answer.body) == (200, upstream.body)
        head, _, sent_body = upstream.request.partition(b"\r\n\r\n")
        lines = head.decode().split("\r\n")
        assert lines[0] == "POST /v1/responses HTTP/1.1"
        sent_headers = {name.lower(): value.strip() for name, value in (line.split(":", 1) for line in lines[1:])}
        assert set(sent_headers) == {
            "host",
            "authorization",
            "content-type",
            "accept",
            "accept-encoding",
            "content-length",
        }
        assert sent_headers["authorization"] == f"Bearer {KINDS[kind][1]}"
        assert sent_headers["content-type"] == "application/json"
        assert sent_headers["accept"] == "text/event-stream"
        assert sent_headers["accept-encoding"] == "identity"
        assert not {"openai-organization", "openai-project", "cookie", "x-hop", "x-api-key"} & sent_headers.keys()
        assert json.loads(sent_body) == request_body()
        [usage] = [body for owner, body in journal_bodies(context, "usage") if owner == SESSION_ID]
        assert usage == {
            "request_id": "req_openai_1",
            "model": MODEL,
            "input_tokens": 7,
            "output_tokens": 7,
            "cache_read_tokens": 5,
            "cache_write_tokens": 0,
            "thinking_tokens": 3,
            "context_window_tokens": 400_000,
            "request_bytes": len(json.dumps(request_body()).encode()),
            "response_bytes": len(upstream.body),
            "status": 200,
        }
        journal = all_journal_text(context)
        for secret in (
            *SECRETS,
            SESSION_TOKEN,
            "tenant-chosen-by-session",
            "project-chosen-by-session",
            "session=cookie",
            "secret-hop-value",
        ):
            assert secret not in journal
    finally:
        upstream.close()


@pytest.mark.parametrize(
    "change",
    [
        {"store": True},
        {"stream": False},
        {"input": []},
        {"input": "local text"},
        {"previous_response_id": "resp_previous"},
        {"background": False},
        {"provider": {"only": ["other"]}},
    ],
)
def test_protocol_and_routing_overrides_are_refused_before_network(
    change: dict[str, Any], control_client: ControlClient, api: Api, session: Session
) -> None:
    provision_openai(control_client)
    answer = api.request("POST", RESPONSES, request_body(**change))
    assert (answer.status, answer.json()["error"]["type"]) == (400, "invalid_request_error")


@pytest.mark.parametrize("missing", ["store", "stream"])
def test_required_streaming_flags_cannot_be_omitted(
    missing: str, control_client: ControlClient, api: Api, session: Session
) -> None:
    provision_openai(control_client)
    body = request_body()
    del body[missing]
    answer = api.request("POST", RESPONSES, body)
    assert (answer.status, answer.json()["error"]["code"]) == (400, "invalid_request_error")


@pytest.mark.parametrize("body", [{}, [], "not an object"])
def test_body_shape_refusals_are_openai_shaped(
    body: object, control_client: ControlClient, api: Api, session: Session
) -> None:
    provision_openai(control_client)
    answer = api.request("POST", RESPONSES, body)
    assert (answer.status, answer.json()["error"]["code"]) == (400, "invalid_request_error")


def test_query_is_refused_and_a_redirect_is_not_followed(
    monkeypatch: pytest.MonkeyPatch, control_client: ControlClient, api: Api, session: Session
) -> None:
    provision_openai(control_client)
    refused = api.request("POST", RESPONSES + "?tenant=chosen", request_body())
    assert (refused.status, refused.json()["error"]["code"]) == (400, "invalid_request_error")
    upstream = OpenAIUpstream(302, b"", [("Location", "https://example.invalid/stolen")])
    try:
        use_upstream(monkeypatch, upstream)
        answer = api.request("POST", RESPONSES, request_body())
        assert answer.status == 302
        assert answer.headers["Location"] == "https://example.invalid/stolen"
        assert upstream.request.startswith(b"POST /v1/responses HTTP/1.1\r\n")
    finally:
        upstream.close()


def test_responses_requires_a_confirmed_turn_even_without_tools(
    control_client: ControlClient, api: Api, context: ControlContext, session: Session
) -> None:
    provision_openai(control_client)
    context.state.save_session(replace(session, state="idle"))
    answer = api.request("POST", RESPONSES, request_body())
    assert (answer.status, answer.json()["error"]["type"]) == (403, "permission_error")
    assert (SESSION_ID, {"code": "turn_unconfirmed"}) in journal_bodies(context, "guest.error")


def test_model_auth_and_wire_mismatches_are_openai_shaped(
    control_client: ControlClient, api: Api, session: Session
) -> None:
    provision_openai(control_client)
    denied = api.request("POST", RESPONSES, request_body(model="gpt-not-allowed"))
    assert (denied.status, denied.json()["error"]["code"]) == (400, "model_not_allowed")
    assert not any(secret.encode() in denied.body for secret in SECRETS)
    unauthenticated = api.request("POST", RESPONSES, request_body(), token=None)
    assert (unauthenticated.status, unauthenticated.json()["error"]["type"]) == (401, "authentication_error")
    conflicting = api.request("POST", RESPONSES, request_body(), headers={"x-api-key": "another-session-token"})
    assert (conflicting.status, conflicting.json()["error"]["type"]) == (401, "authentication_error")
    legacy = api.request("POST", "/model/v1/messages", {"model": MODEL, "messages": []})
    assert (legacy.status, legacy.json()["error"]["type"]) == (400, "wire_api_mismatch")

    legacy_body = credential_body("api_key", "https://api.anthropic.example", models={OPUS: 1000})
    reply = control_client.request("PUT", f"/v1/sessions/{SESSION_ID}/credential", legacy_body)
    assert reply.status == 200
    wrong_wire = api.request("POST", RESPONSES, request_body(model=OPUS))
    assert (wrong_wire.status, wrong_wire.json()["error"]["code"]) == (400, "wire_api_mismatch")


def test_withdrawal_replaces_an_openai_credential_already_held_by_the_active_gateway(
    control_client: ControlClient, api: Api, session: Session
) -> None:
    provision_openai(control_client)
    first = api.request("POST", RESPONSES, request_body(model="gpt-not-allowed"))
    assert (first.status, first.json()["error"]["code"]) == (400, "model_not_allowed")

    withdrawn = credential_body("api_key", OPENAI_ORIGIN, models={}, wire_api=OPENAI_RESPONSES)
    withdrawn["auth_value"] = "Bearer withdrawn"
    reply = control_client.request("PUT", f"/v1/sessions/{SESSION_ID}/credential", withdrawn)
    assert (reply.status, reply.json()) == (200, {})
    refused = api.request("POST", RESPONSES, request_body())
    assert (refused.status, refused.json()["error"]["code"]) == (400, "model_not_allowed")


def test_wrong_method_uses_the_openai_error_shape(api: Api, session: Session) -> None:
    answer = api.request("GET", RESPONSES)
    assert (answer.status, answer.json()["error"]["code"]) == (404, "not_found_error")
