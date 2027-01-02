"""The model gateway ``/model/...`` of the API process (05-runner.md §10.2-§10.4, ADR-010, ADR-025).

Claude Code in a session talks to ``ANTHROPIC_BASE_URL=http://127.0.0.1:7700/model`` with its session token; the
gateway is the only way to a model provider (nftables lets only the ``platform`` user out, 05 §4.3):

1. **Session token only** - ``Authorization: Bearer <token>`` or ``x-api-key: <token>`` (one value; two different
   values or a repeated header authorize nobody), resolved by the control process (``session.resolve``, only the
   SHA-256 leaves this process) and bound to the UID of the connecting process (``peer.py``). Otherwise
   ``401 authentication_error``; after too many failed checks of that UID ``429 rate_limit_error`` with ``Retry-After``
   (``authguard.py``, ATK-36).
2. **Body** - a JSON object with a string ``model`` and none of the OpenRouter routing fields ``ROUTING_FIELDS``
   (``400 invalid_request_error`` otherwise; nothing is forwarded). At most half the API process's handlers (measured
   on the VM, ``capacity.model_requests``; HOT-42) of model requests are open at a time - from this check until their
   answer ended (step 8), also while its rest is read on - else ``529 overloaded_error``, so hooks and MCP keep
   handler slots.
3. **Credential** - taken over from the control process (``credential.take``, serialized) into
   ``CredentialStore``. None provisioned (a restart of this process lost it, KOR-09): journal
   ``guest.error credential_missing`` (the runner provisions again or ends the session with
   ``model_access_unavailable``) and hold the request without a model slot, taking over every
   ``CREDENTIAL_POLL_SECONDS``, until the credential arrives - then it goes on as if it had been there - at most
   ``CREDENTIAL_WAIT_SECONDS`` and only while the session is active; then ``503 api_error``. One request per session
   waits and reports, again every ``CREDENTIAL_REPORT_SECONDS``: the runner ignores a report within its 10 s cooldown
   after a provisioning. Without the hold Claude Code gave up after three retries of the ``503`` (about 4.5 s) and the
   turn ended with an API error.
4. **Turn** - a ``/v1/messages`` request that can make the agent act (a non-empty ``tools``, a ``tool_choice`` or an
   ``mcp_servers``) only while the session's turn is confirmed (op ``turn.check``: the ``UserPromptSubmit`` hook
   accepted a registered prompt): else ``403 permission_error`` and ``guest.error turn_unconfirmed`` (ADR-064 section
   1; a failing op refuses as well). Outside a confirmed turn, while the session's compaction window is open (between
   the ``PreCompact`` and the ``PostCompact`` hook, ``control_routes/turns.py``), such a request without
   ``mcp_servers`` is forwarded with ``tool_choice`` ``none`` instead (``window_body``; for an OpenRouter upstream also
   ``provider.require_parameters``, so no provider drops that choice): Claude Code compacts a conversation that no
   longer fits also outside a turn, and its summary request carries the tools of the conversation. Its answer is read to
   its end first; a compressed one, one that holds a tool call and one with a part that cannot be read are refused
   (``Gateway._window_answer``, fail closed: ``502`` and ``turn_unconfirmed``), and otherwise the client gets only the
   gateway's re-serialization of exactly the events or the JSON it parsed and checked (``window_stream``,
   ``window_json``), never the upstream's bytes, so the answer cannot make the agent act. Suppressed only by the fault
   switch ``open`` of a TEST_MODE golden.
   **Model** - must be in the session's allow-list: else ``400 model_not_allowed`` in the Anthropic error shape.
5. **Budget** - daily platform budget of the provisioning plus the cost observed since: else ``429 budget_exceeded``.
6. **Forward** - to ``<upstream base><path>`` plus the query parameters of ``FORWARDED_QUERY`` (Claude Code's
   ``beta=true``; any other parameter is dropped, so a session cannot add provider options, ATK-39) with the
   injected credential (``Credential.upstream_headers``),
   ``Accept-Encoding: identity``; a provider that cannot be reached is ``502 api_error``.
7. **Stream back unchanged** - status, body and the end-to-end headers; chunks of at most 64 KiB (``read1``), so
   server-sent events reach Claude Code as they arrive. ``UsageMeter`` reads the usage on the way.
8. **Journal ``usage``** once per request after the response ended (also for refusals 3-6 and provider errors, and
   for a response that is dropped unread: ``Relay``; for a platform response the session stopped reading, the gateway
   reads the rest of the upstream answer through ``UsageMeter`` under the request's slot of step 2, so its final
   usage and cost still count: ``_drain``; the control process takes this record also when the session stopped
   meanwhile), with
   request/response bytes and status; ``provider_outside_allowlist`` when OpenRouter named a provider outside the
   provisioned list (never blocked, 05 §10.2); ``gateway_refusal: true`` when the gateway answered the request itself
   (refusals 3-6: ``_refuse``), so the runner never takes its status for an answer of the provider about the access;
   ``subscription_id`` names the subscription record of the credential that served this very request, also when the
   session's credential was replaced before the response ended, null when it has none; left out when that is not known
   (``Credential.served_by``).
   OpenRouter ``usage.cost`` is charged against the budget. An error answer of the provider whose message says the
   subscription does not cover the model ("Usage credits are required for this model", ``refusal_of``) adds
   ``refusal: "model_not_in_plan"`` (HOT-26: no used-up quota). An error answer whose message says the prompt is too
   long for the model's context window (``overflow_of``) is journaled as the fact ``guest.error context_overflow``;
   the hub decides what follows (``agent_hub.sessions.overflow``). The first accepted request of the agent's own loop
   after it - and after the process started - carries
   ``context_answered: true`` in its ``usage`` (``journal_usage``): the conversation fit again. An error answer
   of the provider with a ``Retry-After`` of whole seconds adds them as ``retry_after`` (``provider_wait``; FIX-02
   amendment 2026-12-11: the runner continues a turn a rate limit ended not before that time).
   A request the provider accepted (status 2xx) also carries what the prompt cache measurement needs (guest change
   ``CACHE-LIFETIME``; ``Gateway.measured``, which the gateway of the further agent programs, ``relay_gateway``, asks
   as well): ``cache_ttl``, the cache lifetime its body asked for (``cache_ttl_of``);
   ``gap``, the class of the time since the session's previous accepted request of the same model was sent
   (``gap_of``; ``first`` without one this process remembers); ``subscription_changed``, whether another subscription
   record served it than that previous request, left out where either is not known; and ``cache_write_5m_tokens`` and
   ``cache_write_1h_tokens`` where the answer splits its cache writes by lifetime. Nothing of it changes the request:
   the body is forwarded as it came.

``count_tokens`` goes the same way but writes no ``usage`` (it bills nothing and would distort the context figure of
the latest request, 05 §10.4). ``HEAD|GET /model/api/hello`` answers 200 locally without a token. Every other path under
``/model`` answers ``404 not_found_error`` after authentication and journals ``guest.error gateway_route``.

Secrets: the credential lives in ``CredentialStore``; the session token is hashed before it crosses ``api.sock``;
neither appears in a response, a journal record or a log line.
"""

from __future__ import annotations

import contextlib
import http.client
import json
import re
import ssl
import sys
import threading
import time
import uuid
import weakref
from collections.abc import Callable, Iterator
from dataclasses import dataclass, field
from email.message import Message
from functools import partial
from typing import Any, NoReturn, Protocol
from urllib.parse import urlencode

from agent_guest import capacity, peer
from agent_guest.answers import AnswerReader, Event
from agent_guest.apisock import ApiClient, ApiSockError, AuthLimited
from agent_guest.gateway_credentials import SUBSCRIPTION_HEADER, Charge, Credential, CredentialStore, parse_credential
from agent_guest.routing import Request, Response, json_response, parse_json

