"""U-RUN-relay (ADR-538 sections 3 and 3a): the HTTP side of the central model relay against a provider double on
loopback - every answer form (JSON, server-sent events streamed as they arrive, errors, used-up quota, a refused
model, a provider that cannot be reached), the grant check, the route check, an order without an access, and the
reports of what the provider answered."""

from __future__ import annotations

import base64
import http.client
import json
import socket
import threading
import time
from collections.abc import Callable, Iterator
from dataclasses import dataclass, field
from datetime import UTC, datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any

import pytest

from agent_guest.gateway_credentials import NO_SUBSCRIPTION, SUBSCRIPTION_HEADER
from agent_runner.relay import book as books
from agent_runner.relay import families, grants, server

SESSION = "01a269d0-0000-7000-8000-000000000001"
GRANT = "01a269d0-0000-7000-8000-000000000005"
OWNER = "01a269d0-0000-7000-8000-000000000006"
TOKEN = bytes(range(32))
BEARER = "Bearer " + "AAECAwQFBgcICQoLDA0ODxAREhMUFRYXGBkaGxwdHh8"
SECRET = "test-oauth-token-TOKENMARKER-relay"
NOW = datetime(2026, 12, 12, 12, 0, tzinfo=UTC)


@dataclass
class Provider:
    """The provider double: what it answers next and what it received."""

    answer: Callable[[BaseHTTPRequestHandler], None] | None = None
    received: list[tuple[str, dict[str, str], bytes]] = field(default_factory=list)


def json_answer(
    status: int, body: Any, headers: dict[str, str] | None = None
) -> Callable[[BaseHTTPRequestHandler], None]:
    def send(handler: BaseHTTPRequestHandler) -> None:
        payload = json.dumps(body).encode()
        handler.send_response(status)
        handler.send_header("Content-Type", "application/json")
        handler.send_header("Content-Length", str(len(payload)))
        handler.send_header("request-id", "req_1")
        for name, value in (headers or {}).items():
            handler.send_header(name, value)
        handler.end_headers()
        handler.wfile.write(payload)

    return send


def stream_answer(events: list[bytes], pause: float = 0.0) -> Callable[[BaseHTTPRequestHandler], None]:
    def send(handler: BaseHTTPRequestHandler) -> None:
        handler.send_response(200)
        handler.send_header("Content-Type", "text/event-stream")
        handler.send_header("Connection", "close")
        handler.end_headers()
        for event in events:
            handler.wfile.write(event)
            handler.wfile.flush()
            time.sleep(pause)
        handler.close_connection = True

    return send


@pytest.fixture
def provider() -> Iterator[tuple[Provider, str]]:
    found = Provider()

    class Handler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def do_POST(self) -> None:
            body = self.rfile.read(int(self.headers.get("Content-Length", "0")))
            found.received.append((self.path, {name.lower(): value for name, value in self.headers.items()}, body))
            assert found.answer is not None
            found.answer(self)

        def log_message(self, format: str, *args: Any) -> None:
            del format, args

    http_server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=http_server.serve_forever, daemon=True)
    thread.start()
    yield found, f"http://127.0.0.1:{http_server.server_address[1]}/upstream"
    http_server.shutdown()
    http_server.server_close()


@dataclass
class Rig:
    book: books.Book
    reports: books.Reports
    port: int
    lines: list[str]

    def post(
        self, path: str, body: bytes, *, bearer: str | None = BEARER, headers: dict[str, str] | None = None
    ) -> tuple[int, dict[str, str], bytes]:
        connection = http.client.HTTPConnection("127.0.0.1", self.port, timeout=10)
        sent = {"Content-Type": "application/json", **(headers or {})}
        if bearer is not None:
            sent["Authorization"] = bearer
        connection.request("POST", path, body=body, headers=sent)
        answer = connection.getresponse()
        data = answer.read()
        connection.close()
        return answer.status, {name.lower(): value for name, value in answer.getheaders()}, data


