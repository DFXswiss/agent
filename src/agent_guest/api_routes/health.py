"""``GET /v1/health`` of the API process: reachability of port 7700 and of the control process behind it.

Answers ``{"state": "ok", "guest_version": ...}`` when the control process answers ``hello`` on ``api.sock`` within
``HEALTH_SECONDS``, else ``503 {"error": "unavailable"}``: a probe reports the state now and waits for a control
process that is starting again no longer than that (``apisock.RECONNECT_SECONDS`` is for the calls of sessions).
Needs no session token and returns nothing session-specific.
"""

from __future__ import annotations

from agent_guest.apisock import ApiSockError
from agent_guest.routing import HttpError, Request, Response, Route, json_response
from agent_guest.server import ApiContext

HEALTH_SECONDS = 1.0


def health(context: ApiContext, request: Request) -> Response:
    try:
        hello = context.control.call("hello", timeout=HEALTH_SECONDS)
    except ApiSockError:
        raise HttpError("unavailable") from None
    return json_response({"state": "ok", "guest_version": hello["guest_version"]})


ROUTES = [Route("GET", "/v1/health", health, body="none")]