CHUNK = 64 * 1024
CONNECT_TIMEOUT = 30.0
READ_TIMEOUT = 600.0
CREDENTIAL_WAIT_SECONDS = 22.0
CREDENTIAL_REPORT_SECONDS = 10.5
CREDENTIAL_POLL_SECONDS = 0.2
CREDENTIAL_WAITERS = 4
"""Requests of one session that may wait for its credential at a time (each holds a handler slot of the server);
any further one is answered ``503`` at once."""
MAX_USAGE_JSON = 16 * 1024 * 1024
MAX_SSE_EVENT = 1024 * 1024
EVENT_TYPE_RE = re.compile(r"[a-z][a-z0-9_]{0,63}")
"""The ``type`` of an event of a window answer that the gateway re-serializes (``window_stream``)."""
MODEL_ID_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9._:/@+-]{0,127}")
REQUEST_ID_RE = re.compile(r"[A-Za-z0-9_-]{1,128}")
WHOLE_SECONDS_RE = re.compile(r"[0-9]{1,9}")
"""A ``Retry-After`` the journal takes: whole seconds (a date or anything else is left out)."""
PROVIDER_RE = re.compile(r"[ -~]{1,64}")
COUNT_MAX = 9007199254740991
# Response headers that the gateway sets itself, that only describe the upstream connection or that are for the gateway.
RESPONSE_DROPPED = frozenset(
    {
        "connection",
        "keep-alive",
        "transfer-encoding",
        "content-length",
        "content-type",
        "cache-control",
        "date",
        "server",
        "set-cookie",
        "trailer",
        "upgrade",
        "proxy-authenticate",
        SUBSCRIPTION_HEADER,
    }
)
REQUEST_ID_HEADERS = ("request-id", "x-request-id", "x-generation-id")
# Body fields that would let OpenRouter serve another model or provider than the checked one.
ROUTING_FIELDS = frozenset({"models", "provider", "route", "transforms", "preset"})
# The only query parameter forwarded to the provider (Claude Code sends `?beta=true`).
FORWARDED_QUERY = frozenset({"beta"})
# The `usage` field of a request the gateway answered itself (`Gateway._refuse`): its status is no answer of the
# provider and says nothing about the access (guest change OWN-REFUSAL).
GATEWAY_REFUSAL = "gateway_refusal"
# Model requests may hold at most half the API process's handlers (hooks and MCP keep the rest); measured on the VM,
# no fixed number (`capacity.model_requests`, HOT-42). A request holds its slot until its answer ended (`_Stream.slot`).
# A number replaces the measured value (tests).
MAX_MODEL_REQUESTS: int | None = None


def anthropic_error(status: int, error_type: str, message: str, headers: dict[str, str] | None = None) -> Response:
    """An error in the shape of the Anthropic Messages API (Claude Code shows ``message``)."""
    response = json_response({"type": "error", "error": {"type": error_type, "message": message}}, status)
    response.headers.update(headers or {})
    return response


def provider_wait(value: str | None) -> int | None:
    """The seconds of a provider's ``Retry-After`` header; None without one or for another form (an HTTP date)."""
    text = (value or "").strip()
    return int(text) if WHOLE_SECONDS_RE.fullmatch(text) else None


def session_token(headers: Message, *, api_key: bool) -> str | None:
    """The bearer token (and, for the gateway, ``x-api-key``); ``None`` if absent or ambiguous."""
    found: set[str] = set()
    authorization = headers.get_all("Authorization") or []
    keys = (headers.get_all("x-api-key") or []) if api_key else []
    if len(authorization) > 1 or len(keys) > 1:
        return None
    if authorization:
        scheme, _, token = authorization[0].partition(" ")
        if scheme.lower() != "bearer" or not token.strip():
            return None
        found.add(token.strip())
    if keys and keys[0].strip():
        found.add(keys[0].strip())
    return found.pop() if len(found) == 1 else None


def authenticate(control: ApiClient, request: Request, *, api_key: bool, table: str) -> str | None:
    """The ID of the active session the request's token belongs to and that the connecting UID owns.

    ``ApiSockError`` if control is unreachable, ``AuthLimited`` while the failure limit of the UID holds."""
    token = session_token(request.headers, api_key=api_key)
    session = control.resolve_session(token, peer.peer_uid(table, request.server, request.peer))
    return None if session is None else str(session["id"])


class _Slot:
    """One of the ``MAX_MODEL_REQUESTS`` slots, held or not; ``give_back`` releases it only when held."""

    def __init__(self, slots: threading.BoundedSemaphore) -> None:
        self.slots = slots
        self.held = False

    def take(self) -> bool:
        self.held = self.slots.acquire(blocking=False)
        return self.held

    def give_back(self) -> None:
        if self.held:
            self.slots.release()
            self.held = False


def _overloaded() -> Response:
    return anthropic_error(529, "overloaded_error", "Too many model requests in this VM; retry shortly.")


def rate_limited(error: AuthLimited) -> Response:
    """The gateway's answer while the failure limit holds (Anthropic error shape)."""
    message = "Too many failed session-token checks; retry later."
    return anthropic_error(429, "rate_limit_error", message, {"Retry-After": str(error.retry_after)})


def _count(value: object) -> int | None:
    return value if type(value) is int and 0 <= value <= COUNT_MAX else None


CACHE_TTLS = ("5m", "1h")
"""The lifetimes a ``cache_control`` of a Messages request can ask for; one without ``ttl`` asks for the first."""
CACHE_WRITES = (
    ("cache_write_5m_tokens", "ephemeral_5m_input_tokens"),
    ("cache_write_1h_tokens", "ephemeral_1h_input_tokens"),
)
"""The fields of a ``usage`` record for the cache writes of each lifetime, and the names the provider's answer gives
them in ``usage.cache_creation``."""
FIRST = "first"
"""The ``gap`` of a session's first accepted request of a model that this process remembers (``Gateway.measured``)."""
LAST_MAX = 1024
"""The pairs of a session and a model whose latest accepted request a gateway remembers; above it, the pair that had no
request for the longest time is forgotten, and its next request is ``FIRST`` again."""


def _marks(data: dict[str, Any]) -> Iterator[object]:
    """Every ``cache_control`` of the body of a Messages request: its own, and those of the blocks of ``system``, of
    the ``tools`` and of the content blocks of the ``messages``."""
    yield data.get("cache_control")
    for name in ("system", "tools"):
        blocks = data.get(name)
        for block in blocks if isinstance(blocks, list) else ():
            if isinstance(block, dict):
                yield block.get("cache_control")
    messages = data.get("messages")
    for message in messages if isinstance(messages, list) else ():
        content = message.get("content") if isinstance(message, dict) else None
        for block in content if isinstance(content, list) else ():
            if isinstance(block, dict):
                yield block.get("cache_control")


def cache_ttl_of(data: dict[str, Any]) -> str | None:
    """The cache lifetime the body of a Messages request asks for: ``none`` without any ``cache_control``, ``5m`` or
    ``1h`` when every one asks for that lifetime (one without ``ttl`` asks for ``5m``), ``mixed`` when both occur.
    None when one of them has another form than these: what it asks for is not known here, and nothing is guessed."""
    found: set[str] = set()
    for mark in _marks(data):
        if mark is None:
            continue
        ttl = mark.get("ttl", CACHE_TTLS[0]) if isinstance(mark, dict) else None
        if not isinstance(ttl, str) or ttl not in CACHE_TTLS:
            return None
        found.add(ttl)
    if len(found) > 1:
        return "mixed"
    return found.pop() if found else "none"


