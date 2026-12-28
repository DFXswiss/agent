"""Fixtures of the gateway suite (GST-04): a real model double (DBL-01) as upstream, credential provisioning through
the control socket, and an HTTP client for the API port that speaks as Claude Code does.
"""

from __future__ import annotations

import hashlib
import http.client
import json
import socket
import threading
import time
from collections.abc import Callable, Iterator, Mapping
from dataclasses import dataclass
from typing import Any

import pytest

from agent_doubles.common.client import DoubleClient
from agent_doubles.model.access import Access
from agent_doubles.model.scenario import parse_scenario
from agent_doubles.model.server import ModelDouble
from agent_guest import sessions
from agent_guest.control import ControlContext
from tests.platform.guest.conftest import SESSION_ID, SESSION_TOKEN, ControlClient, Reply

DEEPSEEK = "deepseek/deepseek-v4.1-flash-1017"
OPUS = "claude-opus-5-5"
UPSTREAM_KEY = "test-api-key-not-real-0123456789abcdef"
ROUTER_KEY = "test-router-key-not-real-0123456789abcdef"
OAUTH_TOKEN = "test-oauth-token-not-real-0123456789abcdef"
PROGRAM_KEY = "test-program-key-not-real-0123456789abcdef"
PROGRAM_TOKEN = "test-program-token-not-real-0123456789abcdef"
PROGRAM_ACCOUNT = "acct-test-not-real-1"
PROGRAM_MODEL = "gpt-5.2-codex"
PROGRAM_ROUTE = "/model/openai/v1/responses"
PROGRAM_KINDS: dict[str, tuple[str, str, str]] = {
    "openai_api_key": ("api_key", PROGRAM_KEY, "/v1/responses"),
    "openai_subscription": ("subscription", PROGRAM_TOKEN, "/responses"),
}
"""The second program's direct form (owner decision of 2026-12-14) per owner record: (access, secret, the path the
provider gets - the backend of a login takes `/responses`, `agent_guest.relay_gateway`)."""
SECRETS = (UPSTREAM_KEY, ROUTER_KEY, OAUTH_TOKEN, SESSION_TOKEN, PROGRAM_KEY, PROGRAM_TOKEN)
HOLD_COST = 0.002
"""The cost the raw upstream's ``hold`` answer reports in its final ``message_delta``."""
# Guest access kind -> (double access kind, upstream token, auth header, auth value, model).
KINDS: dict[str, tuple[str, str, str, str, str]] = {
    "api_key": ("api_key", UPSTREAM_KEY, "x-api-key", UPSTREAM_KEY, OPUS),
    "platform": ("openrouter", ROUTER_KEY, "authorization", f"Bearer {ROUTER_KEY}", DEEPSEEK),
    "subscription": ("subscription", OAUTH_TOKEN, "authorization", f"Bearer {OAUTH_TOKEN}", OPUS),
}
CLAUDE_HEADERS = {
    "anthropic-version": "2023-06-01",
    "anthropic-beta": "claude-code-20250219,interleaved-thinking-2025-05-14",
    "x-app": "cli",
    "user-agent": "claude-cli/2.1.330 (external, sdk-cli)",
    "Content-Type": "application/json",
}


def text_step(text: str = "Hello.", **reply: Any) -> dict[str, Any]:
    # deterministic and collision-free per text (`hash()` is randomized per process and `% 1000` collided)
    return {
        "id": "s" + hashlib.sha256(text.encode()).hexdigest()[:12],
        "reply": {"content": [{"type": "text", "text": text}], **reply},
    }


def messages(model: str, *, stream: bool = True, text: str = "Say hello.") -> dict[str, Any]:
    return {"model": model, "max_tokens": 32000, "stream": stream, "messages": [{"role": "user", "content": text}]}


@dataclass
class Started:
    double: ModelDouble
    client: DoubleClient

    @property
    def url(self) -> str:
        return self.double.url


