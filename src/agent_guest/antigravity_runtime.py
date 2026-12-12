"""The third agent program, ``antigravity-cli`` (``agy``), driven over the Agent Client Protocol (ADR-1027).

``agy acp`` is the program's own ACP server (https://antigravity.google/docs/cli/acp/): JSON-RPC 2.0, one message per
line, over stdin and stdout, protocol version 1. The guest is the ACP client; the program runs as the session account
inside the same sandbox as the first program (ADR-021 acceptance, 05-runner.md section 4.3: the transient unit of
``sandbox/unit.py`` with its nftables and ``IPAddressAllow=localhost`` limits around the Landlock launcher), started in
pipe mode instead of a terminal pane.

Model access (ADR-538 section 3, ADR-1027): the program runs in its API-key mode (settings ``modelProvider`` ``gemini``)
with ``GOOGLE_GEMINI_BASE_URL`` pointed at the guest gateway's ``/model/google`` and the **session token** as
``GEMINI_API_KEY`` (sent as ``x-goog-api-key``); the gateway checks the ``gemini`` wire (``wires.py``) and its only
upstream for this family is the central model relay of pull request #1030 (``relay_gateway.py``). No provider key and no login of the person ever reaches the VM: a sign-in of the program's own is never
offered (``--login`` is not on the command line, the settings disable it), and the session's home has no cached login.

What the runtime does (every message goes through ``Transport``):

0. Only access kind ``api_key`` starts: only the program's API-key mode can be pointed at the gateway, and a Google
   login's token must never reach the VM (owner point ADR-1027 section 12 a and b); any other access kind is
   ``combination_unavailable`` detail ``relay`` before the program is asked anything.
1. ``initialize`` with ``protocolVersion`` 1 and no client capability (no file system, no terminal: the program gets
   nothing from the client it could not do in its own sandbox); another protocol version fails the start.
2. ``session/new`` with the workspace as ``cwd`` and the platform's MCP server (``http``, the session token as bearer),
   or ``session/load`` of the session's conversation when the program offers ``loadSession`` and one exists.
3. ``session/set_model`` with the session's model (``gemini-4-neon-<effort>`` -> model ``gemini-4-neon``, the effort
   in the settings); a model the program does not list fails the start with ``model_not_allowed`` - never another
   model, never another program (no fallback, ADR-1027).
4. ``prompt(text)`` -> ``session/prompt``; the answer's ``stopReason`` ends the turn (``Outcome``). ``interrupt`` sends
   ``session/cancel``; the turn then ends with ``cancelled``.
5. Requests of the program: ``session/request_permission`` is answered from ``PERMITTED_KINDS`` (reading, searching,
   thinking and editing in the workspace, as the first program's tool list; executing, fetching, deleting, moving and
   everything else are refused with the program's own reject option, else ``cancelled``); ``fs/*``, ``terminal/*`` and
   any unknown method get ``-32601``. ``session/update`` notifications are counted and passed to the sink.
6. The turn outcomes are kept bounded (``MAX_OUTCOMES``) for the replay after a reconnect of the control process.

Standard library only; the transport, the clock and the sink are injected, so tests run against a fake ``agy`` over
stdio without network.
"""

from __future__ import annotations

import json
import re
import threading
from collections import deque
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from typing import Any, Protocol

PROGRAM = "antigravity-cli"
FEATURE = "agent.antigravity-cli"
BINARY = "/opt/agy/agy"
PROTOCOL_VERSION = 1
GATEWAY_BASE = "http://127.0.0.1:7700/model/google"
MCP_URL = "http://127.0.0.1:7700/mcp"
MODEL_RE = re.compile(r"(gemini-4-neon)(?:-(low|medium|high|xhigh))?")
"""The family's models (ADR-1027 section 12 e): ``gemini-4-neon`` with an effort; without one the program's default."""
PERMITTED_KINDS = frozenset({"read", "search", "think", "edit"})
ALLOW_KINDS = ("allow_once",)
REJECT_KINDS = ("reject_once", "reject_always")
STOP_REASONS = frozenset({"end_turn", "max_tokens", "max_turn_requests", "refusal", "cancelled"})
MAX_OUTCOMES = 32
MAX_LINE = 4 * 1024 * 1024
METHOD_NOT_FOUND = -32601
SETTINGS = {
    "modelProvider": "gemini",
    "disableSlashCommands": True,
    "autoUpdate": False,
    "telemetry": False,
}
"""The program's settings in the session home (``~/.gemini/antigravity-cli/settings.json``): API-key mode towards the
gateway, no slash commands, no self-update (the pin of ``images/versions.json`` holds), no telemetry."""


class RuntimeFailure(Exception):
    """The program cannot run this session; ``code`` is the session failure reason (``detail`` for
    ``combination_unavailable``)."""

    def __init__(self, code: str, detail: str | None = None) -> None:
        super().__init__(code)
        self.code = code
        self.detail = detail