def gap_of(seconds: float) -> str:
    """The class of the time between the sending of a session's previous accepted request of the same model and the
    sending of this one: ``lt5m`` under five minutes, ``5m_60m`` from five to sixty minutes, ``gt60m`` above."""
    if seconds < 300:
        return "lt5m"
    return "5m_60m" if seconds <= 3600 else "gt60m"


MODEL_NOT_IN_PLAN = "model_not_in_plan"
MODEL_REFUSALS = (
    "usage credits are required",
    "not available on your plan",
    "not included in your plan",
    "does not have access to this model",
    "do not have access to this model",
)
"""Parts of the provider's error message (lower case) that say the subscription does not cover the requested model."""


def refusal_of(answer: object) -> str | None:
    """`MODEL_NOT_IN_PLAN` for a provider error answer whose message names one of `MODEL_REFUSALS`, else None (HOT-26:
    a `429` of this kind is no used-up quota)."""
    error = answer.get("error") if isinstance(answer, dict) and answer.get("type") == "error" else None
    message = error.get("message") if isinstance(error, dict) else None
    if not isinstance(message, str):
        return None
    lowered = message.lower()
    return MODEL_NOT_IN_PLAN if any(part in lowered for part in MODEL_REFUSALS) else None


CONTEXT_OVERFLOW_START = "prompt is too long"
"""The start of the error message (lower case) of the Anthropic API and of a subscription for a request whose prompt
exceeds the model's context window ("prompt is too long: 215000 tokens > 200000 maximum")."""
CONTEXT_OVERFLOWS = (
    "maximum context length is",
    "exceed context limit",
    "context_length_exceeded",
)
"""Further parts of such a message (lower case): OpenRouter ("This endpoint's maximum context length is N tokens.
However, you requested about M tokens ..."), the Anthropic API when input and ``max_tokens`` together are too long
("input length and `max_tokens` exceed context limit: ..."), and the error code of the OpenAI-compatible upstreams."""


def overflow_of(answer: object) -> bool:
    """A provider error answer that says the prompt is too long for the model's context window
    (``CONTEXT_OVERFLOW_START``, ``CONTEXT_OVERFLOWS``): journaled as the fact ``guest.error context_overflow``, never
    acted on here."""
    error = answer.get("error") if isinstance(answer, dict) and answer.get("type") == "error" else None
    message = error.get("message") if isinstance(error, dict) else None
    if not isinstance(message, str):
        return False
    lowered = message.lower()
    return lowered.startswith(CONTEXT_OVERFLOW_START) or any(part in lowered for part in CONTEXT_OVERFLOWS)


class Meter(Protocol):
    """What reads the usage of an answer on its way: `UsageMeter`, ``responses_usage.ResponsesMeter``."""

    def lose(self) -> None: ...


def _say(text: str) -> None:
    """A line on the API process's error output; one that cannot be written fails nothing."""
    with contextlib.suppress(Exception):
        sys.stderr.write(f"agent-guest-api: {text}\n")


def attempted(step: Callable[[], None], what: str, say: Callable[[str], None] = _say) -> bool:
    """One step with an answer's usage, which never interrupts the answer: should it fail, a line without any content
    of the answer says so (``say``). Alone for the steps after the answer was read, ``charging`` and ``journaling``
    (``Gateway._finish``, ``relay_gateway._Metered.close``): what was read stays, and a window answer that was checked
    whole is passed on."""
    try:
        step()
    except Exception as error:
        say(f"{what} the usage of an answer failed: {type(error).__name__}")
        return False
    return True


def guarded(meter: Meter, step: Callable[[], None], say: Callable[[str], None] = _say) -> None:
    """One step of reading an answer's usage (``feed``, ``finish``; `attempted`): should it fail, the meter reads
    nothing more (``lose``: `unread`), the answer goes on unchanged and its ``usage`` record is still written. A window
    answer is refused then (`unread`). The central relay reads a run's answer by the same rule
    (``agent_runner.relay.server``)."""
    if not attempted(step, "reading", say):
        meter.lose()


def append_record(control: ApiClient, kind: str, body: dict[str, Any], session_id: str) -> int | None:
    """Journal a record of a session, for the gateways of both programs; its ``seq``, None when it failed: that costs
    the record and a line, never the answer."""
    try:
        return control.append(kind, body, session_id)
    except Exception as error:
        _say(f"journal {kind} failed: {error.code if isinstance(error, ApiSockError) else type(error).__name__}")
        return None


def _calls_a_tool(block: object) -> bool:
    """A content block of an answer that calls a tool (``tool_use``, ``server_tool_use``, ``mcp_tool_use``)."""
    kind = block.get("type") if isinstance(block, dict) else None
    return isinstance(kind, str) and kind.endswith("tool_use")


