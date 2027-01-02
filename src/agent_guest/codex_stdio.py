"""Bounded Codex app-server stdio protocol for an injected trusted transport (ADR-1027 section 9; carried over from
#431 by joshuakrueger-dfx).

``CodexStdioSession`` owns only the structured exchange with an already-running app-server process.  It never
starts a process and never receives credentials.  ``sessions.SessionManager`` may inject the transport of the
optional, capability-gated systemd unit; without the exact root-owned image attestation Claude remains the only
enabled runtime.  Image and sandbox acceptance remain independent requirements under ADR-021.

The protocol is one JSON object per UTF-8 line.  Initialization starts one thread with fixed provider, approval and
sandbox selections.  Prompt text is used only as the text item of ``turn/start``; it cannot select a thread, model,
provider or permission.  The guest executes no server request itself (ADR-1027 amendment of 2026-12-13, point 5): a
file change approval (``item/fileChange/requestApproval``) is answered ``accept`` only when every location the
program announced for that item (``item/started``, ``item/updated``: each path and each rename target) passes the
session's path check, the rights profile's write right included (``paths``), and ``decline`` otherwise - also when
the item, its thread or its locations cannot be matched (fail closed); the program then applies or drops the change.
Every other server request with a representable id receives one generic ``Unsupported`` error without reflecting its
method, parameters or diagnostics.

Every public failure is a ``ProtocolFailure`` containing only a typed code.  In particular, app-server errors and
``response.failed`` payloads are never forwarded.  A turn the program itself ended as failed (``turn/completed`` with
status ``failed``) also names its error class, one of ``policy.STOP_ERRORS`` (``stop_error``), never the program's text;
the exchange goes on and takes the next turn.  Any other status is no end of a turn and breaks the protocol.  Lines,
messages, prompts, remembered prompt ids and normalized assistant output are bounded.  A prompt id is consumed before
dispatch, so retrying it can never start a second turn, including after a write, read or protocol failure.
"""

from __future__ import annotations

import contextlib
import hashlib
import json
import math
import os
import re
import threading
import time
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field, replace
from enum import StrEnum
from typing import Any, Protocol, TypeGuard

from agent_guest.transcript import MAX_TEXT, Record, cut

CLIENT_NAME = "agent-guest"
CLIENT_VERSION = "1"
MODEL_PROVIDER = "agent-gateway"
APPROVAL_POLICY = "untrusted"
SANDBOX_MODE = "danger-full-access"
"""ADR-1027 amendment of 2026-12-13 (a layer-1 change): the program's own sandbox needs user namespaces, which the
session unit refuses (ATK-31), so it is off; the OS layer of the unit keeps writes to the session's directories, exec
to the program's binary and egress to the gateway port, and every file change of the program is asked for
(``untrusted``) and decided by the guest against the session's policy (``FILE_CHANGE_APPROVAL``, ``paths``) - the
mechanism of the third program's permission requests."""
FILE_CHANGE_APPROVAL = "item/fileChange/requestApproval"
ACCEPT, DECLINE = "accept", "decline"
PathCheck = Callable[[str, str], bool]
"""``(kind, path) -> allowed``: the session policy's decision for one location (``antigravity_runtime.path_check``);
the program's file changes are asked as kind ``edit``."""
MAX_LINE = 4 * 1024 * 1024
READ_CHUNK = 64 * 1024
MAX_MESSAGES = 65536
MAX_PROMPT = MAX_LINE - 256 * 1024
"""The most a turn's text may take in the program's line (``prompt_size``). It holds every prompt the platform takes
(``text_256k`` of ``guest/objects.json``: 262144 characters, normalised at most 12 bytes each) with its sender line and
the facts of the session notice (67588 characters, escaped at most 6 bytes each), so a prompt the first program takes
never fails a session of the second; the rest of the line is the request around it."""
REMEMBERED_PROMPTS = 256
"""Outcomes kept for the replay of a repeated prompt ID: a bound of memory, not of the session - the oldest outcome is
forgotten for a new one, and no prompt is ever refused for the count."""
MAX_REQUEST_ID = 9007199254740991
COMPACTION_ITEM = "contextCompaction"
"""The ``type`` of the thread item the program announces a shortening of the conversation with: ``item/started`` when it
begins and ``item/completed`` with the same item ID when the conversation is shorter. Source:
``ContextCompactionThreadItem`` in ``v2/ItemStartedNotification.json`` and ``v2/ItemCompletedNotification.json`` of the
schema the pinned 0.166.0 writes with ``app-server generate-json-schema``, which marks ``thread/compacted`` as
deprecated. Run against a stand-in provider, that version announced no end of one that failed or was interrupted."""
MAX_COMPACTIONS = 256
"""The shortenings of one turn ``on_compaction`` is told of, and the ends of shortenings that wait for the guest at once
(``codex_terminal.Tap``): a bound of memory and of the journal. What goes beyond it is left out without an error."""
COMPACTION_SECONDS = 600.0
"""How long after its start a shortening may ask the model (``CodexStdioSession.shortening``): as long as the gateway
waits for one answer (``relay_gateway.READ_TIMEOUT``)."""
DEFAULT_TIMEOUT = 30.0
UNSUPPORTED_CODE = -32601
UNSUPPORTED_MESSAGE = "Unsupported"

_PROMPT_ID_RE = re.compile(r"[A-Za-z0-9._:-]{1,128}")
_PROTOCOL_ID_RE = re.compile(r"[A-Za-z0-9._:-]{1,256}")
_MODEL_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9._:/@+-]{0,199}")


def prompt_size(text: str) -> int:
    """The bytes ``text`` takes in a line to the program, escapes included."""
    return len(json.dumps(text, ensure_ascii=False).encode("utf-8", "surrogatepass"))