def reports_of(rig: Rig, *, settle: float = 0.5) -> list[books.Observation]:
    """What the relay reported: it reports after the answer ended, so the client may read the answer first; waits
    until a report is there or `settle` seconds passed."""
    deadline = time.monotonic() + settle
    found = rig.reports.take()
    while not found and time.monotonic() < deadline:
        time.sleep(0.01)
        found = rig.reports.take()
    return found


def served(upstream: str | None, **over: Any) -> books.Served:
    claude = families.FAMILIES["claude"]
    values: dict[str, Any] = {
        "session_id": SESSION,
        "grant_id": GRANT,
        "family": claude,
        "seq": 4,
        "kind": "subscription",
        "owner_id": OWNER,
        "injection": claude.kinds["subscription"],
        "secret": families.Secret(SECRET),
        "upstream": upstream,
    }
    values.update(over)
    return books.Served(**values)


@pytest.fixture
def rig() -> Iterator[Rig]:
    book, reports = books.Book(), books.Reports()
    lines: list[str] = []
    relay = server.Relay(book, reports, now=lambda: NOW, log=lines.append, connect_timeout=2.0, read_timeout=5.0)
    found = server.Server(relay, "127.0.0.1", 0)
    found.start()
    yield Rig(book, reports, found.port, lines)
    found.stop()


MESSAGES = "/relay/v1/anthropic-messages/v1/messages"
BODY = json.dumps({"model": "claude-opus-5-5", "messages": []}).encode()


def test_a_json_answer_goes_back_unchanged_with_the_credential_injected(
    rig: Rig, provider: tuple[Provider, str]
) -> None:
    double, upstream = provider
    rig.book.replace({grants.digest(TOKEN): (GRANT, SESSION)}, {SESSION: served(upstream)})
    answer = {"id": "msg_1", "usage": {"input_tokens": 3, "output_tokens": 5}}
    double.answer = json_answer(200, answer)
    status, headers, body = rig.post(
        MESSAGES + "?beta=true&provider=x",
        BODY,
        headers={"anthropic-beta": "files", "x-api-key": "session-token", "anthropic-version": "2023-06-01"},
    )
    assert (status, json.loads(body)) == (200, answer)
    assert headers["request-id"] == "req_1"
    [(path, received, sent)] = double.received
    assert path == "/upstream/v1/messages?beta=true"
    assert sent == BODY
    assert received["authorization"] == f"Bearer {SECRET}"
    assert received["anthropic-beta"] == "files,oauth-2025-04-20"
    assert received["accept-encoding"] == "identity"
    assert "x-api-key" not in received
    assert BEARER.split()[1] not in json.dumps(received)
    # a plain success says nothing about the access: no report
    assert reports_of(rig) == []
    # the secret is in no line of the relay's log
    assert all(SECRET not in line for line in rig.lines)


def test_the_answer_names_the_subscription_record_that_served_the_request(
    rig: Rig, provider: tuple[Provider, str]
) -> None:
    """The order may change under one grant, so the relay names the record with each answer (`model.served`): the one
    whose credential it sent - also when the order moves while the request runs -, never one the provider names, and
    none for an access that has no record."""
    first, second = "01a269d0-0000-7000-8000-0000000000a1", "01a269d0-0000-7000-8000-0000000000b2"
    double, upstream = provider
    held = {grants.digest(TOKEN): (GRANT, SESSION)}
    send = json_answer(200, {"id": "msg_1"}, {SUBSCRIPTION_HEADER: "the-providers-word"})

    def moved_meanwhile(handler: BaseHTTPRequestHandler) -> None:
        rig.book.replace(held, {SESSION: served(upstream, record_id=second)})
        send(handler)

    rig.book.replace(held, {SESSION: served(upstream, record_id=first)})
    double.answer = moved_meanwhile
    names = [rig.post(MESSAGES, BODY)[1][SUBSCRIPTION_HEADER] for _request in range(2)]
    assert names == [first, second]
    double.answer = send
    rig.book.replace(held, {SESSION: served(upstream, record_id=NO_SUBSCRIPTION)})  # an access without a record
    assert rig.post(MESSAGES, BODY)[1][SUBSCRIPTION_HEADER] == "none"
    rig.book.replace(held, {SESSION: served(upstream)})
    assert SUBSCRIPTION_HEADER not in rig.post(MESSAGES, BODY)[1]


