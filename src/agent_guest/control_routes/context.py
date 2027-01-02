"""Context checkpoints of a session on the control socket (ADR-072 sections 2 and 7, 03-api.md section 7.1;
``contexts.py``).

* ``POST /v1/sessions/{id}/context/export {workspace_max_bytes, transcript_max_bytes, trees?, exclude}`` ->
  ``application/x-tar``: the context archive (``context.json``, ``transcript/``; never the workspace - the hub stores
  no copies of code, ADR-072 addendum 2026-12-12) with its conversation without the pictures ``exclude`` names (the
  hub's rule, the same day's addendum: the hub stores no pictures; an order without it is ``400 request_invalid``,
  cause ``decision_missing``, ``exclude_of``) in any state of a session whose sandbox exists (also ``suspended``,
  ``stopped`` and ``failed``: the directories are kept after the end). ``trees``
  (``[{dir, files, format?, executable? | executable_bits?}]``, the session's repositories with the blobs and, where
  the runner knows them, the executable files of their newest commit, by name or as one bit per path):
  ``context.json`` names ``workspace: "none"`` and ``unsaved``, what of the workspace git does not hold
  (``contexts.Unsaved``); without it ``workspace: "omitted_too_large"`` (not counted, never ``empty``).
  Unknown session ``404 not_found``; a session without conversation (or without a recorded task) ``409
  state_conflict``; a transcript over ``transcript_max_bytes`` ``413 size_exceeded``. The export first waits, bounded,
  for a quiet transcript -
  for an ``idle`` session until the turn's final answer is written - and a conversation without a complete turn
  (no ``user`` and ``assistant`` record) is ``409 state_conflict`` as well (``contexts.settle``, KOR-33 E2E). With
  ``trees`` these two refusals name what git holds of the workspace as ``detail.cause``, ``workspace_clean`` or
  ``workspace_unsaved`` (ADR-4681 section 8), none when it could not be counted. An
  export that fails otherwise is ``503 unavailable`` with ``detail.cause``: ``file_changed`` (a ``.jsonl`` file
  became shorter while it was read), ``owner_unknown``, the error number of a failed file operation (``enospc``,
  ``emfile``, ``eio``, ...) or ``out_of_memory``, each with its traceback in the control process's log; any other
  error stays a bare ``unavailable`` of the router (the runner logs ``cause=unknown``). An export that began after
  the session ended and was handed out to its last byte - or found nothing to save - tells the session manager that
  the host holds the session's final state (``SessionManager.saved``, ADR-539): its directories may leave the guest.
* ``POST /v1/contexts/{id}/stage`` - body ``application/x-tar`` (a context archive, ``Content-Length`` at most
  ``contexts.MAX_STAGE_BYTES``, ``413 size_exceeded`` before anything is read) -> ``{files, bytes}``: staged for the
  session ``{id}`` that a following ``POST /v1/sessions`` with ``restore`` creates (or resumes, when a ``suspended``
  session of this ID exists here). The stage also records the directory the session is shown under, replaces
  paths of the transcript where that is needed (``contexts`` module docstring) and records its baseline, so the
  create only moves files (KOR-33 review no. 9). A guest session with this ID that is not
  ``suspended`` is ``409 state_conflict``; a staging root that is no directory ``503 unavailable`` with
  ``detail.cause`` ``stage_root_invalid``; a refused archive ``400 request_invalid`` (anything but regular files,
  directories and links inside ``work/``; transcript files of another conversation; a bad ``context.json``) or
  ``path_invalid``, ``413 size_exceeded``.
"""

from __future__ import annotations

import errno
import sys
import time
import traceback
from collections.abc import Callable, Generator, Iterable
from typing import Any

from agent_guest import codex_runtime, contexts, fscrypt, screenshots, sessions
from agent_guest.clock import iso_ms
from agent_guest.control import ControlContext
from agent_guest.driver import AGENT_KIND
from agent_guest.files import FilesError
from agent_guest.routing import HttpError, Request, Response, Route, json_response

EXPORT_REQUEST_BYTES = 64 * 1024 * 1024
"""Body limit of the export request: room for the ``trees`` of large repositories (``files.MAX_ENTRIES`` paths of up to
a few hundred bytes with their blob)."""


def header_key(request: Request) -> bytes | None:
    """The session folder's key a request names (``X-Folder-Key``, ADR-776 section 4); ``request_invalid`` for a
    malformed one."""
    text = request.headers.get(fscrypt.KEY_HEADER)
    try:
        return None if text is None else fscrypt.decode_key(text)
    except ValueError:
        raise HttpError("request_invalid") from None


def unlock_folder(context: ControlContext, request: Request) -> None:
    """The folder key of a checkpoint's export into the file system's keyring (ADR-776 section 4): an ended session's
    folder whose key left the kernel with a restart of the VM - only a start or resume brings it otherwise - is read
    again for its checkpoint (a file export serves only a live session). The session's purge removes it again.
    ``unavailable`` (cause ``folder_key``) when the kernel refuses it."""
    key = header_key(request)
    if key is None:
        return
    try:
        fscrypt.add_key(sessions.manager(context).paths.sessions_root, key)
    except fscrypt.FscryptError:
        raise HttpError("unavailable", cause="folder_key") from None