@dataclass(frozen=True)
class Compaction:
    """A shortening the program announces as an item of a turn."""

    thread_id: str
    turn_id: str
    item_id: str

    @classmethod
    def of(cls, params: object) -> Compaction | None:
        """The shortening a notification is about; None for every other item."""
        item = params.get("item") if isinstance(params, dict) else None
        if not isinstance(params, dict) or not isinstance(item, dict) or item.get("type") != COMPACTION_ITEM:
            return None
        ids = (params.get("threadId"), params.get("turnId"), item.get("id"))
        found = [value for value in ids if isinstance(value, str) and _PROTOCOL_ID_RE.fullmatch(value)]
        return cls(*found) if len(found) == len(ids) else None


@dataclass
class CompactionEnds:
    """Tells the end of an announced shortening from every other message. It is charged to no limit of a turn's
    messages, bytes or time, and that gives the program no way around one: each belongs to one beginning, which is
    charged."""

    _begun: Compaction | None = None

    def ended(self, message: Mapping[str, Any]) -> Compaction | None:
        """The shortening ``message`` ends, if it is the one that began last; every message is shown once, in order."""
        method = message.get("method")
        if "id" in message or method not in ("item/started", "item/completed"):
            return None
        found = Compaction.of(message.get("params"))
        if found is None or (method == "item/completed" and found != self._begun):
            return None
        self._begun = found if method == "item/started" else None
        return None if method == "item/started" else found


class FailureCode(StrEnum):
    """Stable failure categories; none contains app-server or transport detail."""

    INVALID_CONFIGURATION = "invalid_configuration"
    INVALID_PROMPT = "invalid_prompt"
    PROMPT_CONFLICT = "prompt_conflict"
    NOT_STARTED = "not_started"
    ALREADY_RUNNING = "already_running"
    NO_ACTIVE_TURN = "no_active_turn"
    TURN_NOT_STARTED = "turn_not_started"
    CLOSED = "closed"
    TIMEOUT = "timeout"
    PROCESS_EXITED = "process_exited"
    PARTIAL_READ = "partial_read"
    READ_FAILED = "read_failed"
    WRITE_FAILED = "write_failed"
    LINE_TOO_LARGE = "line_too_large"
    INVALID_ENCODING = "invalid_encoding"
    INVALID_MESSAGE = "invalid_message"
    MESSAGE_LIMIT = "message_limit"
    RESPONSE_FAILED = "response_failed"
    PROTOCOL_ERROR = "protocol_error"
    TURN_FAILED = "turn_failed"
    INTERRUPTED = "interrupted"
    CALLBACK_FAILED = "callback_failed"
    TEARDOWN_FAILED = "teardown_failed"


@dataclass(frozen=True)
class ProtocolFailure:
    code: FailureCode
    stop_error: str | None = None
    """Only with ``TURN_FAILED`` of the program's own turn end: its error class (``stop_error``)."""


UNKNOWN_ERROR = "unknown"
"""The class of an error the program does not name, or names by one that says nothing more: as the first program's."""
TURN_ERRORS = {
    "usageLimitExceeded": "rate_limit",
    "rateLimitExceeded": "rate_limit",
    "serverOverloaded": "overloaded",
    "flexUnavailable": "overloaded",
    "policyCapacityUnavailable": "overloaded",
    "internalServerError": "server_error",
    "unauthorized": "authentication_failed",
    "modelNotFound": "model_not_found",
    "badRequest": "invalid_request",
    "contextWindowExceeded": "invalid_request",
}
"""The named errors of a failed turn and their class in ``policy.STOP_ERRORS``; every other name is ``UNKNOWN_ERROR``.
Source: ``params.turn.error.codexErrorInfo`` of ``v2/TurnCompletedNotification.json``, the schema the pinned 0.166.0
writes with ``app-server generate-json-schema``."""
HTTP_ERRORS = frozenset(
    {
        "httpConnectionFailed",
        "responseStreamConnectionFailed",
        "responseStreamDisconnected",
        "responseTooManyFailedAttempts",
    }
)
"""The errors of the same schema that are an object of one key with the ``httpStatusCode`` (null: no answer)."""
HTTP_STATUS_ERRORS = {
    400: "invalid_request",
    401: "authentication_failed",
    402: "billing_error",
    403: "authentication_failed",
    404: "model_not_found",
    429: "rate_limit",
    503: "overloaded",
    529: "overloaded",
}


def stop_error(turn: Mapping[str, Any]) -> str:
    """The class of a failed ``turn``'s error, one of ``policy.STOP_ERRORS``. A lost connection without an answer is the
    provider's side as well (``server_error``): it passes, and the platform continues such a turn by itself."""
    error = turn.get("error")
    info = error.get("codexErrorInfo") if isinstance(error, dict) else None
    if isinstance(info, str):
        return TURN_ERRORS.get(info, UNKNOWN_ERROR)
    if not isinstance(info, dict) or len(info) != 1:
        return UNKNOWN_ERROR
    [(name, detail)] = info.items()
    if name not in HTTP_ERRORS:
        return UNKNOWN_ERROR
    status = detail.get("httpStatusCode") if isinstance(detail, dict) else None
    if type(status) is not int:
        return "server_error"
    return HTTP_STATUS_ERRORS.get(status, "server_error" if status >= 500 else UNKNOWN_ERROR)


def end_failure(turn: object) -> ProtocolFailure | None:
    """How the ``turn`` of a ``turn/completed`` failed; None when it completed. Only ``PROTOCOL_ERROR``, a status that
    is no end of a turn, breaks the exchange."""
    ended = turn if isinstance(turn, dict) else {}
    status = ended.get("status")
    if status == "completed":
        return None
    if status == "interrupted":
        return ProtocolFailure(FailureCode.INTERRUPTED)
    if status == "failed":
        return ProtocolFailure(FailureCode.TURN_FAILED, stop_error(ended))
    return ProtocolFailure(FailureCode.PROTOCOL_ERROR)