def test_server_sent_events_stream_through_as_they_arrive(rig: Rig, provider: tuple[Provider, str]) -> None:
    double, upstream = provider
    rig.book.replace({grants.digest(TOKEN): (GRANT, SESSION)}, {SESSION: served(upstream)})
    events = [b"event: message_start\ndata: {}\n\n", b"event: message_stop\ndata: {}\n\n"]
    double.answer = stream_answer(events, pause=0.05)
    status, headers, body = rig.post(MESSAGES, BODY)
    assert status == 200
    assert headers["content-type"] == "text/event-stream"
    assert body == b"".join(events)


RESPONSES = "/relay/v1/openai-responses/v1/responses"
RESPONSES_BODY = json.dumps({"model": "gpt-6-codex", "input": []}).encode()
ACCOUNT = "acct-ACCOUNTMARKER"


def second_program(upstream: str, kind: str) -> books.Served:
    """The relay form of a session of the second program on its own record of `kind` (the owner's record under `CK`,
    opened as the resolver opens it: the value and, for the login, its account)."""
    family = families.FAMILIES["openai"]
    fields = {"owner_id": OWNER} if kind == "api_key" else {"owner_id": OWNER, "account_id": ACCOUNT}
    return served(
        upstream, family=family, kind=kind, injection=family.kinds[kind], secret=families.Secret(SECRET, fields)
    )


@pytest.mark.parametrize(
    ("kind", "path", "account"),
    [("api_key", "/upstream/v1/responses", None), ("subscription", "/upstream/responses", ACCOUNT)],
)
def test_the_second_programs_own_record_is_injected_like_the_first_programs(
    rig: Rig, provider: tuple[Provider, str], kind: str, path: str, account: str | None
) -> None:
    """The relay form of the second program's own records: the relay alone injects the opened key or login (with the
    login's account, on the backend path of the direct form); the session's own credential and account headers never
    reach the provider, and neither the secret nor the account is in a line of the relay's log."""
    double, upstream = provider
    rig.book.replace({grants.digest(TOKEN): (GRANT, SESSION)}, {SESSION: second_program(upstream, kind)})
    answer = {"id": "resp_1", "usage": {"input_tokens": 3, "output_tokens": 5}}
    double.answer = json_answer(200, answer)
    status, _headers, body = rig.post(
        RESPONSES, RESPONSES_BODY, headers={"chatgpt-account-id": "session-chosen", "x-api-key": "session-token"}
    )
    assert (status, json.loads(body)) == (200, answer)
    [(received_path, received, sent)] = double.received
    assert received_path == path
    assert sent == RESPONSES_BODY
    assert received["authorization"] == f"Bearer {SECRET}"
    assert received.get("chatgpt-account-id") == account
    assert "x-api-key" not in received
    assert BEARER.split()[1] not in json.dumps(received)
    assert all(SECRET not in line and ACCOUNT not in line for line in rig.lines)


def test_a_refused_login_of_the_second_program_is_reported(rig: Rig, provider: tuple[Provider, str]) -> None:
    """A login its provider refuses is an observation of the session's order, as for the first program: the hub keeps
    the limit under the family's own key (`own:<family>:<owner>`)."""
    double, upstream = provider
    rig.book.replace({grants.digest(TOKEN): (GRANT, SESSION)}, {SESSION: second_program(upstream, "subscription")})
    double.answer = json_answer(401, {"error": {"message": "expired", "type": "x", "code": "x"}})
    assert rig.post(RESPONSES, RESPONSES_BODY)[0] == 401
    [report] = reports_of(rig)
    assert (report.record, report.session_id, report.seq, report.kind, report.owner_id) == (
        {"status": 401},
        SESSION,
        4,
        "subscription",
        OWNER,
    )


