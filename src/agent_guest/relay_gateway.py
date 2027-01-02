"""The gateway routes of the further agent programs' families on port 7700 (ADR-1027 sections 7 and 9).

* ``POST /model/openai/v1/responses`` - wire ``openai-responses`` (``codex-app-server``)
* ``POST /model/google/v1beta/models/<model>:<method>`` - wire ``gemini`` (``antigravity-cli``, API-key mode)

Each request goes through these steps; the first that fails answers ``{"error": {"code", "message", "detail"?}}``:

1. **Session** - the session token as ``Authorization: Bearer``, ``x-api-key`` or the wire's own header
   (``x-goog-api-key``), exactly one distinct value, resolved by the control process for the connecting UID: else
   ``401 unauthorized`` (``429 rate_limited`` while the UID's failure limit holds).
2. **Wire** - the request must fit the family's wire (``wires.py``): else its status and code.
3. **Relay** - the request is handed to ``FORWARD``, the gateway's upstream (``through_relay``): the session's
   provisioning from the runner (the hand-off and store of ``gateway.Gateway``, ``provisioned``) is
   - the relay form (``relay_grant``: upstream ``<relay>/<wire>``, ``Authorization: Bearer <grant token>``): the body
     goes unchanged to ``<relay>/<wire><path>`` with only the wire's forwarded query keys (``alt`` of the Gemini wire),
     the grant as the one credential header, ``Content-Type`` and ``Accept-Encoding: identity``; the relay checks the
     grant and the order, injects the provider's key and reports usage and refusals itself (ADR-538 section 3a);
   - or, for a family with a direct form (the second program; owner decision of 2026-12-14), the direct form of
     exactly this wire (``Credential.wire``, ``gateway_credentials``): the body goes unchanged to the provider's
     ``<upstream><path>`` - for the subscription login ``<upstream>/responses``, the path of the backend the pinned
     program uses for such a login (``UPSTREAM_PATHS``; openai/codex tag ``rust-v0.166.0``,
     ``codex-rs/codex-api/src/endpoint/responses.rs`` line 67) - with the session's end-to-end headers, from which
     its own credential headers, hop-by-hop headers and the names of the provisioning's extra headers are removed,
     and the injection of the provisioning (``Credential.upstream_headers``: ``Authorization: Bearer <key or access
     token>``, for the subscription ``chatgpt-account-id``). Exactly as for the first program, the key or token lives
     only in the memory of the gateway's API process: the program's process holds only its session token.
   Anything else, or none, is ``503 combination_unavailable`` detail ``relay``. The model must be one of the
   provisioning's (``400 model_not_allowed``). The session token never leaves the VM. The answer is streamed back
   unchanged (status, end-to-end headers, body). An unreachable relay or provider is ``502 unavailable``. The direct
   form, and the relay form of the second program (``_gated``), take a model-request slot, pass the turn gate and the
   budget and journal one ``usage`` record per request, as the first program's gateway does in both of its forms
   (ADR-538 section 3a, steps 5 and 7); one it answered itself (``400 model_not_allowed``, ``403
   turn_unconfirmed``, ``429 budget_exceeded``, ``502 unavailable``,
   ``503 combination_unavailable``) carries ``gateway_refusal: true``, as every answer
   the first program's gateway gives itself. A request the provider refused as too long is ``guest.error
   context_overflow``, and the first accepted one with tools after it carries ``context_answered``, as the first
   program's (``gateway`` module docstring; ``_journal``). One the provider accepted carries the prompt cache
   measurement of the first program's gateway (its step 8; ``_measured``). Known gap, issue #1398: the relay form of the
   relay-only program skips the slot, the turn gate and the budget and journals no usage, and the relay reports no usage
   either.

The control process unreachable is ``503 unavailable`` (``api_routes/model.py``).
"""

from __future__ import annotations

import contextlib
import http.client
import json
import re
import ssl
import sys
import threading
import uuid
from collections.abc import Callable, Iterator, Mapping
from dataclasses import dataclass
from email.message import Message
from functools import partial
from typing import Any
from urllib.parse import urlencode