@dataclass
class UsageMeter:
    """Reads the usage of a Messages response: server-sent events (``message_start``/``message_delta``) or JSON,
    whichever the answer itself is (``answers.AnswerReader``). ``tokens`` holds the four totals under the provider's
    names and, where the answer splits its cache writes by lifetime (``usage.cache_creation``), those under theirs
    (``CACHE_WRITES``)."""

    tokens: dict[str, int] = field(default_factory=dict)
    thinking: int = 0
    cost: float | None = None
    provider: str | None = None
    refusal: str | None = None
    """`MODEL_NOT_IN_PLAN` when the provider's error answer says the subscription does not cover the model."""
    overflow: bool = False
    """The provider's error answer says the prompt is too long for the model's context window (`overflow_of`)."""
    tool_use: bool = False
    """The answer holds a content block that calls a tool (`_calls_a_tool`)."""
    unread: bool = False
    """A part of the answer could not be read here (an event above `MAX_SSE_EVENT`, a JSON answer above
    `MAX_USAGE_JSON`; for a window answer also data that does not parse), or its reading failed (`lose`): what it held
    is unknown."""
    window: bool = False
    """The answer of a window request (`Gateway._gate`): every event is read and checked for a tool call."""
    streamed: bool = False
    """The request asked for an event stream: the form of an answer that holds nothing to read it from."""
    provider_wait: int | None = None
    """The seconds of the provider's ``Retry-After`` (``provider_wait``), journaled with an error answer."""
    events: list[dict[str, Any]] = field(default_factory=list)
    """The events of a window answer's stream as parsed and checked here, in order: all the client receives of it
    (`window_stream`)."""
    answer: dict[str, Any] | None = None
    """The JSON object of a window answer that is no stream, as parsed and checked here (`window_json`)."""
    _lost: bool = False
    _reader: AnswerReader = field(init=False)

    def __post_init__(self) -> None:
        self._reader = AnswerReader(max_json=MAX_USAGE_JSON, max_event=MAX_SSE_EVENT)

    @property
    def streaming(self) -> bool:
        """The answer is an event stream by what it holds (``answers``); one that holds nothing but white space is what
        the request asked for (`streamed`)."""
        return self.streamed if self._reader.json is None else not self._reader.json

    def lose(self) -> None:
        """Reading failed (`guarded`): nothing more of the answer is read. What was read before stays."""
        self._lost = self.unread = True
        self._reader.clear()

    def feed(self, chunk: bytes) -> None:
        if self._lost or (self.window and self.unread):
            return  # a window answer is refused already: nothing more needs to be read
        self._read(self._reader.feed(chunk))

    def _read(self, events: list[Event]) -> None:
        """The events of an ordinary answer for their usage only; of a window answer every one (fail closed, ADR-064
        section 1a), read as the client's SDK reads them."""
        self.unread = self.unread or self._reader.unread
        for name, data in events:
            if not self.window:
                self._event(name, data)
            elif data is not None:
                self._window_event(data)

    def finish(self) -> None:
        """The end of the answer. An ordinary stream's last event counts also without its empty line. A window answer
        is not passed on (`unread`, fail closed) when it ends in such an event or in a line with more than white space
        that has no end, when it is a JSON answer behind a byte order mark, or when it does not parse. An answer without
        any event is refused when the request asked for JSON (empty, or a text such as an error page), and passed on
        empty when it asked for a stream, whatever else it holds: nothing of it reaches the client, so it cannot make
        the agent act, and the client asks again without streaming at once, where it only repeats the streaming request
        after a refusal. A text whose last line has no end and holds more than white space, or one or two bytes that
        begin a byte order mark, are refused for a stream too, because they may be cut off."""
        if self._lost:
            return
        if self._reader.json:
            if not self._reader.unread:
                self._json(self._reader.text)
        elif self.window:
            self.unread = self.unread or self._reader.unfinished or not (self.streamed or self.events)
        else:
            self._read(self._reader.finish())
        self._reader.clear()

    def _json(self, text: bytes) -> None:
        try:
            found = parse_json(text)
        except ValueError:
            # a window answer that cannot be read is not passed on (fail closed, `Gateway._window_answer`)
            self.unread = self.unread or self.window
            return
        if self.window:
            self.answer = found  # forwarded only as re-dumped here (`window_json`); it begins with `{`: an object
            self.unread = self.unread or self._reader.marked
        self._message(found)
        self.refusal = refusal_of(found)
        self.overflow = overflow_of(found)
        content = found.get("content")
        self.tool_use = self.tool_use or (isinstance(content, list) and any(map(_calls_a_tool, content)))

    def _event(self, name: bytes, data: bytes | None) -> None:
        """One event of an ordinary answer, for its usage only (a window answer: `_window_event`)."""
        if data is None or not any(kind in name or kind in data for kind in (b"message_start", b"message_delta")):
            return
        try:
            event = parse_json(data)
        except ValueError:
            return
        self._usage_event(event)

    def _usage_event(self, event: object) -> None:
        if not isinstance(event, dict):
            return
        if event.get("type") == "message_start":
            self._message(event.get("message"))
        elif event.get("type") == "message_delta":
            self._usage(event.get("usage"))

    def _window_event(self, data: bytes) -> None:
        """One event of a window answer: the usage as for every answer, and whether it calls a tool - a
        ``content_block_start`` whose block does, or a ``message_start`` whose message already holds such a block."""
        try:
            event = parse_json(data)
        except ValueError:
            self.unread = True
            return
        kind = event.get("type") if isinstance(event, dict) else None
        if not isinstance(event, dict) or not isinstance(kind, str) or not EVENT_TYPE_RE.fullmatch(kind):
            self.unread = True  # it could not be re-serialized as an event the client reads (`window_stream`)
            return
        self.events.append(event)
        self._usage_event(event)
        if event.get("type") == "content_block_start" and _calls_a_tool(event.get("content_block")):
            self.tool_use = True
        message = event.get("message") if event.get("type") == "message_start" else None
        content = message.get("content") if isinstance(message, dict) else None
        if isinstance(content, list) and any(map(_calls_a_tool, content)):
            self.tool_use = True

    def _message(self, message: object) -> None:
        if not isinstance(message, dict):
            return
        provider = message.get("provider")
        if isinstance(provider, str) and PROVIDER_RE.fullmatch(provider):
            self.provider = provider
        self._usage(message.get("usage"))

    def _usage(self, usage: object) -> None:
        if not isinstance(usage, dict):
            return
        for name in ("input_tokens", "output_tokens", "cache_read_input_tokens", "cache_creation_input_tokens"):
            value = _count(usage.get(name))
            if value is not None:
                self.tokens[name] = value
        created = usage.get("cache_creation")
        split: dict[str, Any] = created if isinstance(created, dict) else {}
        for _field, name in CACHE_WRITES:
            value = _count(split.get(name))
            if value is not None:
                self.tokens[name] = value
        details = usage.get("output_tokens_details")
        thinking = _count(details.get("thinking_tokens")) if isinstance(details, dict) else None
        if thinking is not None:
            self.thinking = thinking
        cost = usage.get("cost")
        # bounded by comparing: `math.isfinite` and `float` raise for an integer above the largest float
        if isinstance(cost, int | float) and not isinstance(cost, bool) and 0 <= cost <= sys.float_info.max:
            self.cost = float(cost)


class _Refusal(Exception):
    """Ends a request before or instead of forwarding it, with the response to send."""

    def __init__(self, response: Response) -> None:
        super().__init__(response.status)
        self.response = response


MESSAGES_PATH = "/v1/messages"
COMPACTION_CHOICE: dict[str, str] = {"type": "none"}
"""The ``tool_choice`` of a request forwarded in a compaction window outside a confirmed turn: the model may call no
tool, so the answer cannot make the agent act (ADR-064 section 1)."""
OPENROUTER_ACCESS = "platform"
"""The access kind whose upstream is OpenRouter (``catalog.ACCESS_KINDS``)."""
REQUIRE_PARAMETERS: dict[str, bool] = {"require_parameters": True}
"""OpenRouter's ``provider`` preference that routes a request only to a provider that supports every parameter of it:
without it a provider that does not know ``tool_choice`` may drop it silently. The gateway sets it itself for a window
request (a session's own ``provider`` field stays refused, ``ROUTING_FIELDS``)."""
WINDOW_ANSWER_BYTES = MAX_USAGE_JSON
"""The largest answer of a window request the gateway reads before it passes it on (``Gateway._window_answer``)."""
IDENTITY_ENCODINGS = frozenset({"", "identity"})
"""The only ``Content-Encoding`` of a window answer the gateway reads: it checks the bytes it sees, and a compressed
answer would be read by the client in another form (``Gateway._window_answer``)."""
WINDOW_DROPPED = frozenset({"content-encoding", "content-length", "transfer-encoding"})
"""Upstream headers a window answer never carries on: its body is the gateway's own re-serialization."""
WINDOW_REFUSED = "agent-guest-api: window answer refused"
"""The log line of a refused window answer, with the session and the first reason (``Gateway._window_answer``)."""
WINDOW_STREAM_TYPE = "text/event-stream"
WINDOW_JSON_TYPE = "application/json"


def _canonical_json(value: object) -> bytes:
    """Compact, ASCII-only JSON: no byte of it ends a line or starts with a byte-order mark."""
    return json.dumps(value, ensure_ascii=True, allow_nan=False, separators=(",", ":")).encode("ascii")


def window_stream(events: list[dict[str, Any]]) -> bytes:
    """The event stream the client receives of a window answer: exactly the events the gateway parsed and checked
    (``UsageMeter.events``), each as ``event: <type>`` and one ``data:`` line of its compact JSON, ended by an empty
    line, LF only - whatever framing the upstream used (ADR-064 section 1a)."""
    return b"".join(
        b"event: " + str(event["type"]).encode("ascii") + b"\ndata: " + _canonical_json(event) + b"\n\n"
        for event in events
    )


def window_json(answer: dict[str, Any]) -> bytes:
    """The JSON answer the client receives of a window answer that is no stream: the object the gateway parsed and
    checked (``UsageMeter.answer``), dumped again."""
    return _canonical_json(answer)


def window_body(data: dict[str, Any], *, openrouter: bool) -> bytes:
    """The body of a request forwarded in the compaction window (``Gateway._gate``): ``tool_choice`` ``none``, and for
    an OpenRouter upstream ``provider.require_parameters``, so no provider drops that choice. ASCII JSON: a lone
    surrogate the client escaped in its body (``\\ud800``) stays an escape instead of failing the encoding."""
    body: dict[str, Any] = {**data, "tool_choice": COMPACTION_CHOICE}
    if openrouter:
        body["provider"] = REQUIRE_PARAMETERS
    return json.dumps(body, ensure_ascii=True).encode("ascii")