def test_a_used_up_subscription_is_reported_with_its_wait_and_windows(rig: Rig, provider: tuple[Provider, str]) -> None:
    double, upstream = provider
    rig.book.replace({grants.digest(TOKEN): (GRANT, SESSION)}, {SESSION: served(upstream, subscription_id="sub-1")})
    error = {"type": "error", "error": {"type": "rate_limit_error", "message": "limited"}}
    double.answer = json_answer(
        429,
        error,
        {
            "Retry-After": "120",
            "anthropic-ratelimit-unified-5h-utilization": "1.0",
            "anthropic-ratelimit-unified-5h-reset": "1797076800",
        },
    )
    status, headers, body = rig.post(MESSAGES, BODY)
    assert (status, json.loads(body), headers["retry-after"]) == (429, error, "120")
    [report] = reports_of(rig)
    assert report.record == {"status": 429, "retry_after": 120}
    assert (report.session_id, report.seq, report.kind, report.subscription_id) == (SESSION, 4, "subscription", "sub-1")
    assert report.windows == (
        {"window": "five_hour", "used_percent": 100.0, "resets_at": "2026-12-12T12:00:00.000Z", "severity": None},
    )
    assert report.at == "2026-12-12T12:00:00.000Z"


@pytest.mark.parametrize("status", [401, 403, 402])
def test_a_refused_credential_is_reported(rig: Rig, provider: tuple[Provider, str], status: int) -> None:
    double, upstream = provider
    rig.book.replace({grants.digest(TOKEN): (GRANT, SESSION)}, {SESSION: served(upstream)})
    double.answer = json_answer(
        status, {"type": "error", "error": {"type": "x", "message": "no"}}, {"Retry-After": "soon"}
    )
    assert rig.post(MESSAGES, BODY)[0] == status
    [report] = reports_of(rig)
    assert report.record == {"status": status}


def test_a_refused_model_is_reported_with_the_model(rig: Rig, provider: tuple[Provider, str]) -> None:
    double, upstream = provider
    rig.book.replace({grants.digest(TOKEN): (GRANT, SESSION)}, {SESSION: served(upstream)})
    message = {"type": "error", "error": {"type": "invalid_request_error", "message": "Usage credits are required"}}
    double.answer = json_answer(400, message)
    assert rig.post(MESSAGES, BODY)[0] == 400
    [report] = reports_of(rig)
    assert report.record == {"status": 400, "refusal": "model_not_in_plan", "model": "claude-opus-5-5"}


def test_windows_of_a_success_are_reported(rig: Rig, provider: tuple[Provider, str]) -> None:
    double, upstream = provider
    sealed = {"header": {"id": "01a269d0-0000-7000-8000-00000000000a", "version": 1}, "sig": "s", "ct": "c"}
    opened = served(upstream, secret=families.Secret(SECRET, {}, sealed))
    rig.book.replace({grants.digest(TOKEN): (GRANT, SESSION)}, {SESSION: opened})
    double.answer = json_answer(200, {"ok": True}, {"anthropic-ratelimit-unified-7d-utilization": "0.5"})
    assert rig.post(MESSAGES, BODY)[0] == 200
    [report] = reports_of(rig)
    assert (report.record, report.copy) == ({"status": 200}, sealed)  # the record whose token was sent
    assert report.windows[0]["window"] == "seven_day"


def test_an_unknown_or_missing_grant_is_refused(rig: Rig, provider: tuple[Provider, str]) -> None:
    double, upstream = provider
    rig.book.replace({grants.digest(TOKEN): (GRANT, SESSION)}, {SESSION: served(upstream)})
    unknown = base64.urlsafe_b64encode(bytes(range(100, 132))).rstrip(b"=").decode()  # well formed, never issued
    assert grants.bearer("Bearer " + unknown) == bytes(range(100, 132))
    for bearer in (None, "Bearer " + "B" * 43, "Basic x", "Bearer " + unknown):
        status, _headers, body = rig.post(MESSAGES, BODY, bearer=bearer)
        assert status == 401
        assert json.loads(body)["error"]["type"] == "authentication_error"
    assert double.received == []
    assert "relay.refused session_id=- status=401 reason=grant_unknown" in rig.lines


