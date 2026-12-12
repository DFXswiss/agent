"""The gateway routes of the relay-only families (``agent_guest.relay_gateway``, ADR-1027, ADR-538 section 3).

The model traffic of the further agent programs reaches only the central model relay: a fake relay on loopback stands
in for it; no provider and no network. Without a relay credential every request is ``503 combination_unavailable``
detail ``relay`` - the state of every guest of this stand, which has no boot key.
"""

from __future__ import annotations

import http.client
import http.server
import json
import threading
from collections.abc import Callable, Iterator
from dataclasses import replace
from typing import Any

import pytest

from agent_guest import relay
from agent_guest.api_routes import model as model_routes
from agent_guest.apisock import ApiSockError, AuthLimited
from agent_guest.control import ControlContext
from agent_guest.relay_gateway import RelayGateway, RelayStore, relay_gateway_for, relay_token
from agent_guest.server import ApiHttpServer
from agent_guest.state import Session
from tests.platform.guest.conftest import SESSION_ID, SESSION_TOKEN

GRANT = "grant-token-for-tests-0123456789"
OPENAI = "/model/openai/v1/responses"
GOOGLE = "/model/google/v1beta/models/gemini-4-neon:streamGenerateContent?alt=sse&key=dropped"
RESPONSES = {"model": "gpt-6-codex", "store": False, "stream": True, "input": "hi"}


class FakeRelay:
    """A loopback HTTP server that records what reaches it and answers an event stream."""

    def __init__(self) -> None:
        self.seen: list[tuple[str, dict[str, str], bytes]] = []
        seen = self.seen

        class Handler(http.server.BaseHTTPRequestHandler):
            def do_POST(self) -> None:  # noqa: N802 - the name http.server calls
                body = self.rfile.read(int(self.headers["Content-Length"]))
                seen.append((self.path, {k.lower(): v for k, v in self.headers.items()}, body))
                answer = b"data: {\"ok\":true}\n\n"
                self.send_response(200)
                self.send_header("Content-Type", "text/event-stream")
                self.send_header("Content-Length", str(len(answer)))
                self.end_headers()
                self.wfile.write(answer)

            def log_message(self, *args: Any) -> None:
                return

        self.server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()

    @property
    def url(self) -> str:
        return f"http://127.0.0.1:{self.server.server_address[1]}/relay"

    def close(self) -> None:
        self.server.shutdown()
        self.server.server_close()


@pytest.fixture
def fake_relay() -> Iterator[FakeRelay]:
    started = FakeRelay()
    yield started
    started.close()


class Opener:
    def open(self, sealed: str, session_id: str) -> str:
        return GRANT


def credential(url: str, family: str, models: dict[str, int]) -> relay.RelayCredential:
    body = {
        "relay_url": url,
        "sealed_grant": "c2VhbGVkLWdyYW50LWZvci10ZXN0cw",
        "access": "subscription",
        "models_allowed": [{"model_id": name, "context_window": size} for name, size in models.items()],
    }
    return relay.parse_relay(body, family, SESSION_ID, Opener())


@pytest.fixture
def gateway(api_server: ApiHttpServer) -> RelayGateway:
    config = api_server.context.config
    return relay_gateway_for(api_server.context.control, config.peer_table, fail_open=False)


def post(port: int, target: str, body: object, headers: dict[str, str] | None = None) -> tuple[int, Any, bytes]:
    connection = http.client.HTTPConnection("127.0.0.1", port, timeout=30)
    try:
        sent = {"Content-Type": "application/json", **(headers or {"Authorization": f"Bearer {SESSION_TOKEN}"})}
        data = body if isinstance(body, bytes) else json.dumps(body).encode()
        connection.request("POST", target, body=data, headers=sent)
        response = connection.getresponse()
        return response.status, response.headers, response.read()
    finally:
        connection.close()


def error(raw: bytes) -> dict[str, Any]:
    return json.loads(raw)["error"]


def test_without_a_relay_credential_both_routes_are_combination_unavailable_relay(
    api_port: int, session: Session, gateway: RelayGateway
) -> None:
    for target, body in ((OPENAI, RESPONSES), (GOOGLE, {"contents": []})):
        status, _, raw = post(api_port, target, body)
        assert status == 503
        assert error(raw)["code"] == "combination_unavailable" and error(raw)["detail"] == "relay"