def can_act(data: dict[str, Any]) -> bool:
    """The request can make the agent act: tools, a tool choice or provider-side MCP servers."""
    tools, servers = data.get("tools"), data.get("mcp_servers")
    return bool(tools) or data.get("tool_choice") is not None or bool(servers)


@dataclass
class _Call:
    """One authenticated model request on its way through the gateway."""

    session_id: str
    model: str
    body: bytes
    record_usage: bool
    acts: bool = False
    request_id: str = ""
    context_window: int = 0
    data: dict[str, Any] = field(default_factory=dict)
    """The parsed body (``body`` is what is forwarded: a window request replaces it, ``window_body``)."""
    window: bool = False
    """Forwarded in the session's compaction window outside a confirmed turn (``Gateway._gate``)."""
    subscription: dict[str, str | None] = field(default_factory=dict)
    """The field that names the subscription record that serves the request (``Credential.served_by``)."""
    started: float = 0.0
    """The wall clock time right before the request went to the provider (``Gateway.forward``)."""
    cache: dict[str, Any] = field(default_factory=dict)
    """The fields of the prompt cache measurement of a request the provider accepted (``Gateway.measured``); empty for
    every other one."""


class Gateway:
    """Per API process: the credential store and the forwarding logic."""

    def __init__(
        self,
        control: ApiClient,
        store: CredentialStore | None = None,
        *,
        connect_timeout: float = CONNECT_TIMEOUT,
        read_timeout: float = READ_TIMEOUT,
        tls: Callable[[], ssl.SSLContext] = ssl.create_default_context,
        peer_table: str = "",
        fail_open: bool = False,
        sleep: Callable[[float], None] = time.sleep,
        monotonic: Callable[[], float] = time.monotonic,
        clock: Callable[[], float] = time.time,
    ) -> None:
        self.control = control
        self.peer_table = peer_table
        self.fail_open = fail_open
        self.store = store or CredentialStore()
        self.connect_timeout = connect_timeout
        self.read_timeout = read_timeout
        self.tls = tls
        requests = MAX_MODEL_REQUESTS
        if requests is None:
            requests = capacity.model_requests(capacity.handlers(capacity.measured()))
        self._slots = threading.BoundedSemaphore(requests)
        self._take_lock = threading.Lock()
        # Replaced (never changed) under the take lock; read without it.
        self._active: frozenset[str] = frozenset()
        self._wait_lock = threading.Lock()
        self._waits: dict[str, list[Any]] = {}  # session -> [event of the waiting request, number of followers]
        self._answered_lock = threading.Lock()
        self._answered: set[str] = set()
        """Sessions whose agent got an answer since this process started and since their last ``context_overflow``
        (``journal_usage``, ``overflowed``)."""
        self._last_lock = threading.Lock()
        self._last: dict[tuple[str, str], tuple[float, dict[str, str | None]]] = {}
        """Session and model -> when its latest accepted request was sent and the field that names the subscription
        record that served it (``measured``), the latest pair last, at most ``LAST_MAX``; kept in this process alone,
        so a restart begins anew."""
        self.sleep = sleep
        self.monotonic = monotonic
        self.clock = clock

    # ---------------------------------------------------------------------------------------------------- routes

    def forward(self, request: Request, path: str, *, record_usage: bool) -> Response:
        slot = _Slot(self._slots)
        if not slot.take():
            return _overloaded()
        relay: Relay | None = None
        try:
            call = self._call(request, record_usage)
            if path == MESSAGES_PATH and call.acts:
                self._gate(call)
            found = self._credential(call.session_id)
            if found is None:
                # The wait for a new provisioning holds no slot: it must not block the other sessions of the VM.
                slot.give_back()
                found = self._await_credential(call.session_id)
                if not slot.take():
                    return _overloaded()
            credential = self._admit(call, found)
            if call.window:
                call.body = window_body(call.data, openrouter=credential.policy.access == OPENROUTER_ACCESS)
            call.started = self.clock()
            connection, upstream = self._send(call, credential, request, path)
            call.subscription = credential.served_by(upstream.getheader(SUBSCRIPTION_HEADER))
            if call.record_usage:
                self._measure(call, upstream.status)
            call.request_id = next(
                (
                    value
                    for value in map(upstream.getheader, REQUEST_ID_HEADERS)
                    if value and REQUEST_ID_RE.fullmatch(value)
                ),
                "",
            )
            content_type = upstream.getheader("Content-Type") or "application/json"
            headers: dict[str, str] = {}
            for name, value in upstream.getheaders():
                if name.lower() not in RESPONSE_DROPPED:
                    headers[name] = f"{headers[name]}, {value}" if name in headers else value
            meter = UsageMeter(window=call.window, streamed=call.data.get("stream") is True)
            meter.provider_wait = provider_wait(upstream.getheader("Retry-After"))
            # The answer keeps the slot until it ended (``Gateway._finish``), also while the rest is read on.
            relay = self._relay(connection, upstream, call, credential=credential, meter=meter, slot=slot)
            if call.window:
                encoding = (upstream.getheader("Content-Encoding") or "").strip().lower()
                headers = {name: value for name, value in headers.items() if name.lower() not in WINDOW_DROPPED}
                return self._window_answer(
                    call, relay, meter, status=upstream.status, encoding=encoding, headers=headers
                )
            return Response(status=upstream.status, body=relay, content_type=content_type, headers=headers)
        except _Refusal as refusal:
            return refusal.response
        finally:
            if relay is None:
                slot.give_back()

    def provisioned(self, session_id: str) -> tuple[Credential, float] | None:
        """The session's current provisioning, after the wait for one the runner sends upon ``credential_missing``
        (``_await_credential``); None when none came. For the relay routes of the further agent programs
        (``relay_gateway.through_relay``), which use the same hand-off and store."""
        found = self._credential(session_id)
        return found if found is not None else self._await_credential(session_id)

    def model_slot(self) -> _Slot:
        """One of the VM's model-request slots (step 2), not taken yet: the direct path of a further program's family
        shares them with this gateway (``relay_gateway``), so no program's requests starve the handlers of the other."""
        return _Slot(self._slots)

    def turn(self, session_id: str) -> tuple[bool, bool]:
        """``(confirmed, compaction window open)`` of the session's turn (step 4, op ``turn.check``)."""
        return self._turn(session_id)

    def journal(self, kind: str, body: dict[str, Any], session_id: str) -> int | None:
        """Journal a record of the session (``usage``, ``guest.error``); its ``seq``, None when it failed."""
        return self._append(kind, body, session_id)

    def unknown(self, request: Request) -> Response:
        try:
            session_id = authenticate(self.control, request, api_key=True, table=self.peer_table)
        except AuthLimited as error:
            return rate_limited(error)
        if session_id is None:
            return anthropic_error(401, "authentication_error", "The session token is missing or not valid.")
        self._append("guest.error", {"code": "gateway_route"}, session_id)
        return anthropic_error(404, "not_found_error", "The gateway does not serve this route.")

    # --------------------------------------------------------------------------------------------------- helpers

    def _call(self, request: Request, record_usage: bool) -> _Call:
        try:
            session_id = authenticate(self.control, request, api_key=True, table=self.peer_table)
        except AuthLimited as error:
            raise _Refusal(rate_limited(error)) from None
        if session_id is None:
            raise _Refusal(anthropic_error(401, "authentication_error", "The session token is missing or not valid."))
        assert request.stream is not None
        body = request.stream.read()
        try:
            data = parse_json(body)
        except ValueError:
            data = None
        model = data.get("model") if isinstance(data, dict) else None
        if not isinstance(model, str):
            message = "The request body must be a JSON object with a model."
            raise _Refusal(anthropic_error(400, "invalid_request_error", message))
        assert isinstance(data, dict)
        if ROUTING_FIELDS & set(data):
            message = "Model or provider routing fields are not allowed."
            raise _Refusal(anthropic_error(400, "invalid_request_error", message))
        return _Call(session_id, model, body, record_usage, acts=can_act(data), data=data)

    def _measure(self, call: _Call, status: int) -> None:
        """The prompt cache measurement of the request (``measured``), left in ``call.cache`` for its ``usage``
        record."""
        call.cache = self.measured(
            call.session_id,
            status,
            model=call.model,
            started=call.started,
            subscription=call.subscription,
            lifetime=partial(cache_ttl_of, call.data),
        )

    def measured(
        self,
        session_id: str,
        status: int,
        *,
        model: str,
        started: float,
        subscription: dict[str, str | None],
        lifetime: Callable[[], str | None],
    ) -> dict[str, Any]:
        """The fields of the prompt cache measurement of a request the provider accepted (``status`` 2xx; module
        docstring, step 8), one rule for the gateways of every agent program (``relay_gateway``): the ``lifetime`` its
        body asked for, the class of the time since the session's previous accepted request of the same ``model`` was
        sent, and whether another ``subscription`` record served it than that one. Empty for every other request. The
        provider keeps a cache entry per model, so a request of another model neither renews it nor counts here. It
        counts an entry's lifetime from a request that used it, so the time runs from sending (``started``) to sending,
        by the wall clock: it also counts the time a VM stood still, once its clock was set again. A request the
        provider refused touched no cache and leaves the memory as it is. The first accepted request of a session and
        model that this process remembers (``LAST_MAX``) has nothing to compare with (``FIRST``, no
        ``subscription_changed``); ``subscription_changed`` is also left out when the record of either request is not
        known. A body that asks for a lifetime in an unknown form (``lifetime`` None) records nothing, and still counts
        as the previous request of the next one. Requests that run at the same time compare with whichever was accepted
        before them; an earlier one accepted later counts as sent at the same time."""
        if not 200 <= status < 300:
            return {}
        key = (session_id, model)
        with self._last_lock:
            before = self._last.pop(key, None)
            newest = started if before is None else max(before[0], started)
            self._last[key] = (newest, subscription)
            if len(self._last) > LAST_MAX:
                del self._last[next(iter(self._last))]
        ttl = lifetime()
        if ttl is None:
            return {}
        found: dict[str, Any] = {"cache_ttl": ttl, "gap": FIRST if before is None else gap_of(started - before[0])}
        if before is not None and before[1] and subscription:
            found["subscription_changed"] = before[1] != subscription
        return found

    def _turn(self, session_id: str) -> tuple[bool, bool]:
        """Whether the session's turn is confirmed and whether its compaction window is open (op ``turn.check``); a
        failing op confirms nothing and opens nothing."""
        if self.fail_open:
            return True, False
        try:
            answer = self.control.call("turn.check", {"session_id": session_id})
        except ApiSockError:
            return False, False
        return answer.get("confirmed") is True, answer.get("compaction") is True

    def _gate(self, call: _Call) -> None:
        """The turn gate of a request that can make the agent act (module docstring, step 4): forwarded unchanged in a
        confirmed turn; outside one, while the session's compaction window is open, it is a window request
        (``call.window``: ``window_body``, ``_window_answer``) - Claude Code's summary request, whose answer then
        cannot make the agent act; else refused ``403`` and journaled ``turn_unconfirmed``. A request with
        provider-side MCP servers is refused outside a confirmed turn also in the window: Claude Code's summary request
        has none."""
        confirmed, compacting = self._turn(call.session_id)
        if confirmed:
            return
        if compacting and not call.data.get("mcp_servers"):
            call.window = True
            return
        self._append("guest.error", {"code": "turn_unconfirmed"}, call.session_id)
        self._refuse(call, 403, "permission_error", "The platform did not confirm a prompt for this turn.")

    def _window_answer(
        self, call: _Call, relay: Relay, meter: UsageMeter, *, status: int, encoding: str, headers: dict[str, str]
    ) -> Response:
        """The answer of a window request, read to its end before anything reaches Claude Code (fail closed, ADR-064
        section 1a). Refused - ``502 api_error`` and ``guest.error turn_unconfirmed`` - when it is compressed (any
        ``Content-Encoding`` but ``identity``: the gateway would check other bytes than the client reads), holds a
        content block that calls a tool, or any part of it could not be read (``UsageMeter.tool_use``,
        ``UsageMeter.unread``; an answer above ``WINDOW_ANSWER_BYTES`` is not read further), or it did not arrive whole
        (a read error, the read timeout, or a body shorter than its ``Content-Length``). Otherwise the upstream's
        bytes are never forwarded: the client gets the gateway's own re-serialization of exactly what it parsed and
        checked (``window_stream``, ``window_json``) without the upstream's encoding and length headers, so no framing
        or encoding quirk of the upstream can show the client anything the check did not see. The ``usage`` of the
        request is journaled as for every forwarded request (``_finish``). A refusal writes its first reason to the API
        process's log (``WINDOW_REFUSED``: ``encoding``, ``too_large``, ``read_error``, ``incomplete``, ``tool_call``,
        ``unread`` or ``unrepresentable``)."""
        why = None
        if encoding not in IDENTITY_ENCODINGS:
            relay.close()
            meter.unread, why = True, "encoding"
        size = 0
        try:
            for chunk in relay if not meter.unread else ():
                size += len(chunk)
                if size > WINDOW_ANSWER_BYTES:
                    relay.close()
                    meter.unread, why = True, "too_large"
                    break
        except (OSError, http.client.HTTPException):
            # the upstream broke off or stalled (`Relay.__next__` ended the request and re-raised): what arrived is no
            # whole answer, also when it ends at an event's end
            meter.unread, why = True, "read_error"
        if relay.incomplete:  # it closed before the length it named: `read1` ends such a body without an error
            meter.unread, why = True, why or "incomplete"
        body: bytes | None = None
        if not meter.tool_use and not meter.unread:
            with contextlib.suppress(ValueError):  # a value JSON cannot carry again (no NaN): not passed on
                if meter.streaming:
                    body = window_stream(meter.events)
                else:
                    assert meter.answer is not None  # a JSON answer that is no object is unread (`UsageMeter.finish`)
                    body = window_json(meter.answer)
        if body is None:
            why = why or ("tool_call" if meter.tool_use else "unread" if meter.unread else "unrepresentable")
            sys.stderr.write(f"{WINDOW_REFUSED} session_id={call.session_id} reason={why}\n")
            self._append("guest.error", {"code": "turn_unconfirmed"}, call.session_id)
            message = "The answer to a request outside a confirmed turn was not passed on: it may call a tool."
            return anthropic_error(502, "api_error", message)
        content_type = WINDOW_STREAM_TYPE if meter.streaming else WINDOW_JSON_TYPE
        return Response(status=status, body=body, content_type=content_type, headers=headers)

    def _admit(self, call: _Call, found: tuple[Credential, float] | None) -> Credential:
        """The session's credential if there is one, the model is allowed and the budget not used up; else
        ``_Refusal``."""
        if found is None or found[0].wire is not None:
            # none, or the direct provisioning of another program's wire (`relay_gateway`): never sent to this upstream
            self._refuse(call, 503, "api_error", "Model access is not available for this session right now.")
        credential, observed = found
        call.subscription = credential.served_by()
        window = credential.policy.context_window(call.model)
        if window is None:
            self._refuse(call, 400, "model_not_allowed", "The model is not allowed for this session.")
        call.context_window = window
        if not credential.policy.within_budget(observed):
            self._refuse(call, 429, "budget_exceeded", "The daily model budget of the organization is used up.")
        return credential

    def _send(
        self, call: _Call, credential: Credential, request: Request, path: str
    ) -> tuple[http.client.HTTPConnection, http.client.HTTPResponse]:
        query = {name: value for name, value in request.query.items() if name in FORWARDED_QUERY}
        target = credential.base_path + path + (f"?{urlencode(query)}" if query else "")
        connection: http.client.HTTPConnection | None = None
        try:
            connection = self._connect(credential)
            connection.putrequest("POST", target, skip_accept_encoding=True)
            for name, value in credential.upstream_headers(request.headers.items()):
                connection.putheader(name, value)
            connection.putheader("Accept-Encoding", "identity")
            connection.putheader("Content-Length", str(len(call.body)))
            connection.endheaders(call.body)
            return connection, connection.getresponse()
        except (OSError, http.client.HTTPException, ValueError):
            if connection is not None:
                connection.close()
            self._refuse(call, 502, "api_error", "The model provider could not be reached.")

    def _refuse(self, call: _Call, status: int, error_type: str, message: str) -> NoReturn:
        response = anthropic_error(status, error_type, message)
        if call.record_usage:
            assert isinstance(response.body, bytes)
            self._usage(call, status, len(response.body), UsageMeter(), outside=False, own=True)
        raise _Refusal(response)

    def _await_credential(self, session_id: str) -> tuple[Credential, float] | None:
        """The credential the runner provisions after ``credential_missing``; ``None`` after ``CREDENTIAL_WAIT_SECONDS``
        or once the session is no longer active. One request per session reports and takes over; the session's other
        requests wait for it. The report is repeated every ``CREDENTIAL_REPORT_SECONDS``: the runner ignores a report
        within its cooldown after a provisioning (``model.gateways.COOLDOWN_S``, 10 s), so one lands after it."""
        with self._wait_lock:
            entry = self._waits.get(session_id)
            leader = entry is None
            if entry is None:
                entry = self._waits[session_id] = [threading.Event(), 0]
            elif entry[1] >= CREDENTIAL_WAITERS - 1:
                return None
            entry[1] += 0 if leader else 1
        waiting: threading.Event = entry[0]
        if not leader:
            waiting.wait(CREDENTIAL_WAIT_SECONDS + 2 * CREDENTIAL_REPORT_SECONDS)
            return self.store.lookup(session_id)
        try:
            return self._take_over(session_id)
        finally:
            with self._wait_lock:
                del self._waits[session_id]
            waiting.set()

    def _take_over(self, session_id: str) -> tuple[Credential, float] | None:
        self._append("guest.error", {"code": "credential_missing"}, session_id)
        reported = started = self.monotonic()
        while self.monotonic() - started < CREDENTIAL_WAIT_SECONDS and session_id in self._active:
            self.sleep(CREDENTIAL_POLL_SECONDS)
            found = self._credential(session_id)
            if found is not None:
                return found
            if self.monotonic() - reported >= CREDENTIAL_REPORT_SECONDS:
                self._append("guest.error", {"code": "credential_missing"}, session_id)
                reported = self.monotonic()
        return None

    def _credential(self, session_id: str) -> tuple[Credential, float] | None:
        # One take at a time: a parallel request must not miss a slot another request emptied but has not stored
        # yet, and an older list of active sessions must never be applied after a newer take.
        with self._take_lock:
            taken = self.control.call("credential.take", {"session_id": session_id})
            self.store.retain(taken["active"])
            self._active = frozenset(taken["active"])
            if taken["credential"] is not None:
                self.store.provide(session_id, parse_credential(taken["credential"]))
            return self.store.lookup(session_id)

    def _connect(self, credential: Credential) -> http.client.HTTPConnection:
        connection: http.client.HTTPConnection
        if credential.scheme == "https":
            connection = http.client.HTTPSConnection(
                credential.host, credential.port, timeout=self.connect_timeout, context=self.tls()
            )
        else:
            connection = http.client.HTTPConnection(credential.host, credential.port, timeout=self.connect_timeout)
        connection.connect()
        assert connection.sock is not None
        connection.sock.settimeout(self.read_timeout)
        return connection

    def _relay(
        self,
        connection: http.client.HTTPConnection,
        upstream: http.client.HTTPResponse,
        call: _Call,
        *,
        credential: Credential,
        meter: UsageMeter,
        slot: _Slot,
    ) -> Relay:
        return Relay(self, _Stream(connection, upstream, call, credential, meter, slot))

    def _finish(self, stream: _Stream) -> None:
        """Once per forwarded request, however its response ends: read the rest, close, give back the model-request
        slot, charge, journal ``usage``. A failure of any of these ends neither the answer nor the steps after it
        (``guarded``, ``attempted``, ``append_record``: the rule of both programs)."""
        try:
            with contextlib.suppress(Exception):
                if not stream.ended and stream.credential.policy.access == "platform":
                    _drain(stream)
            with contextlib.suppress(Exception):
                stream.connection.close()
        finally:
            stream.slot.give_back()
        guarded(stream.meter, stream.meter.finish)
        attempted(partial(self._charge, stream), "charging")
        attempted(partial(self._settle, stream), "journaling")

    def _charge(self, stream: _Stream) -> None:
        if stream.meter.cost is not None:
            stream.charge = self.store.charge(stream.call.session_id, stream.credential, stream.meter.cost)

    def _settle(self, stream: _Stream) -> None:
        """Journal the ``usage`` of a forwarded request, and an overflow its answer named."""
        charge = stream.charge
        seq = None
        if stream.call.record_usage:
            outside = stream.credential.policy.provider_outside(stream.meter.provider)
            seq = self._usage(stream.call, stream.upstream.status, stream.sent, stream.meter, outside=outside)
        # a cost without a `usage` record reaches no one and stays the session's own (gateway_credentials)
        if charge is not None and stream.call.record_usage and MODEL_ID_RE.fullmatch(stream.call.model):
            self.store.journaled(charge, seq)
        if stream.meter.overflow and stream.upstream.status >= 400:
            self.overflowed(stream.call.session_id)

    def overflowed(self, session_id: str) -> None:
        """The fact ``guest.error context_overflow`` for the runner and the hub (ADR-064 section 1a,
        ``agent_hub.sessions.overflow``; nothing is decided here), of this gateway's requests and of the second
        program's (``relay_gateway``). The session's answered mark is cleared and the fact
        journaled in one step under ``_answered_lock``, so no ``usage.context_answered`` of the session can reach the
        journal between them (``journal_usage``): the journal's order is the order of these decisions."""
        with self._answered_lock:
            self._answered.discard(session_id)
            self._append("guest.error", {"code": "context_overflow"}, session_id)

    @staticmethod
    def _answers(call: _Call, status: int) -> bool:
        """The provider accepted a request of the agent's own loop (``acts``, outside the compaction window: a side
        request without tools is no sign that the conversation fits, and a compaction reports its end itself)."""
        return 200 <= status < 300 and call.acts and not call.window

    def journal_usage(self, session_id: str, body: dict[str, Any], *, answers: Callable[[], bool]) -> int | None:
        """Journal ``usage``. The session's first accepted request of the agent's own loop (``answers``, asked only
        while the session has no mark) since this process started
        or since its last ``context_overflow`` carries ``context_answered`` (ADR-064 section 1a; at most once per
        overflow and process start, so the journal carries no more than that): its mark is set and its ``usage``
        journaled in one step under ``_answered_lock``, as ``overflowed`` clears the mark and journals the overflow,
        so the journal shows the two in the order they were decided. A session already marked journals without the
        lock: should an overflow clear the mark meanwhile, the session's next accepted request carries it."""
        if session_id not in self._answered and answers():
            with self._answered_lock:
                if session_id not in self._answered:
                    self._answered.add(session_id)
                    return self._append("usage", {**body, "context_answered": True}, session_id)
        return self._append("usage", body, session_id)

    def _usage(
        self, call: _Call, status: int, response_bytes: int, meter: UsageMeter, *, outside: bool, own: bool = False
    ) -> int | None:
        """Journal ``usage``; its ``seq``, or None when nothing was journaled. ``own``: the gateway answered the
        request itself (``_refuse``), so the record carries ``GATEWAY_REFUSAL``: its status is no answer of the
        provider. A request the provider accepted carries its prompt cache measurement (``measured``) and, where the
        answer named them, its cache writes of each lifetime (``CACHE_WRITES``)."""
        if not MODEL_ID_RE.fullmatch(call.model):
            return None
        body: dict[str, Any] = {
            "request_id": call.request_id or f"gw_{uuid.uuid4().hex}",
            "model": call.model,
            "input_tokens": meter.tokens.get("input_tokens", 0),
            "output_tokens": meter.tokens.get("output_tokens", 0),
            "cache_read_tokens": meter.tokens.get("cache_read_input_tokens", 0),
            "cache_write_tokens": meter.tokens.get("cache_creation_input_tokens", 0),
            "thinking_tokens": meter.thinking,
            "context_window_tokens": call.context_window,
            "request_bytes": len(call.body),
            "response_bytes": response_bytes,
            "status": status,
        }
        if meter.provider is not None:
            body["provider"] = meter.provider
        if outside:
            body["provider_outside_allowlist"] = True
        if own:
            body[GATEWAY_REFUSAL] = True
        if meter.cost is not None:
            body["cost_usd"] = meter.cost
        if meter.refusal is not None and status >= 400:
            body["refusal"] = meter.refusal
        if meter.provider_wait is not None and status >= 400:
            body["retry_after"] = meter.provider_wait
        body.update(call.subscription)
        if call.cache:
            body.update(call.cache)
            for name, named in CACHE_WRITES:
                if named in meter.tokens:
                    body[name] = meter.tokens[named]
        return self.journal_usage(call.session_id, body, answers=partial(self._answers, call, status))

    def _append(self, kind: str, body: dict[str, Any], session_id: str) -> int | None:
        return append_record(self.control, kind, body, session_id)