@dataclass(frozen=True)
class ThreadConfig:
    """Trusted per-unit selection.  Provider, approvals and sandbox are intentionally not fields."""

    model_id: str | None
    """The model the hub named; None: the program's own default (``thread/start`` without ``model``, ADR-1027 section
    12 e)."""
    workspace: str
    developer_instructions: str | None = None
    resume_thread_id: str | None = None
    """The thread to continue (``thread/resume``, ADR-1027 requirement of the owner's decision of 2026-12-14): the
    thread ID of the session's own conversation - a resume in this sandbox or a restored checkpoint, whose rollout the
    guest put back below the program's state directory (``contexts.restore``); None starts a new thread
    (``thread/start``). The request names the thread by its ID only: the pinned version finds the rollout in its state
    directory itself, also in a restored one that holds nothing but the rollout (probe of 0.166.0 for Review 2 of
    #1072). The answer must name this very thread, else the start fails ``protocol_error``."""


@dataclass(frozen=True)
class OpenResult:
    thread_id: str | None = None
    failure: ProtocolFailure | None = None
    replayed: bool = False


@dataclass(frozen=True)
class TurnResult:
    prompt_id: str
    thread_id: str | None = None
    turn_id: str | None = None
    record: Record | None = None
    failure: ProtocolFailure | None = None
    truncated: bool = False
    replayed: bool = False


@dataclass(frozen=True)
class InterruptResult:
    thread_id: str | None = None
    turn_id: str | None = None
    request_id: int | None = None
    sent: bool = False
    replayed: bool = False
    failure: ProtocolFailure | None = None


@dataclass(frozen=True)
class TeardownResult:
    already_closed: bool
    failure: ProtocolFailure | None = None


class StdioTransport(Protocol):
    """The process holder's already-confined byte transport; ``read`` returns ``b\"\"`` at EOF."""

    def write(self, data: bytes) -> None: ...

    def read(self, size: int, timeout: float) -> bytes: ...

    def close(self) -> None: ...


@dataclass
class _ActiveTurn:
    thread_id: str
    prompt_id: str
    turn_index: int
    turn_id: str | None = None
    interrupt_request_id: int | None = None
    asked: bool = False
    """The exchange is the shortening ``compact`` asked for."""
    asks_until: float | None = None
    """Until when this exchange may ask the model for the shorter conversation (``CodexStdioSession.shortening``); None
    for a turn, and from the first interrupt on."""
    compaction: Compaction | None = None
    """The shortening the program began inside this turn and has not completed (``_note_compaction``)."""
    compactions: int = 0
    """The shortenings of this turn ``on_compaction`` was told of, at most ``MAX_COMPACTIONS``."""
    telling: float = 0.0
    """Seconds ``on_compaction`` took in this turn: they are not the program's and move its deadline."""