from agent_guest import peer
from agent_guest.apisock import ApiClient, AuthLimited
from agent_guest.gateway import (
    GATEWAY_REFUSAL,
    RESPONSE_DROPPED,
    Gateway,
    attempted,
    gateway_for,
    guarded,
    provider_wait,
)
from agent_guest.gateway_credentials import SUBSCRIPTION_HEADER, Credential
from agent_guest.relay import DETAIL_RELAY, DIRECT_WIRES, UNAVAILABLE
from agent_guest.responses_usage import ResponsesMeter
from agent_guest.routing import Request, Response, json_response
from agent_guest.wires import Wire, WireRefused, WireRequest, wire_for

CHUNK = 64 * 1024
CONNECT_TIMEOUT = 30.0
READ_TIMEOUT = 600.0


def relay_error(status: int, code: str, message: str, detail: str | None = None) -> Response:
    error: dict[str, Any] = {"code": code, "message": message}
    if detail is not None:
        error["detail"] = detail
    return json_response({"error": error}, status)


def session_token(headers: Message, wire: Wire) -> str | None:
    """The session token of a request (step 1); None if absent or ambiguous."""
    found: set[str] = set()
    authorization = headers.get_all("Authorization") or []
    if len(authorization) > 1:
        return None
    if authorization:
        scheme, _, token = authorization[0].partition(" ")
        if scheme.lower() != "bearer" or not token.strip():
            return None
        found.add(token.strip())
    for name in ("x-api-key", *wire.token_headers):
        values = headers.get_all(name) or []
        if len(values) > 1:
            return None
        if values and values[0].strip():
            found.add(values[0].strip())
    return found.pop() if len(found) == 1 else None


@dataclass(frozen=True)
class RelayCall:
    """A checked request of a further program's family on its way upstream (step 3): to the central model relay, or
    in the direct form of a family that has one (the second program) to the provider."""

    session_id: str
    wire: Wire
    checked: WireRequest
    request: Request
    path: str
    raw: bytes
    control: ApiClient
    peer_table: str = ""


Forward = Callable[[RelayCall], Response]


def not_connected(call: RelayCall) -> Response:
    """The answer without a provisioning this route can use - neither the relay form nor the direct form of its own
    wire (module docstring, step 3)."""
    del call
    message = (
        "No model access of this program is connected for this session: neither the central model relay nor a direct"
        " access for this program."
    )
    return relay_error(503, UNAVAILABLE, message, DETAIL_RELAY)


class _Body:
    """The relay's answer body in chunks as they arrive; the connection is closed at its end, on an error or on
    ``close()`` (``routing.Handler`` closes every body it sent or dropped)."""

    def __init__(self, connection: http.client.HTTPConnection, upstream: http.client.HTTPResponse) -> None:
        self._connection = connection
        self._upstream = upstream

    def __iter__(self) -> Iterator[bytes]:
        try:
            while chunk := self._upstream.read1(CHUNK):
                yield chunk
        finally:
            self.close()

    def close(self) -> None:
        self._connection.close()


class _Metered(_Body):
    """The provider's answer on the direct path, streamed unchanged while ``responses_usage.ResponsesMeter`` reads it,
    which never interrupts it (``gateway.guarded``); at its end - read through, broken off or closed - one ``usage``
    record of the request is journaled (``journal``), as the first program's gateway journals one per forwarded
    request (``gateway.Gateway._finish``). An answer the program leaves is closed and not read on, the first program's
    rule for the same access (``gateway._drain``; this program has no ``platform`` access). The Responses wire
    names the usage only in its last event, so the record of an answer broken off before it has zero tokens, where the
    first program's keeps the input its first event named."""

    def __init__(
        self,
        connection: http.client.HTTPConnection,
        upstream: http.client.HTTPResponse,
        meter: ResponsesMeter,
        journal: Callable[[ResponsesMeter], None],
        slot: Any,
    ) -> None:
        super().__init__(connection, upstream)
        self._meter = meter
        self._journal: Callable[[ResponsesMeter], None] | None = journal
        self._slot = slot
        """The request's model-request slot (``gateway._Slot``), given back once the answer ended."""

    def __iter__(self) -> Iterator[bytes]:
        try:
            for chunk in super().__iter__():
                guarded(self._meter, partial(self._meter.feed, chunk))
                yield chunk
        finally:
            self.close()

    def close(self) -> None:
        journal, self._journal = self._journal, None
        try:
            with contextlib.suppress(Exception):  # a connection that cannot be closed costs neither record nor slot
                super().close()
            if journal is not None:
                guarded(self._meter, self._meter.finish)
                attempted(partial(journal, self._meter), "journaling")
        finally:
            self._slot.give_back()


