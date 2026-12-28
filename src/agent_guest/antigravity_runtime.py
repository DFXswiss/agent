"""The third agent program, ``antigravity-cli`` (``agy``), driven over the Agent Client Protocol (ADR-1027 section 9).

``agy acp`` is the program's own ACP server (https://antigravity.google/docs/cli/acp/): JSON-RPC 2.0, one message per
line, over stdin and stdout, protocol version 1. The guest is the ACP client; the program runs as the session account
in the same transient unit as the other programs (ADR-021 acceptance, 05-runner.md section 4.3: systemd hardening,
``IPAddressAllow=localhost`` and the Landlock launcher with exec of the program's binary only), in pipe mode. The
session manager selects it only for a start that names ``agent_program`` ``antigravity-cli`` and only while the
root-owned golden build manifest attests the pinned capability (``load_capability``).

Model access (ADR-538 section 3, ADR-1027): the program runs in its API-key mode (settings ``modelProvider``
``gemini``, the only mode that can be pointed at a gateway) with ``GOOGLE_GEMINI_BASE_URL`` at the guest gateway's
``/model/google`` and the **session token** as ``GEMINI_API_KEY`` (sent as ``x-goog-api-key``); the gateway checks the
``gemini`` wire (``wires.py``) and its only upstream is the central model relay. No provider key and no login ever
reaches the VM: ``--login`` is never on the command line, and access kinds other than ``api_key`` do not start.

``AcpRuntime`` (every message goes through ``Transport``):

0. Only access kind ``api_key`` starts (owner point ADR-1027 section 12 a and b: a login's token must never reach the
   VM); any other kind is ``combination_unavailable`` detail ``relay`` before the program is asked anything.
1. ``initialize`` with ``protocolVersion`` 1 and no client capability (no file system, no terminal); another protocol
   version, or a program that does not offer HTTP MCP servers (``agentCapabilities.mcpCapabilities.http``), fails the
   start.
2. ``session/new`` with the workspace as ``cwd`` and the platform's MCP server exactly as Claude Code gets it
   (``images/mcp.json``: ``http``, ``/mcp`` of the guest, the session token as bearer; the guest's MCP server serves
   the session's allow-list), or ``session/load`` of the session's conversation when the program offers
   ``loadSession`` and one is given; both with the hub's disabled built-in tools filtered out
   (``_meta.agy.disabledTools``, ``ToolLists``). The session manager delivers no prompt before the program listed the
   tools.
3. ``session/set_model`` with the hub's model exactly as the program lists it (the family's allow-list is the hub's,
   ``agent_hub.agents.programs``); a model the program does not list is ``model_not_allowed`` - never another model,
   never another program (no fallback). Without a model (the hub named none) no ``session/set_model`` is sent: the
   program runs its own default (ADR-1027 section 12 e).
4. ``prompt(text)`` -> ``session/prompt``; its ``stopReason`` ends the turn (``Outcome``). ``interrupt`` sends
   ``session/cancel``; the turn then ends ``cancelled``.
5. Requests of the program: ``session/request_permission`` is answered from the hub's permitted kinds (``ToolLists``,
   rule E-76) and the guest's policy for every location of the call
   (``paths``, ``path_check``: an edit names at least one location strictly inside the workspace, no protected name
   of ``policy`` or ``PROGRAM_PROTECTED``; a read only inside the workspace); executing, fetching, deleting, moving,
   everything else and every refused location take the program's reject option, else ``cancelled``; every other
   request gets ``-32601``. ``session/update``
   notifications of the session are counted, their text chunks collected, and passed to the sink.

``AcpSession`` adapts it to the session manager's worker interface of the second program (``codex_stdio``: ``start``,
``turn``, ``interrupt``, ``teardown`` with the same result types): one ``session.output`` record per completed turn, the
outcome of each prompt ID kept for a repeated delivery (bounded, ``REMEMBERED_PROMPTS``), and every failure a typed
code without the program's diagnostics.

Standard library only; the transport and the sink are injected, so tests run against a fake ``agy`` over stdio.
"""

from __future__ import annotations

import contextlib
import json
import re
import threading
from collections import OrderedDict
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Protocol

