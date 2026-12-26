"""``POST /v1/sessions/{id}/files/fetch`` (03-api.md section 7.1, guest change ``GUEST-FILES-FETCH``; ADR-2020 ML-06):
the control process downloads the archive of a ``github.checkout`` behind the short-lived codeload link the runner hands
it and imports it into the workspace (``agent_guest.fetch``).

Body ``{dir, url, object_format}`` -> ``{files, bytes, skipped, listing}``, serialized by ``fetch`` before the move
into place so that its size is checked there. The import is the workspace scanner's baseline, as an import of
``files/import`` is (``Capture.import_guard``, HOT-06). Unknown session ``404 not_found``; stopped or failed session
``409 state_conflict``; the refusals of ``fetch`` with their codes and causes (``request_invalid`` with
``link_refused`` or ``archive_invalid``, ``path_invalid``, ``size_exceeded``, ``unavailable`` with ``fetch_refused``,
``fetch_failed`` or ``answer_too_large``).
"""

from __future__ import annotations

from agent_guest import fetch, files
from agent_guest.control import ControlContext
from agent_guest.control_routes import capture
from agent_guest.routing import HttpError, Request, Response, Route
from agent_guest.state import INACTIVE_STATES


def fetch_files(context: ControlContext, request: Request) -> Response:
    session = context.state.session(request.params["id"])
    if session is None:
        raise HttpError("not_found")
    if session.state in INACTIVE_STATES:
        raise HttpError("state_conflict")
    data = request.data
    try:
        done = fetch.fetch(
            session,
            data["dir"],
            data["url"],
            data["object_format"],
            guard=capture.capture(context).import_guard(session),
        )
    except files.FilesError as error:
        raise HttpError(error.code, cause=error.cause) from None
    return Response(body=done)


ROUTES = [
    Route(
        "POST",
        "/v1/sessions/{id}/files/fetch",
        fetch_files,
        request_schema="guest/session-files-fetch.request.json",
        path_params={"id": "common.json#/$defs/uuid"},
    )
]