def usage_body(
    call: RelayCall,
    credential: Credential | None,
    status: int,
    meter: ResponsesMeter,
    *,
    own: bool = False,
    named: str | None = None,
) -> dict[str, Any]:
    """The ``usage`` record of a request on the direct path (``guest/journal/usage.json``): the fields the first
    program's gateway writes (``gateway.Gateway._usage``) from what the Responses answer names. ``own``: the direct path
    answered the request itself (``_own_refusal``), so the record carries ``GATEWAY_REFUSAL``: its status is no answer
    of the provider. ``named``: the subscription record the relay's answer names (``Credential.served_by``).
    ``credential`` None: the session has none this route can use, so the record names no context window and no
    subscription, as the first program's (``gateway.Gateway._admit``)."""
    window = None if credential is None else credential.policy.context_window(call.checked.model)
    body: dict[str, Any] = {
        "request_id": f"gw_{uuid.uuid4().hex}",
        "model": call.checked.model,
        **meter.tokens(),
        "context_window_tokens": window or 0,
        "request_bytes": len(call.raw),
        "response_bytes": meter.size,
        "status": status,
    }
    if own:
        body[GATEWAY_REFUSAL] = True
    if meter.refusal is not None and status >= 400:
        body["refusal"] = meter.refusal
    if credential is not None:
        body.update(credential.served_by(named))
    return body


def _own_refusal(gateway: Gateway, call: RelayCall, credential: Credential | None, refused: Response) -> Response:
    """``refused``, an answer the direct path gave itself, journaled as ``usage`` with ``GATEWAY_REFUSAL`` - as the
    first program's gateway journals every answer it gives itself (``gateway.Gateway._refuse``,
    ``_usage(..., own=True)``). The runner takes such a status for no answer of the provider about the access: it
    sends no ``access_observation`` (``agent_runner.model.orders.observation``) and starts no quota read
    (``agent_runner.model.usage.handle``)."""
    meter = ResponsesMeter(status=refused.status)
    assert isinstance(refused.body, bytes)
    meter.size = len(refused.body)
    gateway.journal("usage", usage_body(call, credential, refused.status, meter, own=True), call.session_id)
    return refused


MEDIA_TYPE_RE = re.compile(r"[a-z0-9.+-]{1,40}/[a-z0-9.+-]{1,60}")
_UNTYPED = threading.Event()
"""Set once this process wrote that an answer came without a ``Content-Type`` (``_note``); a line that could not be
written leaves it unset, so the next such answer writes it."""
_UNTYPED_LOCK = threading.Lock()
"""Held while that line is checked and written. Never waited for: an answer that finds it taken leaves the line to the
one that is writing it, so a slow error output holds no other answer back."""


def _media_type(upstream: http.client.HTTPResponse) -> str:
    """The media type an answer names, for a log line: ``absent`` when it names none, ``malformed`` for a value that is
    no media type, which is never repeated."""
    named = upstream.getheader("Content-Type")
    if named is None:
        return "absent"
    kind = named.partition(";")[0].strip().lower()
    return kind if MEDIA_TYPE_RE.fullmatch(kind) else "malformed"