from agent_guest.codex_stdio import (
    FailureCode,
    InterruptResult,
    OpenResult,
    ProtocolFailure,
    TeardownResult,
    TurnResult,
)
from agent_guest.policy import Policy
from agent_guest.transcript import MAX_TEXT, Record, cut

PROGRAM = "antigravity-cli"
CAPABILITY = "antigravity-cli-1.5.30"
BINARY = "/opt/agy/agy"
SHA256 = "7e03cd5ba796e4ee2c961e3085a1fe6561e7bb554e5f27f4c7535171c33ed192"
"""The pinned release archive (``agy_tarball_sha256`` of ``images/versions.json``)."""
MANIFEST_KEY = "antigravity_cli"
PROTOCOL_VERSION = 1
GATEWAY_BASE = "http://127.0.0.1:7700/model/google"
MCP_URL = "http://127.0.0.1:7700/mcp"
SETTINGS_PATH = ".gemini/antigravity-cli/settings.json"
"""The program's settings file below the session home (its ``--app-data-dir`` default)."""
SETTINGS = {"modelProvider": "gemini", "disableSlashCommands": True}
MODEL_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9._:/@+-]{0,127}")
"""The form of a model ID (which models a session may run is the hub's list, `agent_hub.agents.programs`)."""


@dataclass(frozen=True)
class ToolLists:
    """The hub's tool lists of the session (``tools`` of the start, ``agent_hub.agents.programs.PROGRAM_TOOLS``, rule
    E-76): the kinds a permission request may be allowed for, and the program's built-in tools filtered out of the
    session (``_meta.agy.disabledTools`` of ``session/new`` and ``session/load``). The guest decides neither list; it
    checks only each location of an allowed kind against its policy (``path_check``)."""

    permitted_kinds: frozenset[str] = frozenset()
    disabled_tools: tuple[str, ...] = ()


PROGRAM_PROTECTED = frozenset({".agents", ".gemini", ".codex", "gemini.md"})
"""Names below the workspace the programs load as configuration or instructions (``.agents/mcp_config.json``, the
workspace's MCP servers of antigravity.google/docs/mcp; ``.gemini``; ``.codex``; ``GEMINI.md``), protected for an edit
in addition to the guest policy's names (``policy.PROTECTED_DIRS``/``PROTECTED_FILES``: ``.claude``, ``.git``,
``AGENTS.md`` and the others)."""
PathCheck = Callable[[str, str], bool]
"""``(kind, path) -> allowed``: the guest's decision for one location of a permission request."""
ALLOW_KINDS = ("allow_once",)
REJECT_KINDS = ("reject_once", "reject_always")
STOP_REASONS = frozenset({"end_turn", "max_tokens", "max_turn_requests", "refusal", "cancelled"})
MAX_LINE = 4 * 1024 * 1024
READ_CHUNK = 64 * 1024
METHOD_NOT_FOUND = -32601
REMEMBERED_PROMPTS = 256
_PROMPT_ID_RE = re.compile(r"[A-Za-z0-9._:-]{1,128}")


@dataclass(frozen=True)
class Capability:
    """The one program artifact this guest accepts."""

    name: str = CAPABILITY
    binary: str = BINARY
    sha256: str = SHA256


