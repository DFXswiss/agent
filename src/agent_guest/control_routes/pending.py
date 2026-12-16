"""Pending MCP calls (02-data-model.md section 5 ``pending``, 03-api.md section 7.1): answer route and api.sock ops.

Library for GST-04/GST-07: the API process creates a pending call (``pending.create``), which journals an
``operation.request``, ``platform.query`` or ``workvm.call`` record carrying the new ``pending_id``; the runner
answers with ``POST /v1/pending/{id}/answer``; the API process waits for the answer with a time limit
(``pending.wait``).

* ``POST /v1/pending/{id}/answer {status, result | error}`` - ``{}``; unknown ID ``404 not_found``; a second, different
  answer ``409 state_conflict`` (an identical repeat is accepted)
* op ``pending.create {session_id, kind: "operation" | "query" | "workvm", body} -> {pending_id}`` - ``body`` is the
  journal body without ``pending_id``; it is validated with the ID added (``request_invalid`` with pointers); the
  kind ``relay`` is the orchestrator tool's alone (``orch.sock``, ``control_routes/orchestrator.py``) and refused here;
  an operation the session's rights profile does not allow is recorded ``local_check: "rejected"`` with
  ``rights_denied`` (``profiles.refusal``, ADR-094 section 3), so the runner never executes it; the call is answered
  at once with that rejection (the runner answers no locally rejected request); a body with ``origin`` is refused
  (``request_invalid``): only the control process's own door of a monitor's check journals it (``created``, ADR-940)
* op ``pending.wait {pending_id, session_id, timeout <= 33} -> {state: "answered", answer} | {state: "waiting"}``;
  33 s is the longest MCP wait (``get_operation``/``get_subagent_result``: ``wait_seconds`` ≤ 30 plus the read margin,
  GST-07; the work VM tools: ``wait_seconds`` ≤ 30 plus 5 s, KOR-29); a longer wait (``request_operation`` of
  ``mail.find``, ADR-099 section 5) asks again for the same ``pending_id``; the optional ``final: true`` (the tool's
  only wait for a read or work VM call) ends a call still unanswered at the time limit at once with
  ``guest.error pending_unanswered`` (``state.Pending.unanswered``) instead of an hour later as ``pending_expired``
"""

from __future__ import annotations

from typing import Any, Literal, cast

from agent_guest import profiles, sessions
from agent_guest.control import ControlContext
from agent_guest.journal import JournalError
from agent_guest.routing import HttpError, Request, Response, Route, json_response
from agent_guest.state import PENDING_KINDS, StateError

MAX_WAIT_SECONDS = 33
Kind = Literal["operation", "query", "workvm", "relay"]


def answer(context: ControlContext, request: Request) -> Response:
    try:
        context.pending.answer(request.params["id"], request.data)
    except StateError as error:
        raise HttpError(error.code) from None
    return json_response({})


def create(context: ControlContext, args: dict[str, Any]) -> dict[str, Any]:
    session_id, kind, body = args.get("session_id"), args.get("kind"), args.get("body")
    if (
        set(args) != {"session_id", "kind", "body"}
        or not isinstance(session_id, str)
        or kind not in PENDING_KINDS
        or kind == "relay"
        or not isinstance(body, dict)
        or "pending_id" in body
        or ORIGIN in body
    ):
        raise StateError("request_invalid")
    return created(context, session_id, cast(Kind, kind), body)


ORIGIN = "origin"
"""A journal field only the control process sets (a monitor's door, `agent_guest.monitor.asker`), never a session's
tool through api.sock: the op `pending.create` refuses it."""


def created(context: ControlContext, session_id: str, kind: Kind, body: dict[str, Any]) -> dict[str, Any]:
    """Journal a pending call of the session (module docstring, `pending.create`); the control process's own callers
    (a monitor's door) come here directly."""
    refused = None
    if kind == "operation" and body.get("local_check") == "passed":
        refused = profiles.refusal(sessions.manager(context).profile(session_id), body.get("type"))
        if refused is not None:
            body = {**body, "local_check": "rejected", "local_error": refused}
    try:
        pending_id = context.pending.create(session_id, kind, body)
    except JournalError as error:
        if error.code == "unavailable":
            raise
        raise JournalError("request_invalid", error.detail) from None
    if refused is not None:
        # the runner never answers a locally rejected request: the call is answered here at once
        result = {"operation_id": body["operation_id"], "status": "rejected", "error": refused}
        context.pending.answer(pending_id, {"status": "ok", "result": result})
    return {"pending_id": pending_id}


def wait(context: ControlContext, args: dict[str, Any]) -> dict[str, Any]:
    pending_id, session_id, timeout = args.get("pending_id"), args.get("session_id"), args.get("timeout")
    final = args.get("final", False)
    if (
        not {"pending_id", "session_id", "timeout"} <= set(args) <= {"pending_id", "session_id", "timeout", "final"}
        or not isinstance(final, bool)
        or not isinstance(pending_id, str)
        or not isinstance(session_id, str)
        or not isinstance(timeout, int | float)
        or isinstance(timeout, bool)
        or not 0 <= timeout <= MAX_WAIT_SECONDS
    ):
        raise StateError("request_invalid")
    result = context.pending.wait(pending_id, timeout, session_id, final)
    if result is None:
        return {"state": "waiting"}
    return {"state": "answered", "answer": result}


ROUTES = [
    Route(
        "POST",
        "/v1/pending/{id}/answer",
        answer,
        request_schema="guest/pending-answer.request.json",
        path_params={"id": "common.json#/$defs/uuid"},
    )
]
API_OPS = {"pending.create": create, "pending.wait": wait}
