"""The gateway routes of the further programs' families (``agent_guest.relay_gateway``, ADR-1027 sections 7 and 9).

The relay upstream is pull request #1030's; until it is connected every checked request ends ``503
combination_unavailable`` detail ``relay`` and nothing leaves the VM. A recording ``FORWARD`` shows what #1030 gets.
"""

from __future__ import annotations

import http.client
import json
from collections.abc import Iterator
from typing import Any

import pytest

from agent_guest import relay_gateway
from agent_guest.api_routes import model as model_routes
from agent_guest.apisock import ApiSockError, AuthLimited
from agent_guest.routing import Request, Response, json_response
from agent_guest.state import Session
from agent_guest.wires import wire_for
from tests.platform.guest.conftest import SESSION_ID, SESSION_TOKEN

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
    return json.loads(raw)["error"]


@pytest.fixture
def recorded(monkeypatch: pytest.MonkeyPatch) -> Iterator[list[tuple[Any, ...]]]:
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


def test_without_the_relay_upstream_both_routes_are_combination_unavailable_relay(
    api_port: int, session: Session
) -> None:
    for target, body in ((OPENAI, RESPONSES), (GOOGLE, {"contents": []})):
        status, raw = post(api_port, target, body)
        assert status == 503
        assert error(raw)["code"] == "combination_unavailable"
        assert error(raw)["detail"] == "relay"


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