def load_capability(build_file: str) -> Capability | None:
    """The pinned capability only when the trusted build manifest attests exactly it; anything else enables nothing."""
    try:
        value = json.loads(Path(build_file).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    entry = value.get(MANIFEST_KEY) if isinstance(value, dict) else None
    if entry != {"capability": CAPABILITY, "sha256": SHA256}:
        return None
    return Capability()


class RuntimeFailure(Exception):
    """The program cannot run this session; ``code`` is the failure (``detail`` for ``combination_unavailable``)."""

    def __init__(self, code: str, detail: str | None = None) -> None:
        super().__init__(code)
        self.code = code
        self.detail = detail


class Transport(Protocol):
    """One JSON-RPC peer over the program's stdio: ``send`` writes one message (``OSError`` or ``ValueError`` once
    nobody reads it any more), ``receive`` returns the next one or None once the program's output ended (or a line was
    no JSON object)."""

    def send(self, message: Mapping[str, Any]) -> None: ...

    def receive(self, timeout: float | None) -> dict[str, Any] | None: ...


def model_of(model_id: str | None) -> str | None:
    """The program's model ID of a session's model (step 3): the hub's model, None for the program's own default; a
    malformed one is ``model_not_allowed``."""
    if model_id is None:
        return None
    if not MODEL_RE.fullmatch(model_id):
        raise RuntimeFailure("model_not_allowed")
    return model_id


def environment(token: str) -> dict[str, str]:
    """The program's model variables in the session unit: the gateway as its base URL and the session token as its
    key; nothing of the person or the runner."""
    return {"GOOGLE_GEMINI_BASE_URL": GATEWAY_BASE, "GEMINI_API_KEY": token}


def settings_text() -> str:
    """The root-owned settings file of the session home (``SETTINGS``)."""
    return json.dumps(SETTINGS, sort_keys=True, separators=(",", ":"))


def argv(binary: str = BINARY) -> list[str]:
    """``agy acp``: the ACP server over stdio, telemetry off; no ``--login``, no prompt on the command line.
    ``--process-per-session``: "required for HTTP MCP servers that your editor configures" (antigravity.google
    docs/ide/extensions/acp) - the platform's MCP server of ``session/new`` is one."""
    return [binary, "acp", "--process-per-session", "--disable-telemetry"]


def path_check(rules: Policy) -> PathCheck:
    """The guest's decision for a location of a permission request: an ``edit`` as the policy decides ``Write``
    (strictly inside the workspace, no protected name, no hard link) and no name of ``PROGRAM_PROTECTED`` below the
    workspace; every other kind as the policy decides ``Read`` (inside the workspace or the own harness file)."""

    def allowed(kind: str, path: str) -> bool:
        if kind != "edit":
            return rules.evaluate("Read", {"file_path": path}).decision == "allow"
        decision = rules.evaluate("Write", {"file_path": path})
        if decision.decision != "allow":
            return False
        # the workspace (/srv/sessions/<id>/work) holds none of these names itself: every segment counts, of the path
        # as asked and as resolved
        names = {segment.casefold() for value in (path, decision.path or "") for segment in value.split("/")}
        return names.isdisjoint(PROGRAM_PROTECTED)

    return allowed


@dataclass(frozen=True)
class Outcome:
    turn: int
    stop_reason: str
    text: str
    truncated: bool = False


@dataclass
class AcpRuntime:
    """One ``agy acp`` process of one session (module docstring)."""

    transport: Transport
    workspace: str
    token: str
    model_id: str | None
    sink: Callable[[str, dict[str, Any]], None] = lambda kind, body: None
    paths: PathCheck = lambda kind, path: False
    """The guest's decision for the locations of a permission request (``path_check``); by default none is allowed."""
    access: str = "api_key"
    tools: ToolLists = field(default_factory=ToolLists)
    """The hub's tool lists (``ToolLists``); by default no kind is allowed and no tool filtered."""
    timeout: float = 120.0
    conversation: str | None = None
    session_id: str | None = field(default=None, init=False)
    updates: int = field(default=0, init=False)
    _next_id: int = field(default=0, init=False)
    _turn: int = field(default=0, init=False)
    _text: list[str] = field(default_factory=list, init=False)
    _size: int = field(default=0, init=False)
    _truncated: bool = field(default=False, init=False)
    _lock: threading.Lock = field(default_factory=threading.Lock, init=False)

    def start(self) -> str:
        """Steps 0-3 of the module docstring; the ACP session ID. ``RuntimeFailure`` when the program cannot run it."""
        if self.access != "api_key":
            raise RuntimeFailure("combination_unavailable", "relay")
        model = model_of(self.model_id)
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
        found = answer.get("agentCapabilities")
        capabilities: dict[str, Any] = found if isinstance(found, dict) else {}
        loads = capabilities.get("loadSession") is True
        mcp = capabilities.get("mcpCapabilities")
        if not isinstance(mcp, dict) or mcp.get("http") is not True:
            # ACP: a client sends an HTTP MCP server only to an agent that offers it; without the platform's tools
            # the session does not run (as Claude Code's, HOT-09)
            raise RuntimeFailure("agent_start_failed")
        servers = [
            {
                "type": "http",
                "name": "platform",
                "url": MCP_URL,
                "headers": [{"name": "Authorization", "value": f"Bearer {self.token}"}],
            }
        ]
        meta = {"agy": {"disabledTools": list(self.tools.disabled_tools)}}
        common = {"cwd": self.workspace, "mcpServers": servers, "_meta": meta}
        session_id: object
        if self.conversation is not None and loads:
            loaded = self._call("session/load", {"sessionId": self.conversation, **common})
            session_id, models = self.conversation, loaded.get("models")
        else:
            created = self._call("session/new", common)
            session_id, models = created.get("sessionId"), created.get("models")
        if not isinstance(session_id, str) or not session_id:
            raise RuntimeFailure("agent_start_failed")
        self.session_id = session_id
        if model is None:
            return session_id  # the program's own default model: no session/set_model (ADR-1027 section 12 e)
        available = models.get("availableModels") if isinstance(models, dict) else None
        names = {item.get("modelId") for item in available or () if isinstance(item, dict)}
        if model not in names:
            raise RuntimeFailure("model_not_allowed")
        self._call("session/set_model", {"sessionId": session_id, "modelId": model})
        return session_id

    def prompt(self, text: str) -> Outcome:
        """One turn (step 4)."""
        if self.session_id is None:
            raise RuntimeFailure("agent_start_failed")
        with self._lock:
            self._turn += 1
            self._text, self._size, self._truncated = [], 0, False
            turn = self._turn
        answer = self._call(
            "session/prompt", {"sessionId": self.session_id, "prompt": [{"type": "text", "text": text}]}, wait=None
        )
        reason = answer.get("stopReason")
        if reason not in STOP_REASONS:
            raise RuntimeFailure("agent_exited")
        outcome = Outcome(turn, str(reason), "".join(self._text), self._truncated)
        self.sink("turn.ended", {"turn": turn, "stop_reason": outcome.stop_reason})
        return outcome

    def interrupt(self) -> bool:
        """``session/cancel`` (a notification): the running turn ends ``cancelled``; False before a session exists.
        ``RuntimeFailure`` when the program has ended."""
        if self.session_id is None:
            return False
        self._send({"jsonrpc": "2.0", "method": "session/cancel", "params": {"sessionId": self.session_id}})
        return True

    def _send(self, message: Mapping[str, Any]) -> None:
        """A program that ended before it read the message has ended: ``agent_exited``, as when its output ends."""
        try:
            self.transport.send(message)
        except (OSError, ValueError) as error:  # ValueError: a stream that was closed meanwhile
            raise RuntimeFailure("agent_exited") from error

    def _call(self, method: str, params: dict[str, Any], *, wait: float | str | None = "default") -> dict[str, Any]:
        timeout = self.timeout if wait == "default" else wait
        assert timeout is None or isinstance(timeout, float)
        with self._lock:
            self._next_id += 1
            request_id = self._next_id
        self._send({"jsonrpc": "2.0", "id": request_id, "method": method, "params": params})
        while True:
            message = self.transport.receive(timeout)
            if message is None:
                raise RuntimeFailure("agent_exited")
            if message.get("id") == request_id and "method" not in message:
                result = message.get("result")
                if "error" in message or not isinstance(result, dict):
                    raise RuntimeFailure("agent_start_failed" if method != "session/prompt" else "agent_exited")
                return result
            self._dispatch(message)

    def _dispatch(self, message: dict[str, Any]) -> None:
        method = message.get("method")
        if not isinstance(method, str):
            return  # an answer to nothing we asked: dropped
        found = message.get("params")
        params: dict[str, Any] = found if isinstance(found, dict) else {}
        if "id" not in message:
            if method == "session/update":
                self._update(params)
            return
        if method == "session/request_permission":
            self._send(
                {"jsonrpc": "2.0", "id": message["id"], "result": {"outcome": self._permission(params)}}
            )
            return
        self._send(
            {"jsonrpc": "2.0", "id": message["id"], "error": {"code": METHOD_NOT_FOUND, "message": "not offered"}}
        )

    def _permitted(self, call: object) -> bool:
        """Step 5: a permitted kind, and every location the guest allows (an ``edit`` names at least one)."""
        if not isinstance(call, dict) or call.get("kind") not in self.tools.permitted_kinds:
            return False
        kind = str(call["kind"])
        found = call.get("locations")
        locations = found if isinstance(found, list) else []
        paths = [item.get("path") if isinstance(item, dict) else None for item in locations]
        if kind == "edit" and not paths:
            return False
        return all(isinstance(path, str) and self.paths(kind, path) for path in paths)

    def _permission(self, params: Mapping[str, Any]) -> dict[str, Any]:
        options = [item for item in params.get("options") or () if isinstance(item, dict)]
        wanted = ALLOW_KINDS if self._permitted(params.get("toolCall")) else REJECT_KINDS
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
                accepted, cut_here = cut(text, max(0, MAX_TEXT - self._size))
                self._truncated = self._truncated or cut_here
                if accepted:
                    self._text.append(accepted)
                    self._size += len(accepted.encode("utf-8"))
        self.sink("update", {"kind": kind if isinstance(kind, str) else "unknown"})


class LineTransport:
    """``Transport`` over a pair of binary streams (the program's stdout and stdin), one JSON message per line; a line
    above ``MAX_LINE`` or that is no JSON object ends the transport."""

    def __init__(self, reader: Any, writer: Any) -> None:
        self.reader = reader
        self.writer = writer
        self._write = threading.Lock()

    def send(self, message: Mapping[str, Any]) -> None:
        data = json.dumps(message, separators=(",", ":"), ensure_ascii=True).encode("ascii") + b"\n"
        with self._write:
            self.writer.write(data)
            self.writer.flush()

    def close(self) -> None:
        """Close both streams, as ``codex_runtime.PipeTransport`` does: what a program that ended left unread in the
        buffer is written once more by the close and is no error."""
        for stream in (self.writer, self.reader):
            with contextlib.suppress(OSError, ValueError):
                stream.close()

    def receive(self, timeout: float | None) -> dict[str, Any] | None:
        del timeout  # the unit's runtime limit bounds the wait (the program ends with it)
        while True:
            line = self.reader.readline(MAX_LINE + 1)
            if not line or len(line) > MAX_LINE:
                return None
            if not line.strip():
                continue
            return _object(line)


class ChunkTransport:
    """``Transport`` over the session manager's byte transport (``codex_runtime.PipeTransport``: ``write``,
    ``read(size, timeout)`` with ``TimeoutError``, ``close``)."""

    def __init__(self, pipe: Any) -> None:
        self.pipe = pipe
        self.buffer = bytearray()
        self._write = threading.Lock()

    def send(self, message: Mapping[str, Any]) -> None:
        data = json.dumps(message, separators=(",", ":"), ensure_ascii=True).encode("ascii") + b"\n"
        with self._write:
            self.pipe.write(data)

    def receive(self, timeout: float | None) -> dict[str, Any] | None:
        while True:
            newline = self.buffer.find(b"\n")
            if newline >= 0:
                line = bytes(self.buffer[:newline])
                del self.buffer[: newline + 1]
                if not line.strip():
                    continue
                return _object(line)
            if len(self.buffer) > MAX_LINE:
                return None
            try:
                chunk = self.pipe.read(READ_CHUNK, 3600.0 if timeout is None else timeout)
            except (TimeoutError, OSError):
                return None
            if not chunk:
                return None
            self.buffer.extend(chunk)


def _object(line: bytes) -> dict[str, Any] | None:
    try:
        value = json.loads(line)
    except ValueError:
        return None
    return value if isinstance(value, dict) else None


@dataclass
class AcpSession:
    """``AcpRuntime`` behind the session manager's worker interface (module docstring)."""

    runtime: AcpRuntime
    close: Callable[[], None] = lambda: None
    instructions: str | None = None
    """The session's harness text: the program gets it ahead of the first prompt of its conversation, as its own text
    block (the protocol has no system prompt of the client)."""
    _prompts: OrderedDict[str, TurnResult] = field(default_factory=OrderedDict, init=False)
    _thread_id: str | None = field(default=None, init=False)
    _closed: bool = field(default=False, init=False)
    _running: str | None = field(default=None, init=False)
    _lock: threading.Lock = field(default_factory=threading.Lock, init=False)

    def start(self) -> OpenResult:
        try:
            self._thread_id = self.runtime.start()
        except RuntimeFailure as failure:
            code = FailureCode.PROCESS_EXITED if failure.code == "agent_exited" else FailureCode.INVALID_CONFIGURATION
            self.teardown()
            return OpenResult(failure=ProtocolFailure(code))
        return OpenResult(thread_id=self._thread_id)

    def turn(self, prompt_id: object, text: object) -> TurnResult:
        if not isinstance(prompt_id, str) or not _PROMPT_ID_RE.fullmatch(prompt_id) or not isinstance(text, str):
            return TurnResult(prompt_id="", failure=ProtocolFailure(FailureCode.INVALID_PROMPT))
        with self._lock:
            known = self._prompts.get(prompt_id)
            if known is not None:
                return TurnResult(**{**known.__dict__, "replayed": True})
            if self._closed:
                return TurnResult(prompt_id=prompt_id, failure=ProtocolFailure(FailureCode.CLOSED))
            if self._running is not None:
                return TurnResult(prompt_id=prompt_id, failure=ProtocolFailure(FailureCode.ALREADY_RUNNING))
            self._running = prompt_id
            first, self.instructions = self.instructions, None
        try:
            outcome = self.runtime.prompt(text if first is None else f"{first}\n\n{text}")
        except RuntimeFailure:
            result = TurnResult(
                prompt_id=prompt_id, thread_id=self._thread_id, failure=ProtocolFailure(FailureCode.PROCESS_EXITED)
            )
            self._remember(prompt_id, result)
            self.teardown()
            return result
        if outcome.stop_reason == "cancelled":
            result = TurnResult(prompt_id, self._thread_id, failure=ProtocolFailure(FailureCode.INTERRUPTED))
        elif outcome.stop_reason == "refusal":
            result = TurnResult(prompt_id, self._thread_id, failure=ProtocolFailure(FailureCode.TURN_FAILED))
        else:
            body: dict[str, Any] = {
                "message_id": f"acp-{outcome.turn}",
                "role": "assistant",
                "text": outcome.text,
                "turn": outcome.turn,
                "stop_reason": "completed",
            }
            if outcome.truncated:
                body["truncated"] = True
            record = Record("session.output", body, f"acp-{outcome.turn}")
            result = TurnResult(prompt_id, self._thread_id, f"acp-{outcome.turn}", record, truncated=outcome.truncated)
        self._remember(prompt_id, result)
        return result

    def interrupt(self) -> InterruptResult:
        with self._lock:
            running, closed = self._running, self._closed
        if closed:
            return InterruptResult(failure=ProtocolFailure(FailureCode.CLOSED))
        try:
            sent = running is not None and self.runtime.interrupt()
        except RuntimeFailure:  # the turn ends with the program by itself
            return InterruptResult(failure=ProtocolFailure(FailureCode.PROCESS_EXITED))
        if not sent:
            return InterruptResult(failure=ProtocolFailure(FailureCode.NO_ACTIVE_TURN))
        return InterruptResult(thread_id=self._thread_id, sent=True)

    def teardown(self) -> TeardownResult:
        with self._lock:
            if self._closed:
                return TeardownResult(already_closed=True)
            self._closed = True
        try:
            self.close()
        except Exception:
            return TeardownResult(already_closed=False, failure=ProtocolFailure(FailureCode.TEARDOWN_FAILED))
        return TeardownResult(already_closed=False)

    def _remember(self, prompt_id: str, result: TurnResult) -> None:
        with self._lock:
            self._running = None
            self._prompts[prompt_id] = result
            while len(self._prompts) > REMEMBERED_PROMPTS:
                self._prompts.popitem(last=False)


def session(
    pipe: Any,
    workspace: str,
    token: str,
    *,
    model_id: str | None,
    access: str,
    paths: PathCheck,
    instructions: str | None = None,
    tools: ToolLists | None = None,
) -> AcpSession:
    """The worker's session over the unit's byte transport; ``paths`` decides the locations of its permission requests
    (``path_check`` of the session's policy), ``tools`` are the hub's tool lists."""
    runtime = AcpRuntime(
        ChunkTransport(pipe),
        workspace=workspace,
        token=token,
        model_id=model_id,
        access=access,
        paths=paths,
        tools=tools or ToolLists(),
    )

    def close() -> None:
        with contextlib.suppress(Exception):
            pipe.close()

    return AcpSession(runtime, close, instructions)