class Transport(Protocol):
    """One JSON-RPC peer over the program's stdio: ``send`` writes one message, ``receive`` returns the next one or
    None once the program's output ended."""

    def send(self, message: Mapping[str, Any]) -> None: ...

    def receive(self, timeout: float | None) -> dict[str, Any] | None: ...


def split_model(model_id: str) -> tuple[str, str | None]:
    """``gemini-4-neon-<effort>`` -> (model, effort); anything else is ``model_not_allowed``."""
    match = MODEL_RE.fullmatch(model_id)
    if match is None:
        raise RuntimeFailure("model_not_allowed")
    return match.group(1), match.group(2)


def environment(token: str) -> dict[str, str]:
    """The program's model variables in the session unit (05-runner.md section 10.3 for this program): the gateway as
    its base URL and the session token as its key; nothing else of the person or the runner."""
    return {"GOOGLE_GEMINI_BASE_URL": GATEWAY_BASE, "GEMINI_API_KEY": token}


def settings(effort: str | None) -> str:
    """The settings file of the session home (``SETTINGS`` and the effort of the session's model)."""
    value = dict(SETTINGS)
    if effort is not None:
        value["effort"] = effort
    return json.dumps(value, sort_keys=True, separators=(",", ":"))


def argv(binary: str = BINARY) -> list[str]:
    """``agy acp``: the ACP server over stdio; no ``--login``, no prompt on the command line."""
    return [binary, "acp"]


@dataclass(frozen=True)
class Outcome:
    turn: int
    stop_reason: str
    text: str