def _note(meter: ResponsesMeter, kind: str) -> None:
    """The lines of an answered request on the error output, with no content, key or account: that its usage was not
    read (broken off before its last event, or in a form the meter does not read: counted with zero tokens), and once
    per process that an answer came without a ``Content-Type`` - also when its usage was read, so the inferred cause
    (``responses_usage``) can be seen."""
    if meter.usage is None:
        sys.stderr.write(f"agent-guest-api: an answered model request named no usage content_type={kind}\n")
    if kind == "absent" and _UNTYPED_LOCK.acquire(blocking=False):
        try:
            if not _UNTYPED.is_set():
                sys.stderr.write("agent-guest-api: an answered model request came without a Content-Type\n")
                _UNTYPED.set()
        finally:
            _UNTYPED_LOCK.release()


def _offers_tools(raw: bytes) -> bool:
    """The Responses request is one of the agent's own loop: it offers tools. Narrower than ``_acts``: the program's
    request for a summary of the conversation offers none but names ``tool_choice`` ``auto`` (pinned program 0.166.0),
    and its answer is no sign that the conversation fits."""
    try:
        data = json.loads(raw)
    except ValueError:
        return False
    return isinstance(data, dict) and bool(data.get("tools"))


def _measured(
    gateway: Gateway, call: RelayCall, credential: Credential, upstream: http.client.HTTPResponse, started: float
) -> dict[str, Any]:
    """The prompt cache measurement of a gated request sent at ``started`` (``gateway.Gateway.measured``, the first
    program's); the wire names the lifetime the request asked for (``wires.WireRequest.cache_ttl``)."""
    return gateway.measured(
        call.session_id,
        upstream.status,
        model=call.checked.model,
        started=started,
        subscription=credential.served_by(upstream.getheader(SUBSCRIPTION_HEADER)),
        lifetime=lambda: call.checked.cache_ttl,
    )


def _journal(
    gateway: Gateway,
    call: RelayCall,
    credential: Credential,
    upstream: http.client.HTTPResponse,
    cache: Mapping[str, Any] | None = None,
) -> Callable[..., None]:
    """What is journaled once the answer ended: the ``usage`` of the request with its prompt cache measurement
    (``cache``, ``_measured``) and, when the provider refused it as too long, the overflow - the order, the mark and
    the meaning of ``context_answered`` of the first program's gateway (``gateway.Gateway._settle``,
    ``journal_usage``, ``overflowed``)."""
    status = upstream.status
    wait = provider_wait(upstream.getheader("Retry-After"))
    named = upstream.getheader(SUBSCRIPTION_HEADER)

    def journal(meter: ResponsesMeter) -> None:
        body = {**usage_body(call, credential, status, meter, named=named), **(cache or {})}
        if status >= 400 and wait is not None:
            body["retry_after"] = wait
        gateway.journal_usage(
            call.session_id,
            body,
            answers=lambda: 200 <= status < 300 and meter.accepted and _offers_tools(call.raw),
        )
        if meter.overflow:
            gateway.overflowed(call.session_id)
        if 200 <= status < 300:  # after the record: a line that cannot be written loses none
            _note(meter, _media_type(upstream))

    return journal


def _connect(credential: Credential) -> http.client.HTTPConnection:
    connection: http.client.HTTPConnection
    if credential.scheme == "https":
        connection = http.client.HTTPSConnection(
            credential.host, credential.port, timeout=CONNECT_TIMEOUT, context=ssl.create_default_context()
        )
    else:
        connection = http.client.HTTPConnection(credential.host, credential.port, timeout=CONNECT_TIMEOUT)
    connection.connect()
    assert connection.sock is not None
    connection.sock.settimeout(READ_TIMEOUT)
    return connection


UPSTREAM_PATHS = {("openai-responses", "subscription", "/v1/responses"): "/responses"}
"""``(wire, access, the program's path) -> the upstream path`` of a direct provisioning where it differs from the
program's path (module docstring, step 3)."""


def _direct(credential: Credential, call: RelayCall) -> bool:
    """The provisioning is the direct form of exactly the call's wire (module docstring, step 3)."""
    return not credential.relay and credential.wire is not None and credential.wire == call.wire.name