def test_a_responses_request_reaches_only_the_relay_with_the_grant_instead_of_the_session_token(
    api_port: int, session: Session, gateway: RelayGateway, fake_relay: FakeRelay
) -> None:
    gateway.store.provide(SESSION_ID, credential(fake_relay.url, "openai", {"gpt-6-codex": 400_000}))
    status, headers, raw = post(api_port, OPENAI, RESPONSES)
    assert (status, headers["Content-Type"], raw) == (200, "text/event-stream", b'data: {"ok":true}\n\n')
    [(path, sent, body)] = fake_relay.seen
    assert path == "/relay/openai/v1/responses"
    assert sent["authorization"] == f"Bearer {GRANT}" and sent["x-agent-relay-family"] == "openai"
    assert SESSION_TOKEN not in json.dumps(sent) and json.loads(body) == RESPONSES
    assert sent["accept-encoding"] == "identity"


def test_a_google_request_takes_the_model_from_the_path_and_passes_only_alt(
    api_port: int, session: Session, gateway: RelayGateway, fake_relay: FakeRelay
) -> None:
    gateway.store.provide(SESSION_ID, credential(fake_relay.url, "google", {"gemini-4-neon": 1_000_000}))
    status, _, _ = post(api_port, GOOGLE, {"contents": []}, {"x-goog-api-key": SESSION_TOKEN})
    assert status == 200
    [(path, sent, _)] = fake_relay.seen
    assert path == "/relay/google/v1beta/models/gemini-4-neon:streamGenerateContent?alt=sse"
    assert "x-goog-api-key" not in sent and sent["authorization"] == f"Bearer {GRANT}"


def test_a_session_reaches_only_its_own_family(
    api_port: int, session: Session, gateway: RelayGateway, fake_relay: FakeRelay
) -> None:
    gateway.store.provide(SESSION_ID, credential(fake_relay.url, "google", {"gpt-6-codex": 1}))
    status, _, raw = post(api_port, OPENAI, RESPONSES)
    assert (status, error(raw)["code"]) == (403, "family_mismatch")
    assert fake_relay.seen == []


@pytest.mark.parametrize(
    ("target", "body", "status", "code"),
    [
        (OPENAI, {**RESPONSES, "model": "gpt-other"}, 400, "model_not_allowed"),
        (OPENAI, {**RESPONSES, "store": True}, 400, "request_invalid"),
        (OPENAI, {k: v for k, v in RESPONSES.items() if k != "stream"}, 400, "request_invalid"),
        (OPENAI, {"store": False, "stream": True}, 400, "request_invalid"),
        (OPENAI, b"not json", 400, "request_invalid"),
        (OPENAI, [1], 400, "request_invalid"),
    ],
)
def test_requests_outside_the_rules_never_reach_the_relay(
    *,
    api_port: int,
    session: Session,
    gateway: RelayGateway,
    fake_relay: FakeRelay,
    target: str,
    body: object,
    status: int,
    code: str,
) -> None:
    gateway.store.provide(SESSION_ID, credential(fake_relay.url, "openai", {"gpt-6-codex": 1}))
    answer, _, raw = post(api_port, target, body)
    assert (answer, error(raw)["code"]) == (status, code)
    assert fake_relay.seen == []


@pytest.mark.parametrize(
    "target",
    ["/model/google/v1beta/models/gemini-4-neon:deleteEverything", "/model/google/v1/models/gemini-4-neon:generateContent"],
)
def test_an_unknown_google_route_is_not_found(
    api_port: int, session: Session, gateway: RelayGateway, fake_relay: FakeRelay, target: str
) -> None:
    gateway.store.provide(SESSION_ID, credential(fake_relay.url, "google", {"gemini-4-neon": 1}))
    status, _, raw = post(api_port, target, {})
    assert (status, error(raw)["code"]) == (404, "not_found")


def test_a_google_model_outside_the_allow_list_is_refused(
    api_port: int, session: Session, gateway: RelayGateway, fake_relay: FakeRelay
) -> None:
    gateway.store.provide(SESSION_ID, credential(fake_relay.url, "google", {"gemini-4-neon": 1}))
    status, _, raw = post(api_port, GOOGLE.replace("gemini-4-neon", "gemini-x"), {})
    assert (status, error(raw)["code"]) == (400, "model_not_allowed")


def test_outside_a_confirmed_turn_nothing_is_forwarded(
    api_port: int, context: ControlContext, session: Session, gateway: RelayGateway, fake_relay: FakeRelay
) -> None:
    context.state.save_session(replace(session, state="idle"))
    gateway.store.provide(SESSION_ID, credential(fake_relay.url, "openai", {"gpt-6-codex": 1}))
    status, _, raw = post(api_port, OPENAI, RESPONSES)
    assert (status, error(raw)["code"]) == (403, "turn_unconfirmed")
    assert fake_relay.seen == []