@dataclass
class CodexStdioSession:
    """One initialized app-server thread and its sequential turns."""

    transport: StdioTransport
    config: ThreadConfig
    clock: Callable[[], float] = time.monotonic
    timeout: float = DEFAULT_TIMEOUT
    # ``None`` intentionally preserves the injected command timeout for hermetic callers and tests.  The guest
    # session owner supplies its already-enforced unit lifetime for production turns.
    turn_timeout: float | None = None
    paths: PathCheck | None = None
    """The session policy's check of a file change's locations; None refuses every file change (fail closed)."""
    on_compaction: Callable[[bool], None] | None = None
    """Told of a shortening the program makes by itself inside a turn: False when it begins, True when it is done. The
    caller of ``compact`` knows both of the one it asked for."""
    initialized: dict[str, Any] | None = field(default=None, init=False)
    """The program's answer to ``initialize``: the session's terminal client gets it for its own."""
    opened: dict[str, Any] | None = field(default=None, init=False)
    """The program's answer that opened the session's thread, for the terminal client of a thread without a turn."""
    recorded: bool = field(default=False, init=False)
    """Whether the thread has a turn, so the program can read it back (``thread/resume``)."""
    _started_turn: str | None = field(default=None, init=False)
    _changes: dict[str, tuple[str, ...] | None] = field(default_factory=dict, init=False)
    _state_lock: threading.RLock = field(default_factory=threading.RLock, init=False)
    _call_lock: threading.Lock = field(default_factory=threading.Lock, init=False)
    _write_lock: threading.Lock = field(default_factory=threading.Lock, init=False)
    _buffer: bytearray = field(default_factory=bytearray, init=False)
    _ends: CompactionEnds = field(default_factory=CompactionEnds, init=False)
    _next_request_id: int = field(default=1, init=False)
    _thread_id: str | None = field(default=None, init=False)
    _opened: OpenResult | None = field(default=None, init=False)
    _active: _ActiveTurn | None = field(default=None, init=False)
    _prompts: dict[str, tuple[str, TurnResult]] = field(default_factory=dict, init=False)
    _turns: int = field(default=0, init=False)
    _turn_ids: set[str] = field(default_factory=set, init=False)
    _terminal: ProtocolFailure | None = field(default=None, init=False)
    _closed: bool = field(default=False, init=False)

    def start(self) -> OpenResult:  # noqa: PLR0911
        """Initialize the client and start exactly one stable app-server thread."""
        with self._call_lock:
            with self._state_lock:
                if self._opened is not None:
                    if self._opened.failure is None:
                        unavailable = self._unavailable()
                        if unavailable is not None:
                            return OpenResult(failure=unavailable)
                    return replace(self._opened, replayed=True)
                unavailable = self._unavailable()
                if unavailable is not None:
                    return OpenResult(failure=unavailable)
            invalid = self._configuration_failure()
            if invalid is not None:
                result = OpenResult(failure=invalid)
                with self._state_lock:
                    self._opened = result
                return result
            deadline = self.clock() + self.timeout
            request_id = self._request(
                "initialize",
                {
                    "clientInfo": {"name": CLIENT_NAME, "version": CLIENT_VERSION},
                    # the terminal client reads the same connection and needs what it would announce itself
                    "capabilities": {"experimentalApi": True},
                },
                deadline,
            )
            if isinstance(request_id, ProtocolFailure):
                return self._open_failed(request_id)
            response = self._await_response(request_id, deadline)
            if isinstance(response, ProtocolFailure):
                return self._open_failed(response)
            self.initialized = response
            failure = self._notify("initialized", deadline)
            if failure is not None:
                return self._open_failed(failure)
            resume = self.config.resume_thread_id
            method, params = ("thread/start", self._thread_params()) if resume is None else self._resume_params(resume)
            thread_id = self._open_thread(method, params, deadline)
            if isinstance(thread_id, ProtocolFailure):
                return self._open_failed(thread_id)
            result = OpenResult(thread_id=thread_id)
            with self._state_lock:
                self._opened = result
                self.recorded = resume is not None
            return result

    def _open_thread(self, method: str, params: Mapping[str, Any], deadline: float) -> str | ProtocolFailure:
        """Open the session's thread with ``method`` and make it the live one."""
        request_id = self._request(method, params, deadline)
        if isinstance(request_id, ProtocolFailure):
            return request_id
        response = self._await_response(request_id, deadline)
        if isinstance(response, ProtocolFailure):
            return response
        thread = response.get("thread")
        thread_id = thread.get("id") if isinstance(thread, dict) else None
        if not self._protocol_id(thread_id) or params.get("threadId", thread_id) != thread_id:
            # a resume continues exactly its own thread, never another one the program answers with
            return ProtocolFailure(FailureCode.PROTOCOL_ERROR)
        with self._state_lock:
            self._thread_id = thread_id
            self.opened = response
        return thread_id

    def renew(self) -> OpenResult:
        """Begin a new conversation in the running program (the terminal's ``/new`` and ``/clear``), with the fixed
        selections of the first one. The old thread stays recorded; a failure ends the exchange like one of a turn."""
        with self._call_lock:
            unavailable = self._unavailable()
            if unavailable is not None:
                return OpenResult(failure=unavailable)
            if self._thread_id is None:
                return OpenResult(failure=ProtocolFailure(FailureCode.NOT_STARTED))
            thread_id = self._open_thread("thread/start", self._thread_params(), self.clock() + self.timeout)
            if isinstance(thread_id, ProtocolFailure):
                self._terminate(thread_id)
                return OpenResult(failure=thread_id)
            self.recorded = False
            return OpenResult(thread_id=thread_id)

    def compact(self, prompt_id: str, on_started: Callable[[dict[str, Any]], None] | None = None) -> TurnResult:
        """Let the program shorten the conversation (the terminal's ``/compact``): a turn of its own without a text,
        interruptible like every other one."""
        with self._call_lock:
            with self._state_lock:
                failure = self._unavailable()
                if failure is None and self._thread_id is None:
                    failure = ProtocolFailure(FailureCode.NOT_STARTED)
                if failure is not None or self._thread_id is None:
                    return TurnResult(prompt_id=prompt_id, failure=failure)
                self._turns += 1
                asks_until = self.clock() + COMPACTION_SECONDS
                active = _ActiveTurn(self._thread_id, prompt_id, self._turns, asked=True, asks_until=asks_until)
                self._active = active
                self._started_turn = None
                self._remember(prompt_id, ("", TurnResult(prompt_id=prompt_id, thread_id=self._thread_id)))
            deadline = self.clock() + self.timeout
            turn_id = self._start_compaction(active, deadline, on_started)
            if isinstance(turn_id, ProtocolFailure):
                # a refusal of the program (nothing to shorten) leaves the conversation as it is
                return self._finish_turn(active, turn_id, terminal=turn_id.code != FailureCode.RESPONSE_FAILED)
            with self._state_lock:
                active.turn_id = turn_id
                self._turn_ids.add(turn_id)
            turn_timeout = self.timeout if self.turn_timeout is None else self.turn_timeout
            return self._run_turn(active, None, self.clock() + turn_timeout)

    @property
    def shortening(self) -> bool:
        """Whether the exchange ``compact`` began may ask the model now: the only time at which the gateway forwards
        the program's request for a summary outside a turn (``sessions.SessionManager.shortening``). It is read from
        the exchange itself, so its end, its failure and the end of the connection close it without a further step;
        an interrupt, whether the program takes it or not, and ``COMPACTION_SECONDS`` close it as well. Nothing the
        program sends opens it."""
        with self._state_lock:
            until = None if self._active is None or self._unavailable() is not None else self._active.asks_until
            return until is not None and self.clock() < until

    def _start_compaction(
        self, active: _ActiveTurn, deadline: float, on_started: Callable[[dict[str, Any]], None] | None
    ) -> str | ProtocolFailure:
        """The turn the program opens for it. Its answer names none, so it is the next ``turn/started`` of the
        thread, which may come before the answer (``_note_turn``)."""
        request_id = self._request("thread/compact/start", {"threadId": active.thread_id}, deadline)
        if isinstance(request_id, ProtocolFailure):
            return request_id
        response = self._await_response(request_id, deadline)
        if isinstance(response, ProtocolFailure):
            return response
        if on_started is not None:
            on_started(response)
        for _ in range(MAX_MESSAGES):
            if self._started_turn is not None:
                return self._started_turn
            message = self._read_message(deadline)
            if isinstance(message, ProtocolFailure):
                return message
            failure = self._deny_server_request(message, deadline)
            if failure is not None:
                return failure
        return ProtocolFailure(FailureCode.MESSAGE_LIMIT)

    def _note_turn(self, message: Mapping[str, Any]) -> None:
        """Remember the turn the program says it began on this thread."""
        params = message.get("params")
        if message.get("method") != "turn/started" or not isinstance(params, dict):
            return
        turn = params.get("turn")
        turn_id = turn.get("id") if isinstance(turn, dict) else None
        if params.get("threadId") == self._thread_id and self._protocol_id(turn_id):
            self._started_turn = turn_id

    def turn(  # noqa: PLR0911, PLR0912
        self,
        prompt_id: object,
        text: object,
        on_text: Callable[[str], None] | None = None,
        on_started: Callable[[dict[str, Any]], None] | None = None,
    ) -> TurnResult:
        """Run one prompt on the live thread; a repeated ``prompt_id`` only replays its recorded outcome.
        ``on_started`` gets the program's answer to the accepted turn (for the terminal that typed the text)."""
        if not isinstance(prompt_id, str):
            return TurnResult(prompt_id="", failure=ProtocolFailure(FailureCode.INVALID_PROMPT))
        digest = self._prompt_digest(text)
        with self._state_lock:
            prior = self._prompts.get(prompt_id)
            if prior is not None:
                if digest is not None and prior[0] == digest:
                    return replace(prior[1], replayed=True)
                return TurnResult(
                    prompt_id=prompt_id,
                    thread_id=self._thread_id,
                    failure=ProtocolFailure(FailureCode.PROMPT_CONFLICT),
                    replayed=True,
                )
            invalid = self._prompt_failure(prompt_id, text, digest)
            if invalid is not None:
                result = TurnResult(prompt_id=prompt_id, thread_id=self._thread_id, failure=invalid)
                if self._rememberable_prompt_id(prompt_id):
                    self._remember(prompt_id, (digest or "", result))
                return result
            assert isinstance(text, str)  # established by _prompt_failure
            assert digest is not None  # established by _prompt_failure
            unavailable = self._unavailable()
            if unavailable is not None:
                result = TurnResult(prompt_id=prompt_id, thread_id=self._thread_id, failure=unavailable)
                self._remember(prompt_id, (digest, result))
                return result
            if self._thread_id is None:
                result = TurnResult(prompt_id=prompt_id, failure=ProtocolFailure(FailureCode.NOT_STARTED))
                self._remember(prompt_id, (digest, result))
                return result
            if self._active is not None:
                return TurnResult(
                    prompt_id=prompt_id,
                    thread_id=self._thread_id,
                    failure=ProtocolFailure(FailureCode.ALREADY_RUNNING),
                )
            self._turns += 1
            active = _ActiveTurn(self._thread_id, prompt_id, self._turns)
            self._active = active
            placeholder = TurnResult(prompt_id=prompt_id, thread_id=self._thread_id)
            self._remember(prompt_id, (digest, placeholder))
        if not self._call_lock.acquire(blocking=False):
            return self._finish_turn(active, ProtocolFailure(FailureCode.ALREADY_RUNNING))
        try:
            deadline = self.clock() + self.timeout
            turn_id = self._start_turn(active, text, deadline, on_started)
            if isinstance(turn_id, ProtocolFailure):
                return self._finish_turn(active, turn_id, terminal=True)
            with self._state_lock:
                unavailable = None
                if self._active is not active:
                    unavailable = self._unavailable() or ProtocolFailure(FailureCode.CLOSED)
                duplicate = turn_id in self._turn_ids
                if unavailable is None and not duplicate:
                    self._turn_ids.add(turn_id)
                    active.turn_id = turn_id
            if unavailable is not None:
                return self._finish_turn(active, unavailable)
            if duplicate:
                failure = ProtocolFailure(FailureCode.PROTOCOL_ERROR)
                return self._finish_turn(active, failure, terminal=True)
            # One absolute budget for the accepted turn: unrelated, malformed or foreign packets never renew it.
            turn_timeout = self.timeout if self.turn_timeout is None else self.turn_timeout
            return self._run_turn(active, on_text, self.clock() + turn_timeout)
        finally:
            self._call_lock.release()

    def _start_turn(
        self,
        active: _ActiveTurn,
        text: str,
        deadline: float,
        on_started: Callable[[dict[str, Any]], None] | None = None,
    ) -> str | ProtocolFailure:
        request_id = self._request(
            "turn/start",
            {
                "threadId": active.thread_id,
                "input": [{"type": "text", "text": text, "text_elements": []}],
            },
            deadline,
        )
        if isinstance(request_id, ProtocolFailure):
            return request_id
        response = self._await_response(request_id, deadline)
        if isinstance(response, ProtocolFailure):
            return response
        turn = response.get("turn")
        turn_id = turn.get("id") if isinstance(turn, dict) else None
        if not self._protocol_id(turn_id):
            return ProtocolFailure(FailureCode.PROTOCOL_ERROR)
        self.recorded = True
        if on_started is not None:
            on_started(response)
        return turn_id

    def interrupt(self) -> InterruptResult:
        """Request interruption of the active turn once; the turn reader owns the response and completion event."""
        with self._state_lock:
            unavailable = self._unavailable()
            if unavailable is not None:
                return InterruptResult(failure=unavailable)
            active = self._active
            if active is None:
                return InterruptResult(failure=ProtocolFailure(FailureCode.NO_ACTIVE_TURN))
            active.asks_until = None
            if active.turn_id is None:
                return InterruptResult(
                    thread_id=active.thread_id,
                    failure=ProtocolFailure(FailureCode.TURN_NOT_STARTED),
                )
            if active.interrupt_request_id is not None:
                return InterruptResult(
                    thread_id=active.thread_id,
                    turn_id=active.turn_id,
                    request_id=active.interrupt_request_id,
                    sent=True,
                    replayed=True,
                )
            request_id = self._take_request_id()
            active.interrupt_request_id = request_id
            thread_id, turn_id = active.thread_id, active.turn_id
        failure = self._send(
            {
                "id": request_id,
                "method": "turn/interrupt",
                "params": {"threadId": thread_id, "turnId": turn_id},
            },
            self.clock() + self.timeout,
        )
        if failure is not None:
            self._terminate(failure)
            return InterruptResult(thread_id=thread_id, turn_id=turn_id, request_id=request_id, failure=failure)
        return InterruptResult(thread_id=thread_id, turn_id=turn_id, request_id=request_id, sent=True)

    def teardown(self) -> TeardownResult:
        """Close only the injected transport; the trusted unit manager remains responsible for the process/unit."""
        with self._state_lock:
            if self._closed:
                return TeardownResult(already_closed=True)
            self._closed = True
            self._active = None
        try:
            self.transport.close()
        except Exception:
            failure = ProtocolFailure(FailureCode.TEARDOWN_FAILED)
            with self._state_lock:
                self._terminal = failure
            return TeardownResult(already_closed=False, failure=failure)
        return TeardownResult(already_closed=False)

    def _run_turn(  # noqa: PLR0911, PLR0912
        self,
        active: _ActiveTurn,
        on_text: Callable[[str], None] | None,
        deadline: float,
    ) -> TurnResult:
        parts: list[str] = []
        size = 0
        truncated = False
        for _ in range(MAX_MESSAGES):
            message = self._read_message(deadline)
            if isinstance(message, ProtocolFailure):
                return self._finish_turn(active, message, truncated=truncated, terminal=True)
            failure = self._deny_server_request(message, deadline)
            if failure is not None:
                return self._finish_turn(active, failure, truncated=truncated, terminal=True)
            method = message.get("method")
            if isinstance(method, str) and "id" in message:
                continue  # a server request, answered above (file change decision or generic error); no notification
            params = message.get("params")
            if method == "response.failed":
                if isinstance(params, dict):
                    turn = params.get("turn")
                    nested_turn_id = turn.get("id") if isinstance(turn, dict) else None
                    turn_id = params.get("turnId", nested_turn_id)
                    if ("threadId" in params and params.get("threadId") != active.thread_id) or (
                        ("turnId" in params or nested_turn_id is not None) and turn_id != active.turn_id
                    ):
                        continue
                failure = ProtocolFailure(FailureCode.RESPONSE_FAILED)
                return self._finish_turn(active, failure, truncated=truncated, terminal=True)
            if method == "item/agentMessage/delta":
                if not self._matches(params, active):
                    continue
                delta = params.get("delta") if isinstance(params, dict) else None
                if not isinstance(delta, str):
                    failure = ProtocolFailure(FailureCode.PROTOCOL_ERROR)
                    return self._finish_turn(active, failure, truncated=truncated, terminal=True)
                normalized = delta.encode("utf-8", "replace").decode("utf-8")
                accepted, cut_here = cut(normalized, max(0, MAX_TEXT - size))
                truncated = truncated or cut_here
                if accepted:
                    parts.append(accepted)
                    size += len(accepted.encode("utf-8"))
                    if on_text is not None:
                        try:
                            on_text(accepted)
                        except Exception:
                            failure = ProtocolFailure(FailureCode.CALLBACK_FAILED)
                            return self._finish_turn(active, failure, truncated=truncated, terminal=True)
                continue
            if method == "item/started":
                self._note_compaction(active, Compaction.of(params), done=False)
            if method == "turn/completed":
                if not self._matches(params, active):
                    continue
                failure = end_failure(params.get("turn") if isinstance(params, dict) else None)
                if failure is not None:
                    broken = failure.code == FailureCode.PROTOCOL_ERROR
                    return self._finish_turn(active, failure, truncated=truncated, terminal=broken)
                body: dict[str, Any] = {
                    "message_id": active.turn_id,
                    "role": "assistant",
                    "text": "".join(parts),
                    "turn": active.turn_index,
                    "stop_reason": "completed",
                }
                if truncated:
                    body["truncated"] = True
                record = Record("session.output", body, active.turn_id or "")
                return self._finish_turn(active, None, record=record, truncated=truncated)
            # Responses to an interrupt, duplicate request responses, old completions and every unrelated
            # notification are data for another exchange and have no effect on this turn.
        failure = ProtocolFailure(FailureCode.MESSAGE_LIMIT)
        return self._finish_turn(active, failure, truncated=truncated, terminal=True)

    def _note_compaction(self, active: _ActiveTurn | None, found: Compaction | None, *, done: bool) -> None:
        """Tell ``on_compaction`` of a shortening inside the turn ``active``, each beginning and each end once: an end
        counts only for the one that began last, so one that failed has none."""
        if active is None or active.asked or self.on_compaction is None or found is None:
            return
        if (found.thread_id, found.turn_id) != (active.thread_id, active.turn_id):
            return
        if (active.compaction == found) is not done:
            return  # begun already, or the end of one that is not the last
        if not done:
            if active.compactions >= MAX_COMPACTIONS:
                return
            active.compactions += 1
        active.compaction = None if done else found
        began = self.clock()
        self.on_compaction(done)
        active.telling += self.clock() - began

    def _finish_turn(
        self,
        active: _ActiveTurn,
        failure: ProtocolFailure | None,
        *,
        record: Record | None = None,
        truncated: bool = False,
        terminal: bool = False,
    ) -> TurnResult:
        result = TurnResult(
            prompt_id=active.prompt_id,
            thread_id=active.thread_id,
            turn_id=active.turn_id,
            record=record,
            failure=failure,
            truncated=truncated,
        )
        with self._state_lock:
            remembered = self._prompts.get(active.prompt_id)
            digest = "" if remembered is None else remembered[0]
            self._prompts[active.prompt_id] = (digest, result)
            if self._active is active:
                self._active = None
        if terminal and failure is not None:
            self._terminate(failure)
        return result

    def _open_failed(self, failure: ProtocolFailure) -> OpenResult:
        result = OpenResult(failure=failure)
        with self._state_lock:
            self._opened = result
        self._terminate(failure)
        return result

    def _await_response(  # noqa: PLR0911
        self, request_id: int, deadline: float
    ) -> dict[str, Any] | ProtocolFailure:
        for _ in range(MAX_MESSAGES):
            message = self._read_message(deadline)
            if isinstance(message, ProtocolFailure):
                return message
            failure = self._deny_server_request(message, deadline)
            if failure is not None:
                return failure
            if isinstance(message.get("method"), str) and "id" in message:
                continue  # an answered or unrepresentable server request is never also a response to our request
            if message.get("method") == "response.failed":
                params = message.get("params")
                if isinstance(params, dict) and ("threadId" in params or "turnId" in params):
                    continue  # a turn event for a different/not-yet-started thread
                return ProtocolFailure(FailureCode.RESPONSE_FAILED)
            found = message.get("id")
            if isinstance(found, bool) or found != request_id:
                continue
            if "error" in message:
                return ProtocolFailure(FailureCode.RESPONSE_FAILED)
            result = message.get("result")
            if not isinstance(result, dict):
                return ProtocolFailure(FailureCode.PROTOCOL_ERROR)
            return result
        return ProtocolFailure(FailureCode.MESSAGE_LIMIT)

    def _read_message(self, deadline: float) -> dict[str, Any] | ProtocolFailure:  # noqa: PLR0911, PLR0912
        """The next message. The end of a shortening is noted here and never returned, so no count of messages has it
        (``CompactionEnds``)."""
        active = self._active
        while True:
            newline = self._buffer.find(b"\n")
            if newline >= 0:
                raw = bytes(self._buffer[:newline])
                del self._buffer[: newline + 1]
                if len(raw) > MAX_LINE:
                    return ProtocolFailure(FailureCode.LINE_TOO_LARGE)
                if not raw.strip():
                    continue
                try:
                    text = raw.decode("utf-8")
                except UnicodeDecodeError:
                    return ProtocolFailure(FailureCode.INVALID_ENCODING)
                try:
                    value: object = json.loads(text)
                except (ValueError, RecursionError):
                    return ProtocolFailure(FailureCode.INVALID_MESSAGE)
                if not isinstance(value, dict):
                    return ProtocolFailure(FailureCode.INVALID_MESSAGE)
                ended = self._ends.ended(value)
                if ended is not None:
                    self._note_compaction(active, ended, done=True)
                    continue
                return value
            if len(self._buffer) > MAX_LINE:
                return ProtocolFailure(FailureCode.LINE_TOO_LARGE)
            remaining = deadline + (0.0 if active is None else active.telling) - self.clock()
            if remaining <= 0:
                return ProtocolFailure(FailureCode.TIMEOUT)
            try:
                chunk: object = self.transport.read(min(READ_CHUNK, MAX_LINE + 1 - len(self._buffer)), remaining)
            except TimeoutError:
                return ProtocolFailure(FailureCode.TIMEOUT)
            except Exception:
                return ProtocolFailure(FailureCode.READ_FAILED)
            if not isinstance(chunk, bytes):
                return ProtocolFailure(FailureCode.READ_FAILED)
            if chunk == b"":
                code = FailureCode.PARTIAL_READ if self._buffer else FailureCode.PROCESS_EXITED
                return ProtocolFailure(code)
            self._buffer.extend(chunk)

    def _request(self, method: str, params: Mapping[str, Any], deadline: float) -> int | ProtocolFailure:
        request_id = self._take_request_id()
        failure = self._send({"id": request_id, "method": method, "params": dict(params)}, deadline)
        return failure or request_id

    def _notify(self, method: str, deadline: float) -> ProtocolFailure | None:
        return self._send({"method": method}, deadline)

    def _send(self, message: Mapping[str, Any], deadline: float) -> ProtocolFailure | None:
        if deadline - self.clock() <= 0:
            return ProtocolFailure(FailureCode.TIMEOUT)
        try:
            line = json.dumps(message, ensure_ascii=False, separators=(",", ":"), allow_nan=False).encode("utf-8")
        except (TypeError, ValueError, UnicodeEncodeError, RecursionError):
            return ProtocolFailure(FailureCode.PROTOCOL_ERROR)
        if len(line) > MAX_LINE:
            return ProtocolFailure(FailureCode.LINE_TOO_LARGE)
        try:
            with self._write_lock:
                self.transport.write(line + b"\n")
        except Exception:
            return ProtocolFailure(FailureCode.WRITE_FAILED)
        return None

    def _deny_server_request(self, message: Mapping[str, Any], deadline: float) -> ProtocolFailure | None:
        """Answer a server request of the program: a file change approval with the session policy's decision
        (``_file_change_decision``), every other request with the generic error. A notification of a file change item
        is remembered for its approval (``_note_file_change``)."""
        if not isinstance(message.get("method"), str) or "id" not in message:
            self._note_file_change(message)
            self._note_turn(message)
            return None
        request_id = message.get("id")
        if not self._representable_request_id(request_id):
            return None
        if message.get("method") == FILE_CHANGE_APPROVAL:
            decision = self._file_change_decision(message.get("params"))
            return self._send({"id": request_id, "result": {"decision": decision}}, deadline)
        return self._send(
            {"id": request_id, "error": {"code": UNSUPPORTED_CODE, "message": UNSUPPORTED_MESSAGE}},
            deadline,
        )

    def _note_file_change(self, message: Mapping[str, Any]) -> None:
        """Remember the locations of a file change item the program announces (``item/started``, ``item/updated``)
        for the approval that follows: every ``path`` and every ``move_path`` of a rename; None when one of them is not
        a plain string (the approval is then refused)."""
        if message.get("method") not in ("item/started", "item/updated"):
            return
        params = message.get("params")
        item = params.get("item") if isinstance(params, dict) else None
        if not isinstance(item, dict) or item.get("type") != "fileChange":
            return
        item_id = item.get("id")
        if not isinstance(item_id, str) or not self._protocol_id(item_id):
            return
        found: list[str] | None = []
        changes = item.get("changes")
        for change in changes if isinstance(changes, list) and changes else [None]:
            kind = change.get("kind") if isinstance(change, dict) else None
            path = change.get("path") if isinstance(change, dict) else None
            moved = kind.get("move_path") if isinstance(kind, dict) else None
            if found is None or not isinstance(path, str) or not isinstance(kind, dict):
                found = None
                break
            found.append(path)
            if moved is not None:
                if not isinstance(moved, str):
                    found = None
                    break
                found.append(moved)
        with self._state_lock:
            if len(self._changes) >= REMEMBERED_PROMPTS and item_id not in self._changes:
                self._changes.pop(next(iter(self._changes)))
            self._changes[item_id] = None if found is None else tuple(found)

    def _file_change_decision(self, params: object) -> str:
        """``accept`` only for an item of this thread whose locations were announced and each passes the session
        policy (``paths``, kind ``edit``) as an absolute path without ``..``; ``decline`` for everything else."""
        if not isinstance(params, dict) or self.paths is None:
            return DECLINE
        item_id = params.get("itemId")
        with self._state_lock:
            thread_id = self._thread_id
            found = self._changes.pop(item_id, None) if isinstance(item_id, str) else None
        if thread_id is None or params.get("threadId") != thread_id or not found:
            return DECLINE
        for path in found:
            if "\x00" in path or not os.path.isabs(path) or ".." in path.split("/"):
                return DECLINE
            try:
                allowed = self.paths("edit", path)
            except Exception:  # a check that cannot decide refuses
                allowed = False
            if allowed is not True:
                return DECLINE
        return ACCEPT

    @staticmethod
    def _matches(params: object, active: _ActiveTurn) -> bool:
        if not isinstance(params, dict):
            return False
        turn = params.get("turn")
        nested_turn_id = turn.get("id") if isinstance(turn, dict) else None
        turn_id = params.get("turnId", nested_turn_id)
        return params.get("threadId") == active.thread_id and turn_id == active.turn_id

    def _thread_params(self) -> dict[str, Any]:
        params: dict[str, Any] = {
            "modelProvider": MODEL_PROVIDER,
            "cwd": self.config.workspace,
            "approvalPolicy": APPROVAL_POLICY,
            "sandbox": SANDBOX_MODE,
        }
        if self.config.model_id is not None:
            params["model"] = self.config.model_id
        if self.config.developer_instructions is not None:
            params["developerInstructions"] = self.config.developer_instructions
        return params

    def _resume_params(self, thread_id: str) -> tuple[str, dict[str, Any]]:
        """``thread/resume`` of the session's own thread with the same fixed selections as a new thread (provider,
        approvals, sandbox, model, instructions): a resumed thread runs under the guest's settings, never under those
        its rollout recorded. The answer leaves the turns out: the guest reads none of them, and a long conversation
        would not fit into ``MAX_LINE``, so the session could never go on."""
        return "thread/resume", {"threadId": thread_id, "excludeTurns": True, **self._thread_params()}

    def _configuration_failure(self) -> ProtocolFailure | None:
        workspace = self.config.workspace
        safe_workspace = (
            isinstance(workspace, str)
            and os.path.isabs(workspace)
            and "\x00" not in workspace
            and os.path.normpath(workspace) == workspace
        )
        if (
            not isinstance(self.timeout, int | float)
            or isinstance(self.timeout, bool)
            or not math.isfinite(self.timeout)
            or self.timeout <= 0
            or (
                self.turn_timeout is not None
                and (
                    not isinstance(self.turn_timeout, int | float)
                    or isinstance(self.turn_timeout, bool)
                    or not math.isfinite(self.turn_timeout)
                    or self.turn_timeout <= 0
                )
            )
            or (
                self.config.model_id is not None
                and (not isinstance(self.config.model_id, str) or not _MODEL_RE.fullmatch(self.config.model_id))
            )
            or not safe_workspace
            or (
                self.config.developer_instructions is not None
                and (
                    not isinstance(self.config.developer_instructions, str)
                    or not self.config.developer_instructions.strip()
                    or "\x00" in self.config.developer_instructions
                )
            )
            or (self.config.resume_thread_id is not None and not self._protocol_id(self.config.resume_thread_id))
        ):
            return ProtocolFailure(FailureCode.INVALID_CONFIGURATION)
        return None

    def _prompt_failure(self, prompt_id: object, text: object, digest: str | None) -> ProtocolFailure | None:
        if not self._rememberable_prompt_id(prompt_id) or not isinstance(text, str) or digest is None:
            return ProtocolFailure(FailureCode.INVALID_PROMPT)
        return None

    def _remember(self, prompt_id: str, entry: tuple[str, TurnResult]) -> None:
        """Keep the outcome of `prompt_id` for its replay; at `REMEMBERED_PROMPTS` the oldest other outcome is forgotten
        first (never the running turn's)."""
        if prompt_id not in self._prompts and len(self._prompts) >= REMEMBERED_PROMPTS:
            running = None if self._active is None else self._active.prompt_id
            oldest = next((key for key in self._prompts if key != running), None)
            if oldest is not None:
                del self._prompts[oldest]
        self._prompts[prompt_id] = entry

    @staticmethod
    def _prompt_digest(text: object) -> str | None:
        if not isinstance(text, str):
            return None
        try:
            raw = text.encode("utf-8")
        except UnicodeEncodeError:
            return None
        if not raw or prompt_size(text) > MAX_PROMPT or "\x00" in text:
            return None
        return hashlib.sha256(raw).hexdigest()

    @staticmethod
    def _rememberable_prompt_id(prompt_id: object) -> TypeGuard[str]:
        return isinstance(prompt_id, str) and _PROMPT_ID_RE.fullmatch(prompt_id) is not None

    @staticmethod
    def _protocol_id(value: object) -> TypeGuard[str]:
        return isinstance(value, str) and _PROTOCOL_ID_RE.fullmatch(value) is not None

    @staticmethod
    def _representable_request_id(value: object) -> bool:
        if isinstance(value, bool):
            return False
        if isinstance(value, int):
            return -MAX_REQUEST_ID <= value <= MAX_REQUEST_ID
        return isinstance(value, str) and _PROTOCOL_ID_RE.fullmatch(value) is not None

    def _take_request_id(self) -> int:
        with self._state_lock:
            request_id = self._next_request_id
            self._next_request_id += 1
            return request_id

    def _unavailable(self) -> ProtocolFailure | None:
        if self._terminal is not None:
            return self._terminal
        if self._closed:
            return ProtocolFailure(FailureCode.CLOSED)
        return None

    def _terminate(self, failure: ProtocolFailure) -> None:
        with self._state_lock:
            should_close = not self._closed
            if self._terminal is None:
                self._terminal = failure
            self._closed = True
            self._active = None
        if not should_close:
            return
        with contextlib.suppress(Exception):
            self.transport.close()