@dataclass
class AcpRuntime:
    """One ``agy acp`` process of one session (module docstring)."""

    transport: Transport
    workspace: str
    token: str
    model_id: str
    sink: Callable[[str, dict[str, Any]], None] = lambda kind, body: None
    access: str = "api_key"
    """The session's access kind: only ``api_key`` runs (module docstring, step 0)."""
    timeout: float = 120.0
    conversation: str | None = None
    session_id: str | None = field(default=None, init=False)
    outcomes: deque[Outcome] = field(default_factory=lambda: deque(maxlen=MAX_OUTCOMES), init=False)
    updates: int = field(default=0, init=False)
    _next_id: int = field(default=0, init=False)
    _turn: int = field(default=0, init=False)
    _text: list[str] = field(default_factory=list, init=False)
    _lock: threading.Lock = field(default_factory=threading.Lock, init=False)

    # ------------------------------------------------------------------------------------------------ start

    def start(self) -> str:
        """Steps 0-3 of the module docstring; the ACP session ID. ``RuntimeFailure`` when the program cannot run it."""
        if self.access != "api_key":
            raise RuntimeFailure("combination_unavailable", "relay")
        model, _ = split_model(self.model_id)
        answer = self._call(
            "initialize",
            {
                "protocolVersion": PROTOCOL_VERSION,
                "clientCapabilities": {"fs": {"readTextFile": False, "writeTextFile": False}, "terminal": False},
                "clientInfo": {"name": "agent-guest", "version": "1"},
            },
        )
        if answer.get("protocolVersion") != PROTOCOL_VERSION:
            raise RuntimeFailure("agent_start_failed")
        capabilities = answer.get("agentCapabilities")
        loads = isinstance(capabilities, dict) and capabilities.get("loadSession") is True
        servers = [
            {
                "type": "http",
                "name": "platform",
                "url": MCP_URL,
                "headers": [{"name": "Authorization", "value": f"Bearer {self.token}"}],
            }
        ]
        if self.conversation is not None and loads:
            loaded = self._call(
                "session/load", {"sessionId": self.conversation, "cwd": self.workspace, "mcpServers": servers}
            )
            session_id, models = self.conversation, loaded.get("models")
        else:
            created = self._call("session/new", {"cwd": self.workspace, "mcpServers": servers})
            session_id, models = created.get("sessionId"), created.get("models")
        if not isinstance(session_id, str) or not session_id:
            raise RuntimeFailure("agent_start_failed")
        self.session_id = session_id
        available = models.get("availableModels") if isinstance(models, dict) else None
        names = {item.get("modelId") for item in available or () if isinstance(item, dict)}
        if model not in names:
            raise RuntimeFailure("model_not_allowed")
        self._call("session/set_model", {"sessionId": session_id, "modelId": model})
        return session_id

    # ------------------------------------------------------------------------------------------------ turns

    def prompt(self, text: str) -> Outcome:
        """One turn (step 4): ``session/prompt`` until its answer; the outcome is kept for the replay."""
        if self.session_id is None:
            raise RuntimeFailure("agent_start_failed")
        with self._lock:
            self._turn += 1
            self._text = []
            turn = self._turn
        answer = self._call(
            "session/prompt", {"sessionId": self.session_id, "prompt": [{"type": "text", "text": text}]}, wait=None
        )
        reason = answer.get("stopReason")
        if reason not in STOP_REASONS:
            raise RuntimeFailure("agent_exited")
        outcome = Outcome(turn, str(reason), "".join(self._text))
        self.outcomes.append(outcome)
        self.sink("turn.ended", {"turn": turn, "stop_reason": outcome.stop_reason})
        return outcome

    def interrupt(self) -> None:
        """``session/cancel`` (a notification): the running turn ends with ``cancelled``."""
        if self.session_id is not None:
            self.transport.send({"jsonrpc": "2.0", "method": "session/cancel", "params": {"sessionId": self.session_id}})

    def replay(self, after: int) -> list[Outcome]:
        """The kept outcomes of the turns after ``after`` (bounded by ``MAX_OUTCOMES``)."""
        return [outcome for outcome in self.outcomes if outcome.turn > after]

    # ------------------------------------------------------------------------------------------------ wire

    def _call(self, method: str, params: dict[str, Any], *, wait: float | None | str = "default") -> dict[str, Any]:
        timeout = self.timeout if wait == "default" else wait
        assert timeout is None or isinstance(timeout, float)
        with self._lock:
            self._next_id += 1
            request_id = self._next_id
        self.transport.send({"jsonrpc": "2.0", "id": request_id, "method": method, "params": params})
        while True:
            message = self.transport.receive(timeout)
            if message is None:
                raise RuntimeFailure("agent_exited")
            if message.get("id") == request_id and "method" not in message:
                if "error" in message or not isinstance(message.get("result"), dict):
                    raise RuntimeFailure("agent_start_failed" if method != "session/prompt" else "agent_exited")
                return message["result"]
            self._dispatch(message)

    def _dispatch(self, message: dict[str, Any]) -> None:
        method = message.get("method")
        if not isinstance(method, str):
            return  # an answer to nothing we asked: dropped
        params = message.get("params") if isinstance(message.get("params"), dict) else {}
        if "id" not in message:
            if method == "session/update":
                self._update(params)
            return
        if method == "session/request_permission":
            self._reply(message["id"], {"outcome": self._permission(params)})
            return
        self.transport.send(
            {"jsonrpc": "2.0", "id": message["id"], "error": {"code": METHOD_NOT_FOUND, "message": "not offered"}}
        )

    def _reply(self, request_id: object, result: dict[str, Any]) -> None:
        self.transport.send({"jsonrpc": "2.0", "id": request_id, "result": result})

    @staticmethod
    def _permission(params: Mapping[str, Any]) -> dict[str, Any]:
        call = params.get("toolCall")
        kind = call.get("kind") if isinstance(call, dict) else None
        options = [item for item in params.get("options") or () if isinstance(item, dict)]
        wanted = ALLOW_KINDS if kind in PERMITTED_KINDS else REJECT_KINDS
        for option in options:
            if option.get("kind") in wanted and isinstance(option.get("optionId"), str):
                return {"outcome": "selected", "optionId": option["optionId"]}
        return {"outcome": "cancelled"}

    def _update(self, params: Mapping[str, Any]) -> None:
        update = params.get("update")
        if params.get("sessionId") != self.session_id or not isinstance(update, dict):
            return
        self.updates += 1
        kind = update.get("sessionUpdate")
        content = update.get("content")
        if kind == "agent_message_chunk" and isinstance(content, dict) and content.get("type") == "text":
            text = content.get("text")
            if isinstance(text, str):
                self._text.append(text)
        self.sink("update", {"kind": kind if isinstance(kind, str) else "unknown"})


class LineTransport:
    """``Transport`` over a pair of binary streams (the program's stdout and stdin), one JSON message per line; a line
    above ``MAX_LINE`` or that is no JSON object ends the transport (the program is then treated as ended)."""

    def __init__(self, reader: Any, writer: Any) -> None:
        self.reader = reader
        self.writer = writer
        self._write = threading.Lock()

    def send(self, message: Mapping[str, Any]) -> None:
        data = json.dumps(message, separators=(",", ":"), ensure_ascii=True).encode("ascii") + b"\n"
        with self._write:
            self.writer.write(data)
            self.writer.flush()

    def receive(self, timeout: float | None) -> dict[str, Any] | None:
        del timeout  # the reader thread of the session bounds the wait (the unit's runtime limit ends the process)
        while True:
            line = self.reader.readline(MAX_LINE + 1)
            if not line or len(line) > MAX_LINE:
                return None
            if not line.strip():
                continue
            try:
                value = json.loads(line)
            except ValueError:
                return None
            return value if isinstance(value, dict) else None