@pytest.mark.parametrize(
    ("path", "error"),
    [
        (MESSAGES, {"type": "error", "error": {"type": "api_error"}}),
        ("/relay/v1/openai-responses/v1/responses", {"error": {"type": "api_error"}}),
    ],
)
def test_a_token_is_not_judged_while_the_book_is_not_loaded(rig: Rig, path: str, error: dict[str, Any]) -> None:
    """A client takes `401` as final and tries `503` again: after a start the grant may well be known. The answer has
    the error shape of the wire, and it is no observation of the session's access."""

    def answered() -> tuple[int, Any]:
        status, _headers, body = rig.post(path, BODY)
        return status, json.loads(body)

    def not_loaded() -> None:
        status, said = answered()
        assert status == 503
        assert "not_loaded" in said["error"].pop("message")
        assert said.get("type") == error.get("type")
        assert said["error"]["type"] == error["error"]["type"]

    not_loaded()
    assert rig.post(path, BODY, bearer=None)[0] == 401  # no token: nothing a loaded book could say of it
    rig.book.replace({}, {}, complete=False)  # a pass that could not read every grant
    not_loaded()
    rig.book.replace({}, {})
    assert answered()[0] == 401
    rig.book.unload()
    not_loaded()
    assert reports_of(rig, settle=0.1) == []


def test_an_ended_grant_is_refused(rig: Rig, provider: tuple[Provider, str]) -> None:
    double, upstream = provider
    # the hub lists another grant for the session now
    rig.book.replace({grants.digest(TOKEN): (GRANT, SESSION)}, {SESSION: served(upstream, grant_id="other")})
    status, _headers, body = rig.post(MESSAGES, BODY)
    assert status == 401
    assert "grant_ended" in json.loads(body)["error"]["message"]
    rig.book.replace({grants.digest(TOKEN): (GRANT, SESSION)}, {})
    assert rig.post(MESSAGES, BODY)[0] == 401
    assert double.received == []


@pytest.mark.parametrize(
    "path",
    [
        "/relay/v1/anthropic-messages/v1/models",
        "/relay/v1/gemini/v1beta/models/x:generateContent",
        "/other/v1/messages",
        "/relay/v1/",
    ],
)
def test_a_path_outside_the_wire_of_the_session_is_not_found(
    rig: Rig, provider: tuple[Provider, str], path: str
) -> None:
    double, upstream = provider
    rig.book.replace({grants.digest(TOKEN): (GRANT, SESSION)}, {SESSION: served(upstream)})
    assert rig.post(path, BODY)[0] == 404
    assert double.received == []


def test_a_get_is_not_found(rig: Rig, provider: tuple[Provider, str]) -> None:
    _double, upstream = provider
    rig.book.replace({grants.digest(TOKEN): (GRANT, SESSION)}, {SESSION: served(upstream)})
    connection = http.client.HTTPConnection("127.0.0.1", rig.port, timeout=5)
    connection.request("GET", MESSAGES, headers={"Authorization": BEARER})
    assert connection.getresponse().status == 404


@pytest.mark.parametrize("refusal", [None, "sealed_use"])
def test_an_order_without_a_credential_serves_nothing(
    rig: Rig, provider: tuple[Provider, str], refusal: str | None
) -> None:
    double, upstream = provider
    del upstream  # no credential, no upstream
    nothing = served(None, injection=None, secret=None, refusal=refusal)
    rig.book.replace({grants.digest(TOKEN): (GRANT, SESSION)}, {SESSION: nothing})
    status, _headers, body = rig.post(MESSAGES, BODY)
    assert status == 503
    assert (refusal or "no_access") in json.loads(body)["error"]["message"]
    assert double.received == []


def test_a_body_without_or_over_its_length_is_refused(rig: Rig, provider: tuple[Provider, str]) -> None:
    double, upstream = provider
    rig.book.replace({grants.digest(TOKEN): (GRANT, SESSION)}, {SESSION: served(upstream)})
    connection = http.client.HTTPConnection("127.0.0.1", rig.port, timeout=5)
    connection.putrequest("POST", MESSAGES)
    connection.putheader("Authorization", BEARER)
    connection.putheader("Content-Length", str(server.MAX_BODY + 1))
    connection.endheaders()
    assert connection.getresponse().status == 400
    assert double.received == []