@dataclass
class _Stream:
    """One forwarded request whose response is being relayed."""

    connection: http.client.HTTPConnection
    upstream: http.client.HTTPResponse
    call: _Call
    credential: Credential
    meter: UsageMeter
    slot: _Slot
    """The model-request slot the request took; held until the answer ended, also while its rest is read on."""
    charge: Charge | None = None
    """What the request was charged with (``Gateway._charge``)."""
    sent: int = 0
    ended: bool = False
    """Nothing more is read: the upstream answer was read to its end or broke off, or the body was dropped without
    being sent or closed (the backstop closes it unread)."""


def _drain(stream: _Stream) -> None:
    """Read the rest of a platform answer the session stopped reading through the meter, so the request is charged
    against the budget and journaled with its final usage and cost (``usage.cost`` arrives only in the last event)
    however the session consumed it.

    The trade-off: a provider that would stop generating when the connection is dropped now finishes the answer, and
    the organization is charged what a session that kept reading would pay - instead of an unknown amount that the
    budget never saw. It reads as such a session would: to the end of the answer, each read bounded by the read
    timeout, in the thread that holds the connection's slot (``routing.Handler._send``) or the timed-out handler's
    slot (``routing.Handler._run``), while the request still holds its model-request slot (``_Stream.slot``), so
    reads on are bounded by the same limit as every open model request. A broken upstream ends it; the cost then stays
    unknown, as for a relayed answer.

    Only a ``platform`` answer is read on, whichever program asked: its cost is charged against the organization's
    budget. An answer on a person's own subscription or key is closed at once, here and in ``relay_gateway._Metered``:
    the budget is not charged for it, and reading on would use up the quota or the money of a person who just stopped
    it, for a count alone. Its record keeps what the answer had named by then."""
    with contextlib.suppress(OSError, http.client.HTTPException, ValueError):
        while chunk := stream.upstream.read1(CHUNK):
            guarded(stream.meter, partial(stream.meter.feed, chunk))