@pytest.fixture
def start_double() -> Iterator[Callable[..., Started]]:
    """Start a model double for an access kind with a raw scenario (default: one text answer)."""
    started: list[ModelDouble] = []

    def start(kind: str = "api_key", *steps: dict[str, Any], openrouter: dict[str, Any] | None = None) -> Started:
        double_kind, token = KINDS[kind][0], KINDS[kind][1]
        raw: dict[str, Any] = {"name": "gateway", "steps": list(steps) or [text_step()]}
        if openrouter is not None or kind == "platform":
            raw["openrouter"] = openrouter or {"provider": "DeepInfra"}
        double = ModelDouble(parse_scenario(raw), access=Access(double_kind, token)).start()
        started.append(double)
        return Started(double, DoubleClient(double.url, timeout=10))

    yield start
    for double in reversed(started):
        double.stop()


def credential_body(
    kind: str,
    upstream: str,
    *,
    models: Mapping[str, int] | None = None,
    budget: dict[str, float] | None = None,
    providers: list[str] | None = None,
    extra: list[dict[str, str]] | None = None,
) -> dict[str, Any]:
    if kind in PROGRAM_KINDS:
        return program_credential_body(kind, upstream, models=models, budget=budget)
    _, _, header, value, model = KINDS[kind]
    body: dict[str, Any] = {
        "upstream_base_url": upstream,
        "auth_header": header,
        "auth_value": value,
        "extra_headers": extra or [],
        "access": kind,
        "models_allowed": [
            {"model_id": name, "context_window": window}
            for name, window in (models if models is not None else {model: 1_000_000}).items()
        ],
    }
    if budget is not None:
        body["budget"] = budget
    if providers is not None:
        body["provider_allowlist"] = providers
    return body


def program_credential_body(
    kind: str,
    upstream: str,
    *,
    models: Mapping[str, int] | None = None,
    budget: dict[str, float] | None = None,
) -> dict[str, Any]:
    """The direct form the runner provisions for the second program (`agent_runner.model.provision.owner_credential`
    with the family `openai`)."""
    access, secret, _path = PROGRAM_KINDS[kind]
    body: dict[str, Any] = {
        "upstream_base_url": upstream,
        "auth_header": "authorization",
        "auth_value": f"Bearer {secret}",
        "extra_headers": [] if access == "api_key" else [{"name": "chatgpt-account-id", "value": PROGRAM_ACCOUNT}],
        "wire": "openai-responses",
        "access": access,
        "models_allowed": [
            {"model_id": name, "context_window": window}
            for name, window in (models if models is not None else {PROGRAM_MODEL: 400_000}).items()
        ],
    }
    if budget is not None:
        body["budget"] = budget
    return body


def responses_body(model: str = PROGRAM_MODEL) -> dict[str, Any]:
    """A request of the second program on its route (no tool: it cannot make the agent act)."""
    return {"model": model, "store": False, "stream": True, "input": "Say hello."}


RESPONSES_USAGE = {
    "input_tokens": 12,
    "input_tokens_details": {"cached_tokens": 2},
    "output_tokens": 5,
    "output_tokens_details": {"reasoning_tokens": 1},
}