def _headers(credential: Credential, call: RelayCall) -> list[tuple[str, str]]:
    """The upstream headers of the call: the relay form's grant alone, or the direct form's injection with the
    session's end-to-end headers (module docstring, step 3)."""
    if credential.relay:
        content_type = call.request.headers.get("Content-Type") or "application/json"
        return [("Content-Type", content_type), (credential.auth_header, credential.auth_value)]
    return credential.upstream_headers(call.request.headers.items())


def _acts(raw: bytes) -> bool:
    """The Responses request can make the agent act: it offers tools or names a tool choice other than ``none`` (the
    first program's ``gateway.can_act`` for the Messages wire)."""
    try:
        data = json.loads(raw)
    except (ValueError, UnicodeDecodeError):
        return True  # fail closed: the wire let only a JSON object through, anything else is treated as acting
    if not isinstance(data, dict):
        return True
    choice = data.get("tool_choice")
    return bool(data.get("tools")) or (choice is not None and choice != "none")


def _direct_refusal(gateway: Gateway, call: RelayCall, credential: Credential, observed: float) -> Response | None:
    """The checks of the first program's gateway before it forwards (``gateway`` module docstring, steps 4 and 5) for
    the direct path: a request that can make the agent act only while the session's turn is confirmed (op
    ``turn.check``; else ``403 turn_unconfirmed`` and ``guest.error turn_unconfirmed``) - this program has no
    compaction window of its own, so nothing is forwarded outside a turn -, and the provisioning's budget (``429
    budget_exceeded``). A refusal is the direct path's own answer and journaled with ``gateway_refusal``
    (``_own_refusal``), like every answer the first program's gateway gives itself."""
    refused: Response | None = None
    if _acts(call.raw) and not gateway.turn(call.session_id)[0]:
        gateway.journal("guest.error", {"code": "turn_unconfirmed"}, call.session_id)
        refused = relay_error(403, "turn_unconfirmed", "The platform did not confirm a prompt for this turn.")
    elif not credential.policy.within_budget(observed):
        refused = relay_error(429, "budget_exceeded", "The daily model budget of the organization is used up.")
    return None if refused is None else _own_refusal(gateway, call, credential, refused)


def _gated(credential: Credential, call: RelayCall) -> bool:
    """The gateway's own checks and its usage journal apply to the call (module docstring, step 3): the direct form,
    and the relay form of a wire whose program also has a direct form (the second program, ``relay.DIRECT_WIRES``) -
    in either form exactly as the first program's gateway applies them in both of its forms (ADR-538 section 3a, steps
    5 and 7: the gateway keeps every check, and the usage of a request stays the guest's usage record). Known gap,
    issue #1398: the relay form of a relay-only program is not gated yet (its wire has no usage meter in the guest)."""
    return not credential.relay or call.wire.name in DIRECT_WIRES.values()


def through_relay(call: RelayCall) -> Response:
    """``FORWARD``: the request to the central model relay or, in the direct form, to the provider (module
    docstring, step 3). A gated call (``_gated``: the direct form, and the relay form of the second program) holds one
    of the VM's model-request slots of the first program's gateway from its checks until its answer ended
    (``gateway.Gateway.model_slot``; none free: ``529 overloaded``), passes the turn and budget checks
    (``_direct_refusal``) and journals one ``usage`` record per request (``_Metered``), as the first program's requests
    do; its own ``400 model_not_allowed`` and ``502 unavailable``, and the ``503`` of the second program's route
    without a usable provisioning, are journaled with ``gateway_refusal``
    (``_own_refusal``). Known gap, issue #1398: the relay form of a relay-only program gets none of this."""
    gateway = gateway_for(call.control, call.peer_table)
    found = gateway.provisioned(call.session_id)
    if found is None or not (found[0].relay or _direct(found[0], call)):
        refused = not_connected(call)
        metered = call.wire.name in DIRECT_WIRES.values()
        return _own_refusal(gateway, call, None, refused) if metered else refused
    credential, observed = found
    gated = _gated(credential, call)
    if credential.policy.context_window(call.checked.model) is None:
        refused = relay_error(400, "model_not_allowed", "The model is not allowed for this session.")
        return _own_refusal(gateway, call, credential, refused) if gated else refused
    if not gated:
        return _forward(gateway, call, credential, None)
    slot = gateway.model_slot()
    if not slot.take():
        return relay_error(529, "overloaded", "Too many model requests in this VM; retry shortly.")
    answer: Response | None = None
    try:
        answer = _direct_refusal(gateway, call, credential, observed) or _forward(gateway, call, credential, slot)
        return answer
    finally:
        if answer is None or not isinstance(answer.body, _Metered):
            slot.give_back()  # a metered answer gives it back when it ended


