"""``PUT /v1/sessions/{id}/credential`` (03-api.md §7.1) and its hand-off to the API process (op ``credential.take``).

The model credential of a session must end up in the memory of the API process only (05-runner.md §10.2,
``gateway_credentials.py``). The runner talks to the control process, and ``api.sock`` is served by the control
process, so the credential waits in a hand-off slot of this process (memory only, one per session, a newer
provisioning replaces an older one) until the API process takes it on the session's next model request:

* ``PUT /v1/sessions/{id}/credential`` - body ``guest/session-credential.request.json`` -> ``{}``; unknown or
  inactive session ``404 not_found``; rules the schema cannot state (reserved or repeated extra header names,
  user information, query or fragment in the upstream URL) ``400 request_invalid`` with the pointer; a plaintext
  provider credential for a session of a relay-only program (``relay.refuse_plaintext``, ADR-1027) ``400
  request_invalid`` with ``/auth_value``, and a plaintext credential whose ``wire`` is not the one of the session's
  program (the direct form of the second program names ``openai-responses``, the first program's names none) with
  ``/wire``, never stored. After the
  hand-off slot is filled, ``sessions.credential_provisioned`` starts the agent of a session that waits in
  ``sandbox_ready`` (05 section 6.1 step 5, GST-05); for a running session it does nothing (refresh).
* op ``credential.take {session_id} -> {credential: body | null, active: [session IDs]}`` - removes and returns the
  waiting provisioning of the session; ``active`` lets the API process drop credentials of ended sessions. Slots of
  sessions that are no longer active are discarded on every take.

The slot is never written to the journal or a file and never logged; a provisioning that the API process has not
taken yet is lost with a restart of the control process (the runner provisions again, 05 §6.1).
"""

from __future__ import annotations

import threading
from typing import Any

from agent_guest import relay, relay_grant, sessions
from agent_guest.control import ControlContext
from agent_guest.gateway_credentials import CredentialInvalid, parse_credential
from agent_guest.routing import HttpError, Request, Response, Route, json_response
from agent_guest.state import INACTIVE_STATES, StateError


class Handoff:
    """Provisionings waiting for the API process, keyed by session ID; thread-safe."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._waiting: dict[str, dict[str, Any]] = {}

    def offer(self, session_id: str, body: dict[str, Any]) -> None:
        with self._lock:
            self._waiting[session_id] = body

    def take(self, session_id: str, active: set[str]) -> dict[str, Any] | None:
        with self._lock:
            for name in [name for name in self._waiting if name not in active]:
                del self._waiting[name]
            return self._waiting.pop(session_id, None)

    def waiting(self) -> list[str]:
        with self._lock:
            return sorted(self._waiting)


_HANDOFF = "_credential_handoff"
_HANDOFF_LOCK = threading.Lock()


def handoff(context: ControlContext) -> Handoff:
    """The hand-off of this control process, attached to its context like the session manager (GST-05)."""
    with _HANDOFF_LOCK:
        found = vars(context).get(_HANDOFF)
        if not isinstance(found, Handoff):
            found = vars(context)[_HANDOFF] = Handoff()
        return found


def _active(context: ControlContext) -> set[str]:
    return {session.id for session in context.state.sessions() if session.state not in INACTIVE_STATES}


def _relay(context: ControlContext, session_id: str, data: dict[str, Any]) -> dict[str, Any] | Response:
    """The provisioning body of the relay form (``relay_grant``), or the answer ``{grant: "stale", boot_key}`` when
    the boot key of this start (``ControlContext.boot_key``, ``bootkey.BootKey``) does not open the grant: the runner
    keeps and reports that key and provisions the next grant."""
    key = context.boot_key
    relay = data["relay"]
    try:
        grant = relay_grant.open_grant(key, session_id, str(relay["grant_id"]), str(relay["sealed"]))
    except relay_grant.GrantStale:
        return json_response({"grant": "stale", "boot_key": key.public_text})
    except relay_grant.GrantInvalid:
        raise HttpError("request_invalid", detail=["/relay/sealed"]) from None
    return relay_grant.credential_body(grant, data)


def provision(context: ControlContext, request: Request) -> Response:
    session_id = request.params["id"]
    if session_id not in _active(context):
        raise HttpError("not_found")
    body: dict[str, Any] = request.data
    answer: dict[str, Any] = {}
    if "relay" in body:
        found = _relay(context, session_id, body)
        if isinstance(found, Response):
            return found
        body = found
        answer = {"grant": "opened", "boot_key": context.boot_key.public_text}
    try:
        family = sessions.session_program(context, session_id).family
        relay.refuse_plaintext(family, request.data)
    except relay.RelayError as error:
        # ADR-1027: a provider key of a relay-only family never enters the VM, not even as a refused body kept; a
        # credential of another family than the session's program never reaches that program's route
        pointer = "/wire" if error.code == "wire_mismatch" else "/auth_value"
        raise HttpError("request_invalid", detail=[pointer]) from None
    try:
        parse_credential(body)
    except CredentialInvalid as error:
        raise HttpError("request_invalid", detail=[error.pointer]) from None
    handoff(context).offer(session_id, body)
    sessions.credential_provisioned(context, session_id)
    return json_response(answer)


def take(context: ControlContext, args: dict[str, Any]) -> dict[str, Any]:
    session_id = args.get("session_id")
    if set(args) != {"session_id"} or not isinstance(session_id, str):
        raise StateError("request_invalid")
    active = _active(context)
    return {"credential": handoff(context).take(session_id, active), "active": sorted(active)}


ROUTES = [
    Route(
        "PUT",
        "/v1/sessions/{id}/credential",
        provision,
        request_schema="guest/session-credential.request.json",
        path_params={"id": "common.json#/$defs/uuid"},
        max_body=64 * 1024,
    )
]
API_OPS = {"credential.take": take}