class ResponsesUpstream:
    """The provider of the second program (a Responses endpoint): answers only a request that carries exactly the
    injected credential - `Authorization: Bearer <secret>`, and for a login exactly one `chatgpt-account-id` of the
    login - and no session token; `ok` turns False on any other request, as the model double's `state.ok` does. For a
    login it names no `Content-Type`, as inferred of the provider's endpoint (`agent_guest.responses_usage`)."""

    def __init__(self, kind: str) -> None:
        from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer  # noqa: PLC0415

        self.access, self.secret, self.path = PROGRAM_KINDS[kind]
        self.seen: list[tuple[str, list[tuple[str, str]], bytes]] = []
        self.ok = True
        self.answer = (
            b'data: {"type":"response.created"}\n\n'
            + b"data: "
            + json.dumps({"type": "response.completed", "response": {"usage": RESPONSES_USAGE}}).encode()
            + b"\n\n"
        )
        owner = self

        class Handler(BaseHTTPRequestHandler):
            def do_POST(self) -> None:
                body = self.rfile.read(int(self.headers["Content-Length"]))
                lines = [(name.lower(), value) for name, value in self.headers.items()]
                owner.seen.append((self.path, lines, body))
                if not owner.accepts(self.path, lines):
                    owner.ok = False
                    self.send_response(401)
                    self.send_header("Content-Length", "0")
                    self.end_headers()
                    return
                self.send_response(200)
                if owner.access == "api_key":
                    self.send_header("Content-Type", "text/event-stream")
                self.send_header("Content-Length", str(len(owner.answer)))
                self.send_header("x-request-id", "req_program_1")
                self.end_headers()
                self.wfile.write(owner.answer)

            def log_message(self, format: str, *args: Any) -> None:
                del format, args

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def accepts(self, path: str, lines: list[tuple[str, str]]) -> bool:
        auth = [value for name, value in lines if name in ("authorization", "x-api-key", "x-goog-api-key")]
        account = [value for name, value in lines if name == "chatgpt-account-id"]
        wanted = [] if self.access == "api_key" else [PROGRAM_ACCOUNT]
        sessions = [value for _name, value in lines if SESSION_TOKEN in value]
        return path == self.path and auth == [f"Bearer {self.secret}"] and account == wanted and not sessions

    @property
    def url(self) -> str:
        return f"http://127.0.0.1:{self.server.server_address[1]}"

    def close(self) -> None:
        self.server.shutdown()
        self.server.server_close()


@pytest.fixture
def responses_upstream() -> Iterator[Callable[[str], ResponsesUpstream]]:
    started: list[ResponsesUpstream] = []

    def start(kind: str) -> ResponsesUpstream:
        found = ResponsesUpstream(kind)
        started.append(found)
        return found

    yield start
    for found in started:
        found.close()


@pytest.fixture
def second_program(monkeypatch: pytest.MonkeyPatch, tmp_path: Any) -> str:
    """The working session runs the second program (the meta the credential route reads, `sessions.session_program`):
    the route takes the program's direct form only for such a session."""
    meta = tmp_path / "second-program-meta"
    meta.mkdir()
    (meta / f"{SESSION_ID}.json").write_text(json.dumps({"program": "codex-app-server"}), encoding="utf-8")
    monkeypatch.setattr(sessions, "paths_of", lambda _context: sessions.Paths(meta_dir=str(meta)))
    return "codex-app-server"