def test_a_provider_that_cannot_be_reached_is_a_bad_gateway(rig: Rig) -> None:
    rig.book.replace({grants.digest(TOKEN): (GRANT, SESSION)}, {SESSION: served("http://127.0.0.1:9/x")})
    status, _headers, body = rig.post(MESSAGES, BODY)
    assert status == 502
    assert "upstream_unreachable" in json.loads(body)["error"]["message"]
    assert reports_of(rig) == []


def test_a_provider_that_breaks_off_ends_the_answer(rig: Rig, provider: tuple[Provider, str]) -> None:
    double, upstream = provider
    rig.book.replace({grants.digest(TOKEN): (GRANT, SESSION)}, {SESSION: served(upstream)})

    def broken(handler: BaseHTTPRequestHandler) -> None:
        handler.send_response(200)
        handler.send_header("Content-Length", "100")
        handler.end_headers()
        handler.wfile.write(b"partial")
        handler.close_connection = True

    double.answer = broken
    with pytest.raises(http.client.IncompleteRead):
        rig.post(MESSAGES, BODY)


def test_a_provider_that_hangs_up_without_an_answer_is_a_bad_gateway(rig: Rig, provider: tuple[Provider, str]) -> None:
    double, upstream = provider
    rig.book.replace({grants.digest(TOKEN): (GRANT, SESSION)}, {SESSION: served(upstream)})

    def silent(handler: BaseHTTPRequestHandler) -> None:
        handler.close_connection = True

    double.answer = silent
    status, _headers, body = rig.post(MESSAGES, BODY)
    assert status == 502
    assert "upstream_unreachable" in json.loads(body)["error"]["message"]
    assert reports_of(rig) == []


def test_a_broken_stream_keeps_what_was_sent(rig: Rig, provider: tuple[Provider, str]) -> None:
    double, upstream = provider
    rig.book.replace({grants.digest(TOKEN): (GRANT, SESSION)}, {SESSION: served(upstream)})

    def broken(handler: BaseHTTPRequestHandler) -> None:
        handler.send_response(200)
        handler.send_header("Transfer-Encoding", "chunked")
        handler.end_headers()
        handler.wfile.write(b"5\r\nhello\r\nzz\r\n")  # a chunk size that is no number: the stream breaks
        handler.close_connection = True

    double.answer = broken
    status, _headers, body = rig.post(MESSAGES, BODY)
    assert (status, body) == (200, b"hello")
    assert reports_of(rig) == []  # a success without windows is no observation


def refused_at_once(port: int) -> bool:
    """A connection over the cap gets the busy answer before it sends a byte (the server reads nothing of it)."""
    with socket.create_connection(("127.0.0.1", port), timeout=10) as connection:
        answer = b""
        while chunk := connection.recv(1024):
            answer += chunk
    return answer == server.BUSY


def test_connections_over_the_cap_are_refused_at_once() -> None:
    """Defect fixed in review: the internet-facing socket started a thread per connection without bound."""
    book, reports = books.Book(), books.Reports()
    book.replace({}, {})
    entered, release = threading.Event(), threading.Event()

    class Holding(server.Relay):
        def handle(self, handler: BaseHTTPRequestHandler) -> None:
            entered.set()
            release.wait(10)
            super().handle(handler)

    found = server.Server(Holding(book, reports), "127.0.0.1", 0, limit=1)
    found.start()
    try:
        first = http.client.HTTPConnection("127.0.0.1", found.port, timeout=10)
        first.request("POST", MESSAGES, body=BODY, headers={"Authorization": BEARER})
        assert entered.wait(10)
        assert refused_at_once(found.port)
        assert found.http.refused == 1
        release.set()
        assert first.getresponse().status == 401  # the held one is answered
        first.close()
        # its slot is free once its thread has ended, which can be after the client read the answer: the cap counts
        # threads, and a loaded runner let the next connection meet it (`503`, develop 82805c81, run 50408601991)
        assert found.http.slots.acquire(timeout=10)
        found.http.slots.release()
        third = http.client.HTTPConnection("127.0.0.1", found.port, timeout=10)
        third.request("POST", MESSAGES, body=BODY, headers={"Authorization": BEARER})
        assert third.getresponse().status == 401
        third.close()
    finally:
        release.set()
        found.stop()