class Relay:
    """The response body of a forwarded request (chunks of at most ``CHUNK`` bytes as they arrive).

    The end of the request (``Gateway._finish``: read the rest, close, give back the model-request slot, charge,
    ``usage``) runs exactly once: after the last chunk, on a read error, or on ``close()`` - which
    ``routing.Handler._send`` calls in the connection's thread once the sending ended, also when the client went away
    before or while the body was written, and ``routing.Handler._run`` in the handler's thread when the handler timed
    out after the headers (AUD-01 A-26). A platform answer left before its end is read to its end there (``_drain``).
    A generator's ``finally`` would not run when the body was never started, because a generator that never started
    has nothing to finish. A body dropped without any of these is finished by a backstop in a thread of its own, which
    closes the upstream unread (the router sends or closes every body, so it does not reach the backstop).
    """

    def __init__(self, gateway: Gateway, stream: _Stream) -> None:
        self._stream = stream
        self._finish = gateway._finish
        # Backstop for a body dropped unread. The garbage collector may call it in any thread, even one that holds a
        # lock the finish needs (credential store, api.sock client): the finish then runs in a thread of its own.
        self._end = weakref.finalize(self, _finish_in_thread, gateway._finish, stream)

    def __iter__(self) -> Relay:
        return self

    def __next__(self) -> bytes:
        if not self._end.alive:
            raise StopIteration
        try:
            chunk = self._stream.upstream.read1(CHUNK)
        except BaseException:
            self._stream.ended = True
            self.close()
            raise
        if not chunk:
            self._stream.ended = True
            self.close()
            raise StopIteration
        guarded(self._stream.meter, partial(self._stream.meter.feed, chunk))
        self._stream.sent += len(chunk)
        return chunk

    @property
    def incomplete(self) -> bool:
        """The upstream ended the body before the ``Content-Length`` it named (``http.client`` leaves the rest it still
        expected in ``length``; a chunked body that breaks off raises ``IncompleteRead`` instead)."""
        left = self._stream.upstream.length
        return left is not None and left > 0

    def close(self) -> None:
        """End the request now, in this thread (once: ``detach`` claims the end atomically)."""
        if self._end.detach() is not None:
            self._finish(self._stream)


def _finish_in_thread(finish: Callable[[_Stream], None], stream: _Stream) -> None:
    stream.ended = True  # the backstop's thread holds no connection or handler: it closes the upstream unread
    threading.Thread(target=finish, args=(stream,), name="agent-guest-usage", daemon=True).start()


_GATEWAYS: weakref.WeakKeyDictionary[ApiClient, Gateway] = weakref.WeakKeyDictionary()
_GATEWAYS_LOCK = threading.Lock()


def gateway_for(control: ApiClient, peer_table: str = "", *, fail_open: bool = False) -> Gateway:
    """The gateway of the API process that owns ``control`` (one credential store per process); ``fail_open`` only for
    the fault switch ``open`` of a TEST_MODE golden (``fault.guard_suppressed``)."""
    with _GATEWAYS_LOCK:
        found = _GATEWAYS.get(control)
        if found is None:
            found = _GATEWAYS[control] = Gateway(control, peer_table=peer_table, fail_open=fail_open)
        return found