def _content_type(call: RelayCall, upstream: http.client.HTTPResponse) -> str:
    """The ``Content-Type`` the program gets: the upstream's; for an upstream that names none (inferred of the
    provider's endpoint for a subscription login, ``responses_usage``) the form a Responses request asks for
    (``stream`` true, ``wires``) when it was answered, else JSON."""
    streamed = call.wire.name == "openai-responses" and 200 <= upstream.status < 300
    return upstream.getheader("Content-Type") or ("text/event-stream" if streamed else "application/json")


def _forward(gateway: Gateway, call: RelayCall, credential: Credential, slot: Any) -> Response:
    """The checked request to its upstream and the answer streamed back (module docstring, step 3); `slot`: the
    model-request slot of a gated request (``_gated``), given back when its answer ended, None for an ungated one. An
    upstream a gated request cannot reach is its own ``502`` (``_own_refusal``)."""
    query = {name: value for name, value in call.request.query.items() if name in call.checked.forwarded_query}
    path = UPSTREAM_PATHS.get((str(credential.wire), credential.policy.access, call.path), call.path)
    target = credential.base_path + path + (f"?{urlencode(query)}" if query else "")
    connection: http.client.HTTPConnection | None = None
    try:
        connection = _connect(credential)
        connection.putrequest("POST", target, skip_accept_encoding=True)
        for name, value in _headers(credential, call):
            connection.putheader(name, value)
        connection.putheader("Accept-Encoding", "identity")
        connection.putheader("Content-Length", str(len(call.raw)))
        started = gateway.clock()
        connection.endheaders(call.raw)
        upstream = connection.getresponse()
    except (OSError, http.client.HTTPException, ValueError):
        if connection is not None:
            connection.close()
        if credential.relay:
            unreached = relay_error(502, "unavailable", "The central model relay could not be reached.")
        else:
            unreached = relay_error(502, "unavailable", "The model provider could not be reached.")
        return unreached if slot is None else _own_refusal(gateway, call, credential, unreached)
    headers: dict[str, str] = {}
    for name, value in upstream.getheaders():
        if name.lower() not in RESPONSE_DROPPED:
            headers[name] = f"{headers[name]}, {value}" if name in headers else value
    body: _Body
    if slot is None:
        body = _Body(connection, upstream)  # a relay-only program: unmetered, known gap (issue #1398)
    else:
        meter = ResponsesMeter(status=upstream.status)
        cache = _measured(gateway, call, credential, upstream, started)
        body = _Metered(connection, upstream, meter, _journal(gateway, call, credential, upstream, cache), slot)
    return Response(status=upstream.status, body=body, content_type=_content_type(call, upstream), headers=headers)


FORWARD: list[Forward] = [through_relay]
"""The gateway's relay upstream (module docstring, step 3); a test may replace the one entry."""


def forward(control: ApiClient, peer_table: str, request: Request, family: str, path: str) -> Response:
    wire = wire_for(family)
    try:
        token = session_token(request.headers, wire)
        session = control.resolve_session(token, peer.peer_uid(peer_table, request.server, request.peer))
    except AuthLimited:
        return relay_error(429, "rate_limited", "Too many failed session-token checks.")
    if session is None:
        return relay_error(401, "unauthorized", "The session token is missing or not valid.")
    assert request.stream is not None
    raw = request.stream.read()
    try:
        checked = wire.request(path, raw)
    except WireRefused as refused:
        return relay_error(refused.status, refused.code, "The request does not fit the program's wire.")
    return FORWARD[0](RelayCall(str(session["id"]), wire, checked, request, path, raw, control, peer_table))