def test_a_client_that_goes_away_at_the_cap_costs_nothing() -> None:
    found = server.BoundedServer(("127.0.0.1", 0), server.handler_class(server.Relay(books.Book(), books.Reports())), 1)
    try:
        assert found.slots.acquire(blocking=False)  # the one slot is taken

        class Gone:
            def sendall(self, _data: bytes) -> None:
                raise OSError("reset")

        shut: list[object] = []
        found.shutdown_request = shut.append  # type: ignore[method-assign,assignment]
        gone = Gone()
        found.process_request(gone, ("127.0.0.1", 1))
        assert (found.refused, shut) == (1, [gone])
    finally:
        found.server_close()


def test_a_failure_to_start_a_handler_frees_its_slot(monkeypatch: pytest.MonkeyPatch) -> None:
    found = server.BoundedServer(("127.0.0.1", 0), server.handler_class(server.Relay(books.Book(), books.Reports())), 1)
    try:

        def failing(self: Any, request: Any, client_address: Any) -> None:
            raise RuntimeError("no thread")

        monkeypatch.setattr(ThreadingHTTPServer, "process_request", failing)
        with pytest.raises(RuntimeError):
            found.process_request(object(), ("127.0.0.1", 1))
        assert found.slots.acquire(blocking=False)  # released again
    finally:
        found.server_close()


def test_a_stalled_client_frees_its_slot(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(server, "HANDLER_TIMEOUT", 2.0)
    book = books.Book()
    book.replace({}, {})
    found = server.Server(server.Relay(book, books.Reports()), "127.0.0.1", 0, limit=1)
    found.start()
    try:
        stalled = socket.create_connection(("127.0.0.1", found.port), timeout=10)
        stalled.sendall(b"POST /relay/v1/")  # a request line that never ends
        time.sleep(0.2)
        assert refused_at_once(found.port)  # the stalled client holds the only slot
        assert stalled.recv(1024) == b""  # the handler gave up on it and closed the connection
        stalled.close()
        time.sleep(0.2)
        after = http.client.HTTPConnection("127.0.0.1", found.port, timeout=10)
        after.request("POST", MESSAGES, body=BODY, headers={"Authorization": BEARER})
        assert after.getresponse().status == 401
        after.close()
    finally:
        found.stop()


def test_an_https_upstream_uses_tls(rig: Rig, monkeypatch: pytest.MonkeyPatch) -> None:
    made: list[tuple[str, int | None, bool]] = []

    def refusing(self: http.client.HTTPSConnection) -> None:
        made.append((self.host, self.port, isinstance(self, http.client.HTTPSConnection)))
        raise OSError("no network in tests")

    monkeypatch.setattr(http.client.HTTPSConnection, "connect", refusing)
    rig.book.replace({grants.digest(TOKEN): (GRANT, SESSION)}, {SESSION: served("https://api.example:8443/base")})
    assert rig.post(MESSAGES, BODY)[0] == 502
    assert made == [("api.example", 8443, True)]


def test_the_book_of_the_relay() -> None:
    book = books.Book()
    assert (book.find(TOKEN), book.find(None)) == (books.NOT_LOADED, books.GRANT_UNKNOWN)
    book.replace({}, {})
    assert book.find(TOKEN) == books.GRANT_UNKNOWN
    book.replace({grants.digest(TOKEN): (GRANT, SESSION)}, {SESSION: served(None)})
    assert book.sessions() == [SESSION]
    assert isinstance(book.find(TOKEN), books.Served)
    assert "TOKENMARKER" not in repr(book.find(TOKEN))


def test_the_reports_are_bounded(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(books, "MAX_REPORTS", 2)
    reports = books.Reports()
    for n in range(3):
        reports.add(books.Observation(str(n), 1, {}, "t"))
    assert [item.session_id for item in reports.take()] == ["1", "2"]
    assert reports.take() == []