@pytest.fixture(autouse=True)
def started_agents(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    """Records the agent starts the provisioning asks GST-05 for (the session manager needs Linux and root)."""
    calls: list[str] = []

    def record(context: ControlContext, session_id: str) -> bool:
        calls.append(session_id)
        return True

    monkeypatch.setattr(sessions, "credential_provisioned", record)
    return calls


@pytest.fixture
def provision(control_client: ControlClient, session: Any) -> Callable[..., Reply]:
    """``PUT /v1/sessions/{id}/credential`` for the working session; asserts ``200 {}``."""

    def put(kind: str, upstream: str, *, session_id: str = SESSION_ID, **options: Any) -> Reply:
        reply = control_client.request(
            "PUT", f"/v1/sessions/{session_id}/credential", credential_body(kind, upstream, **options)
        )
        assert (reply.status, reply.json()) == (200, {}), reply.body
        return reply

    return put


@dataclass
class Answer:
    status: int
    headers: http.client.HTTPMessage
    body: bytes

    def json(self) -> Any:
        return json.loads(self.body)


class Api:
    """Client of port 7700 with the session token as Claude Code sends it (``Authorization: Bearer``)."""

    def __init__(self, port: int) -> None:
        self.port = port

    def connection(self) -> http.client.HTTPConnection:
        return http.client.HTTPConnection("127.0.0.1", self.port, timeout=30)

    def request(
        self,
        method: str,
        target: str,
        body: object = None,
        *,
        raw: bytes | None = None,
        token: str | None = SESSION_TOKEN,
        via: str = "bearer",
        headers: Mapping[str, str] | None = None,
    ) -> Answer:
        sent = dict(CLAUDE_HEADERS)
        sent.update(headers or {})
        if token is not None:
            if via == "bearer":
                sent["Authorization"] = f"Bearer {token}"
            else:
                sent["x-api-key"] = token
        data = raw if raw is not None else (None if body is None else json.dumps(body).encode())
        connection = self.connection()
        try:
            connection.request(method, target, body=data, headers=sent)
            response = connection.getresponse()
            return Answer(response.status, response.headers, response.read())
        finally:
            connection.close()


@pytest.fixture
def api(api_port: int) -> Api:
    return Api(api_port)


def journal_bodies(context: ControlContext, kind: str) -> list[tuple[str | None, dict[str, Any]]]:
    records, _ = context.journal.read(0, 1000)
    return [(record["session_id"], record["body"]) for record in records if record["kind"] == kind]


def all_journal_text(context: ControlContext) -> str:
    records, _ = context.journal.read(0, 1000)
    return json.dumps(records)


def sse_events(raw: bytes) -> list[tuple[str, dict[str, Any]]]:
    events = []
    for chunk in raw.decode().split("\n\n"):
        lines = chunk.strip().splitlines()
        if not lines:
            continue
        name = lines[0].removeprefix("event: ")
        data = json.loads(lines[1].removeprefix("data: "))
        events.append((name, data))
    return events


class RawUpstream:
    """A hand-written HTTP upstream for failure shapes the model double does not produce.

    ``hold``: SSE headers and ``message_start``, then (after ``release``) 40 ping chunks over one second and the final
    ``message_delta`` with ``output_tokens`` 7 and cost ``HOLD_COST`` (``completed`` is set), unless the gateway hangs
    up first (``closed`` is set); a test that clears ``finish`` holds the final events after the pings until it sets
    ``finish`` again. ``hold_cut``: as ``hold``, but instead of the final events a chunk shorter than
    announced, then the connection drops. ``hold_late``: as ``hold``, but the headers only after ``answer``.
    ``responses``: the held events are those of the second program's wire, whose usage only the last one names.
    ``cut``: a chunk shorter than announced, then the connection drops.
    ``silent``: reads the request and closes without an answer. ``plain``: a JSON answer without ``Content-Type`` and
    ``request-id``, with a repeated header, a cookie and a cache header. ``empty``: an event stream without a byte.
    """

    def __init__(self, mode: str, *, responses: bool = False) -> None:
        self.mode = mode
        self.responses = responses
        self.requests: list[bytes] = []
        self.released = threading.Event()
        self.closed = threading.Event()
        self.completed = threading.Event()
        self.answering = threading.Event()
        self.finish = threading.Event()
        self.finish.set()
        self.listener = socket.create_server(("127.0.0.1", 0))
        self.thread = threading.Thread(target=self._serve, daemon=True)
        self.thread.start()

    @property
    def url(self) -> str:
        return f"http://127.0.0.1:{self.listener.getsockname()[1]}"

    def release(self) -> None:
        self.released.set()

    def answer(self) -> None:
        self.answering.set()

    def close(self) -> None:
        self.answering.set()
        self.released.set()
        self.finish.set()
        self.listener.close()
        self.thread.join(10)

    def _read_request(self, connection: socket.socket) -> None:
        data = b""
        while b"\r\n\r\n" not in data:
            data += connection.recv(65536)
        head, _, body = data.partition(b"\r\n\r\n")
        length = int(
            next(line.split(b":")[1] for line in head.split(b"\r\n") if line.lower().startswith(b"content-length"))
        )
        while len(body) < length:
            body += connection.recv(65536)
        self.requests.append(data)

    def _serve(self) -> None:
        try:
            connection, _ = self.listener.accept()
        except OSError:
            return
        with connection:
            self._read_request(connection)
            getattr(self, f"_{self.mode}")(connection)

    def _hold_cut(self, connection: socket.socket) -> None:
        self._hold(connection, final=False)

    def _hold_late(self, connection: socket.socket) -> None:
        self.answering.wait(10)
        self._hold(connection)

    def _hold(self, connection: socket.socket, *, final: bool = True) -> None:
        start: dict[str, Any] = {
            "type": "message_start",
            "message": {"usage": {"input_tokens": 5, "output_tokens": 1}},
        }
        if self.responses:
            start = {"type": "response.created", "response": {"usage": None}}
        event = f"event: {start['type']}\ndata: {json.dumps(start)}\n\n".encode()
        connection.sendall(
            b"HTTP/1.1 200 OK\r\nContent-Type: text/event-stream\r\nrequest-id: req_raw_1\r\n"
            b"Transfer-Encoding: chunked\r\n\r\n" + b"%x\r\n%s\r\n" % (len(event), event)
        )
        self.released.wait(10)
        ping = b'event: ping\ndata: {"type":"ping"}\n\n'
        delta = {"type": "message_delta", "usage": {"output_tokens": 7, "cost": HOLD_COST}}
        stop = {"type": "message_stop"}
        end = f"event: message_delta\ndata: {json.dumps(delta)}\n\nevent: message_stop\ndata: {json.dumps(stop)}\n\n"
        if self.responses:
            completed = {"type": "response.completed", "response": {"usage": RESPONSES_USAGE}}
            end = f"event: response.completed\ndata: {json.dumps(completed)}\n\n"
        end_bytes = end.encode()
        try:
            for _ in range(40):
                connection.sendall(b"%x\r\n%s\r\n" % (len(ping), ping))
                time.sleep(0.025)
            self.finish.wait(10)
            if final:
                connection.sendall(b"%x\r\n%s\r\n0\r\n\r\n" % (len(end_bytes), end_bytes))
            else:
                connection.sendall(b"64\r\nevent: mes")  # a chunk shorter than announced, then the connection drops
            self.completed.set()
        except OSError:
            self.closed.set()

    def _cut(self, connection: socket.socket) -> None:
        connection.sendall(
            b"HTTP/1.1 200 OK\r\nContent-Type: text/event-stream\r\nTransfer-Encoding: chunked\r\n\r\n64\r\nevent: mes"
        )
        time.sleep(0.2)

    def _silent(self, connection: socket.socket) -> None:
        return

    def _empty(self, connection: socket.socket) -> None:
        connection.sendall(
            b"HTTP/1.1 200 OK\r\nContent-Type: text/event-stream\r\nContent-Length: 0\r\nConnection: close\r\n\r\n"
        )

    def _plain(self, connection: socket.socket) -> None:
        body = json.dumps({"type": "message", "usage": {"input_tokens": 3}}).encode()
        connection.sendall(
            b"HTTP/1.1 200 OK\r\nX-Dup: a\r\nX-Dup: b\r\nSet-Cookie: s=1\r\nCache-Control: max-age=5\r\n"
            b"Content-Length: %d\r\nConnection: close\r\n\r\n%s" % (len(body), body)
        )


@pytest.fixture
def raw_upstream() -> Iterator[Callable[..., RawUpstream]]:
    started: list[RawUpstream] = []

    def start(
        *,
        hold: bool = False,
        hold_cut: bool = False,
        hold_late: bool = False,
        cut: bool = False,
        silent: bool = False,
        plain: bool = False,
        empty: bool = False,
        responses: bool = False,
    ) -> RawUpstream:
        modes = (
            ("hold", hold),
            ("hold_cut", hold_cut),
            ("hold_late", hold_late),
            ("cut", cut),
            ("silent", silent),
            ("plain", plain),
            ("empty", empty),
        )
        mode = next(name for name, on in modes if on)
        upstream = RawUpstream(mode, responses=responses)
        started.append(upstream)
        return upstream

    yield start
    for upstream in started:
        upstream.close()