def export_context(context: ControlContext, request: Request) -> Response:
    session = context.state.session(request.params["id"])
    if session is None:
        raise HttpError("not_found")
    unlock_folder(context, request)
    manager = sessions.manager(context)
    task_id = manager.task_id(session.id)
    if task_id is None:
        raise HttpError("state_conflict")
    exclude = exclude_of(context, session.id, request.data)
    began = context.journal.clock.now()
    # the second program's conversation is its thread's rollout, under the attested version of its golden (ADR-1027)
    codex = manager.agent_kind(session.id) == "codex"
    try:
        stream = contexts.export_context(
            session,
            task_id=task_id,
            agent_version=codex_runtime.CAPABILITY if codex else context.info.claude_version,
            created_at=iso_ms(began),
            workspace_max=request.data["workspace_max_bytes"],
            transcript_max=request.data["transcript_max_bytes"],
            exclude=exclude,
            clock=contexts.Settle(state=lambda: _state(context, session.id)),
            trees=None if "trees" not in request.data else contexts.trees_of(request.data["trees"]),
            agent_kind=contexts.CODEX_KIND if codex else AGENT_KIND,
        )
    except FilesError as error:
        if error.code == "state_conflict":
            manager.saved(session.id, began)  # no complete turn: the host keeps nothing of it (`nothing`, HOT-24)
        raise HttpError(error.code, cause=error.cause) from None
    except OSError as error:
        # the stage could not be written or a file not read (a full disk, too many open files, an I/O error): named
        # by its error number, so the runner's log tells why the checkpoint failed (before: a bare `unavailable`);
        # the traceback stays in this process's log, as the router writes it for any other error
        traceback.print_exc(file=sys.stderr)
        raise HttpError("unavailable", cause=os_cause(error)) from None
    except MemoryError:
        traceback.print_exc(file=sys.stderr)
        raise HttpError("unavailable", cause="out_of_memory") from None
    body = _handed_out(stream, lambda: manager.saved(session.id, began))
    return Response(body=body, content_type="application/x-tar")


def exclude_of(context: ControlContext, session_id: str, data: dict[str, Any]) -> contexts.Exclude:
    """The order's ``exclude`` with the session's recorded screenshot files (``screenshots``); an order without it is
    ``400 request_invalid`` with ``detail`` ``/exclude`` and cause ``decision_missing``: the guest keeps no rule of its
    own of what a checkpoint leaves out (ADR-072 addendum 2026-12-12, ADR-820)."""
    rule = data.get("exclude")
    if rule is None:
        raise HttpError("request_invalid", detail=["/exclude"], cause="decision_missing")
    return contexts.exclude_of(rule, written_files(context, session_id))


def written_files(context: ControlContext, session_id: str) -> set[tuple[str, str]]:
    """The files the screenshot tools wrote for the session (``screenshots.recorded``); ``503 unavailable`` with cause
    ``screenshots_unreadable`` when its record does not open - no export goes out as if there were none."""
    try:
        with context.journal.transaction() as db:
            return screenshots.recorded(db, context.journal.sealer, session_id)
    except screenshots.Unreadable:
        raise HttpError("unavailable", cause="screenshots_unreadable") from None


def os_cause(error: OSError) -> str:
    """`enospc`, `emfile`, `eio`, ... of an `OSError`; `oserror` without a known error number."""
    name = errno.errorcode.get(error.errno or 0)
    return name.lower() if name is not None else "oserror"


def _handed_out(stream: Iterable[bytes], done: Callable[[], None]) -> Generator[bytes, None, None]:
    """``stream``, then ``done()`` once its last byte was handed to the connection - never when the runner went away
    before (ADR-539: an ended session's directory leaves the guest once the host holds its final state)."""
    yield from stream
    done()


def _state(context: ControlContext, session_id: str) -> str | None:
    """The session's current state (the export waits for an ``idle`` session's last turn)."""
    current = context.state.session(session_id)
    return None if current is None else current.state


def stage_context(context: ControlContext, request: Request) -> Response:
    session_id = request.params["id"]
    existing = context.state.session(session_id)
    if existing is not None and existing.state != "suspended":
        raise HttpError("state_conflict")
    stream = request.stream
    assert stream is not None
    root = sessions.manager(context).paths.sessions_root
    key = header_key(request)
    try:
        done = contexts.stage(root, session_id, stream, now=time.time(), key=key)
    except FilesError as error:
        raise HttpError(error.code, cause=error.cause) from None
    return json_response(done)


ROUTES = [
    Route(
        "POST",
        "/v1/sessions/{id}/context/export",
        export_context,
        request_schema="guest/session-context-export.request.json",
        max_body=EXPORT_REQUEST_BYTES,
        path_params={"id": "common.json#/$defs/uuid"},
    ),
    Route(
        "POST",
        "/v1/contexts/{id}/stage",
        stage_context,
        request_schema="guest/context-stage.request.json",
        body="raw",
        max_body=contexts.MAX_STAGE_BYTES,
        path_params={"id": "common.json#/$defs/uuid"},
    ),
]
