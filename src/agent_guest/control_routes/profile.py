"""``PUT /v1/sessions/{id}/profile`` (ADR-112 section 3; 03-api.md section 7.1).

Body ``guest/session-profile.request.json`` ``{profile}``: the session's current rights profile (``{name, operations,
reads}``, null: none). A person may change the profile of a running task, above all switch the orchestrator mode on
or off; the runner sends the change at once, and from then on the PreToolUse hook withholds what the new profile
withholds and ``request_operation`` refuses what it does not allow (``sessions.SessionManager.set_profile``). Answer
``{}``; an unknown or ended session ``404 not_found``.
"""

from __future__ import annotations

from agent_guest import sessions
from agent_guest.control import ControlContext
from agent_guest.routing import HttpError, Request, Response, Route, json_response


def put_profile(context: ControlContext, request: Request) -> Response:
    try:
        sessions.manager(context).set_profile(request.params["id"], request.data["profile"])
    except sessions.SessionError as error:
        raise HttpError(error.code) from None
    return json_response({})


ROUTES = [
    Route(
        "PUT",
        "/v1/sessions/{id}/profile",
        put_profile,
        request_schema="guest/session-profile.request.json",
        path_params={"id": "common.json#/$defs/uuid"},
    ),
]
