"""A monitor's check on the control socket (ADR-940 sections 2 and 3, P2; ``monitor.py``).

* ``POST /v1/sessions/{id}/monitor/check {path}`` -> ``{script, size}``: the file of a check in the session's
  workspace (b64u, at most 256 KiB) for ``monitor.set_check``; ``path_invalid``, ``not_found``, ``size_exceeded``.
* ``POST /v1/sessions/{id}/monitor/run {run_id, task_id, interpreter, script, salt, last_ok_at, state, timeout_s}`` ->
  the report of the run (``monitor.run``): the check runs as the account ``agent-monitor`` with the door to the
  session's operations; the answer comes when the run ended, at most its time limit and the stop's grace later.

Unknown session ``404 not_found``; a stopped or failed session ``409 state_conflict``; malformed fields
``request_invalid``.
"""

from __future__ import annotations

import base64
from typing import Any

from agent_guest import files, monitor
from agent_guest.control import ControlContext
from agent_guest.routing import HttpError, Request, Response, Route, json_response
from agent_guest.state import INACTIVE_STATES, Session

UUID = {"id": "common.json#/$defs/uuid"}
sandbox = monitor.Sandbox()
"""The sandbox of every run (tests replace it)."""


def _session(context: ControlContext, session_id: str) -> Session:
    found = context.state.session(session_id)
    if found is None:
        raise HttpError("not_found")
    if found.state in INACTIVE_STATES:
        raise HttpError("state_conflict")
    return found


def _bytes(text: str) -> bytes:
    """The bytes of b64u text the request schema checked (``common.json#/$defs/b64u``)."""
    return base64.urlsafe_b64decode(text + "=" * (-len(text) % 4))


def check(context: ControlContext, request: Request) -> Response:
    session = _session(context, request.params["id"])
    try:
        script = monitor.read_check(session, request.data["path"])
    except files.FilesError as error:
        raise HttpError(error.code) from None
    encoded = base64.urlsafe_b64encode(script).rstrip(b"=").decode("ascii")
    return json_response({"script": encoded, "size": len(script)})


def run(context: ControlContext, request: Request) -> Response:
    session = _session(context, request.params["id"])
    data: dict[str, Any] = request.data
    salt, script = _bytes(data["salt"]), _bytes(data["script"])  # the salt is 32 bytes by the schema
    if not script:
        raise HttpError("request_invalid")
    order = monitor.Order(
        run_id=data["run_id"],
        task_id=data["task_id"],
        interpreter=data["interpreter"],
        script=script,
        salt=salt,
        last_ok_at=data["last_ok_at"],
        state=data["state"],
        timeout_s=data["timeout_s"],
    )
    return json_response(monitor.run(order, monitor.asker(context, session.id), sandbox))


ROUTES = [
    Route(
        "POST",
        "/v1/sessions/{id}/monitor/check",
        check,
        request_schema="guest/session-monitor-check.request.json",
        path_params=UUID,
    ),
    Route(
        "POST",
        "/v1/sessions/{id}/monitor/run",
        run,
        request_schema="guest/session-monitor-run.request.json",
        max_body=1024 * 1024,
        path_params=UUID,
    ),
]