@pytest.mark.parametrize(
    "headers",
    [
        {},
        {"Authorization": "Bearer wrong-token-0123456789abcdef"},
        {"Authorization": "Basic abc"},
        {"Authorization": f"Bearer {SESSION_TOKEN}", "x-goog-api-key": "other-token-0123456789abcd"},
    ],
)
def test_without_the_session_token_the_answer_is_unauthorized(
    api_port: int, session: Session, gateway: RelayGateway, headers: dict[str, str]
) -> None:
    status, _, raw = post(api_port, OPENAI, RESPONSES, headers or {"X-None": "1"})
    assert (status, error(raw)["code"]) == (401, "unauthorized")


def test_an_unreachable_relay_is_relay_unreachable(api_port: int, session: Session, gateway: RelayGateway) -> None:
    gateway.store.provide(SESSION_ID, credential("http://127.0.0.1:9/relay", "openai", {"gpt-6-codex": 1}))
    status, _, raw = post(api_port, OPENAI, RESPONSES)
    assert (status, error(raw)["code"]) == (502, "relay_unreachable")


def test_the_store_takes_nothing_but_relay_credentials_and_drops_ended_sessions(fake_relay: FakeRelay) -> None:
    store = RelayStore()
    with pytest.raises(TypeError):
        store.provide(SESSION_ID, {"auth_value": "Bearer sk-plaintext"})  # type: ignore[arg-type]
    store.provide(SESSION_ID, credential(fake_relay.url, "openai", {"m": 1}))
    store.retain({"other"})
    assert store.lookup(SESSION_ID) is None


def test_relay_token_takes_exactly_one_distinct_value() -> None:
    def headers(*pairs: tuple[str, str]) -> Any:
        message = http.client.HTTPMessage()
        for name, value in pairs:
            message[name] = value
        return message

    assert relay_token(headers(("Authorization", "Bearer a"), ("x-api-key", "a"))) == "a"
    assert relay_token(headers(("x-goog-api-key", "b"))) == "b"
    assert relay_token(headers(("x-api-key", "a"), ("x-api-key", "a"))) is None
    assert relay_token(headers(("Authorization", "Bearer a"), ("Authorization", "Bearer a"))) is None
    assert relay_token(headers(("Authorization", "Bearer  "))) is None
    assert relay_token(headers(("x-api-key", " "))) is None


class Control:
    def __init__(self, session: object = None, turn: object = None, limited: bool = False) -> None:
        self.session, self.turn, self.limited = session, turn, limited

    def resolve_session(self, token: object, uid: object) -> object:
        if self.limited:
            raise AuthLimited(7)
        return self.session

    def call(self, op: str, args: object) -> object:
        if isinstance(self.turn, Exception):
            raise self.turn
        return self.turn


def test_a_rate_limited_uid_and_a_failing_turn_check_are_refused() -> None:
    from agent_guest.routing import Request

    def request() -> Request:
        message = http.client.HTTPMessage()
        message["Authorization"] = "Bearer x"
        return Request("POST", OPENAI, {}, message)

    limited = RelayGateway(Control(limited=True))  # type: ignore[arg-type]
    assert limited.forward(request(), "openai", "/v1/responses").status == 429
    failing = RelayGateway(Control(session={"id": SESSION_ID}, turn=ApiSockError("down")))  # type: ignore[arg-type]
    with pytest.raises(Exception, match="turn_unconfirmed"):
        try:
            failing._gate(SESSION_ID)
        except Exception as refused:
            raise Exception(json.loads(refused.response.body)["error"]["code"]) from None  # type: ignore[attr-defined]
    RelayGateway(Control(), fail_open=True)._gate(SESSION_ID)  # type: ignore[arg-type]


def test_the_routes_answer_unavailable_when_the_control_process_is_gone(monkeypatch: pytest.MonkeyPatch) -> None:
    def gone() -> Any:
        raise ApiSockError("gone")

    answer = model_routes._relayed(gone)
    assert (answer.status, json.loads(answer.body)["error"]["code"]) == (503, "unavailable")  # type: ignore[arg-type]


def test_one_gateway_per_control_client() -> None:
    control: Callable[[], None] = lambda: None  # noqa: E731 - any object stands for a client
    assert relay_gateway_for(control) is relay_gateway_for(control)  # type: ignore[arg-type]
    assert relay_gateway_for(control) is not relay_gateway_for(control, fail_open=True)  # type: ignore[arg-type]
