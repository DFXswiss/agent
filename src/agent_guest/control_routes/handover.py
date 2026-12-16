"""The guest's control routes of an operation handed to a central executor (ADR-538 section 4b; 03-api.md section 7.1;
guest change ``ADR-538-P4-transfer``). The formats are ``agent_guest.handover``; everything here runs in the control
process, which alone holds the boot key and loads the pinned library (key-model.md KM-37).

* ``PUT /v1/sessions/{id}/handover/{operation_id}`` - ``{executor, seq, kem, type}``: the central executor the hub
  named for the operation, its certification and X25519 device key as the runner checked them against its verified
  platform log, and the operation's type -> ``{}``. A newer one replaces it (a new attempt has a new route). A key
  nothing can be sealed to (a small-order point such as 32 zero bytes) is refused ``400 request_invalid`` ``/kem``
  and never stored.
* ``POST .../export`` - ``{kind, dir, paths?, object_format?}``: the one export of a ``github.commit``
  (``commit_snapshot``: the archive of ``files/export``) or of a ``github.merge_base`` (``workspace_listing``: one line
  ``path NUL blob NUL mode LF`` per file of that archive, sorted, with the git blob of ``object_format``), sealed to the
  named executor -> ``application/octet-stream``: the framed parts, and the headers ``X-Export-Files`` and
  ``X-Export-Bytes`` (the exported files and their bytes, for the runner's checks). The envelope stays here for the
  operation's ``params`` item. A listing of no file is ``400 request_invalid`` ``/dir``: a transfer carries at least
  one byte.
* ``POST .../params`` - ``{params}`` -> ``{item}``: the ``params`` item sealed to the named executor, with the envelope
  of the operation's export when one was made.
* ``POST .../result`` - ``{sealed}`` -> ``{state}``: ``opened`` with ``{type, result}``; ``archive`` with ``{type,
  result}`` and ``large`` when the result names a transfer, whose parts ``.../transfer`` takes next; ``stale`` with this
  start's ``boot_key`` when the seal was made for an earlier one.
* ``POST .../transfer?dir=&replace=&changes=`` - header ``X-Transfer-Key`` (the key item sealed to the boot key, b64u),
  body ``application/octet-stream`` of framed parts -> ``{state}``: ``imported`` with ``{files, bytes}`` (an archive,
  imported as ``files/import`` imports it), ``opened`` with ``{type, result}`` (a large result), ``stale`` with
  ``boot_key``.

Unknown or inactive session ``404 not_found``; an operation without its executor, or a transfer no opened result
named, ``409 state_conflict``; a value that opens but does not belong to the operation, or a malformed one, ``400
request_invalid`` with its pointer; above a bound ``413 size_exceeded``. Nothing of a value is written to the journal
or a log; what an operation holds here lives in this process's memory and goes with the session.
"""

from __future__ import annotations

import hashlib
import io
import os
import tarfile
import tempfile
import threading
from collections.abc import Iterator
from dataclasses import dataclass, field
from typing import Any

from agent_guest import files, handover
from agent_guest.control import ControlContext
from agent_guest.control_routes import capture
from agent_guest.routing import HttpError, Request, Response, Route, json_response
from agent_guest.state import INACTIVE_STATES, Session

PARTS_TYPE = "application/octet-stream"
KEY_HEADER = "X-Transfer-Key"
MAX_TRANSFER_BODY = 2 * handover.ARCHIVE_BYTES
"""The route's bound of a framed transfer; each request is held to the exact length its descriptor gives."""


@dataclass
class Operation:
    """What one handed-over operation holds in this process."""

    executor: handover.Executor
    envelope: dict[str, Any] | None = None
    downward: handover.Downward | None = None


@dataclass
class Operations:
    """The operations of the sessions of this process, keyed by session and operation ID; thread-safe."""

    lock: threading.Lock = field(default_factory=threading.Lock)
    items: dict[tuple[str, str], Operation] = field(default_factory=dict)

    def put(self, key: tuple[str, str], operation: Operation, active: set[str]) -> None:
        with self.lock:
            for gone in [name for name in self.items if name[0] not in active]:
                del self.items[gone]
            self.items[key] = operation

    def get(self, key: tuple[str, str]) -> Operation:
        with self.lock:
            found = self.items.get(key)
        if found is None:
            raise HttpError("state_conflict")
        return found


_OPERATIONS = "_handover_operations"
_OPERATIONS_LOCK = threading.Lock()


def operations(context: ControlContext) -> Operations:
    """The operations of this control process, attached to its context like the credential hand-off."""
    with _OPERATIONS_LOCK:
        found = vars(context).get(_OPERATIONS)
        if not isinstance(found, Operations):
            found = vars(context)[_OPERATIONS] = Operations()
        return found


def _session(context: ControlContext, session_id: str) -> Session:
    found = context.state.session(session_id)
    if found is None or found.state in INACTIVE_STATES:
        raise HttpError("not_found")
    return found


def _key(request: Request) -> tuple[str, str]:
    return request.params["id"], request.params["operation_id"]


def put_executor(context: ControlContext, request: Request) -> Response:
    _session(context, request.params["id"])
    data = request.data
    kem = handover.unb64u(data["kem"], "/kem")  # the schema's b64u_32: 32 canonical bytes
    try:
        handover.check_key(kem)  # a small-order point passes the schema; nothing could be sealed to it
    except handover.Invalid as error:
        raise HttpError("request_invalid", detail=[error.pointer]) from None
    executor = handover.Executor(str(data["executor"]), int(data["seq"]), kem, str(data["type"]))
    active = {session.id for session in context.state.sessions() if session.state not in INACTIVE_STATES}
    operations(context).put(_key(request), Operation(executor), active)
    return json_response({})


def seal_params(context: ControlContext, request: Request) -> Response:
    session_id, operation_id = _key(request)
    _session(context, session_id)
    found = operations(context).get((session_id, operation_id))
    body: dict[str, Any] = {"params": request.data["params"]}
    if found.envelope is not None:
        body["transfer"] = found.envelope
    try:
        item = handover.seal_item(found.executor, operation_id, session_id, body)
    except handover.TooLarge:
        raise HttpError("size_exceeded") from None
    except handover.Invalid as error:  # a value body JSON cannot encode: a number out of range, a lone surrogate
        raise HttpError("request_invalid", detail=[error.pointer]) from None
    return json_response({"item": item})


def open_result(context: ControlContext, request: Request) -> Response:
    session_id, operation_id = _key(request)
    _session(context, session_id)
    found = operations(context).get((session_id, operation_id))
    try:
        sealed = handover.unb64u(request.data["sealed"], "/sealed")
        result = handover.open_result(context.boot_key, found.executor, operation_id, session_id, sealed)
        named = handover.downward_of(found.executor, result)
    except handover.Stale:
        return json_response({"state": "stale", "boot_key": context.boot_key.public_text})
    except handover.Invalid as error:
        raise HttpError("request_invalid", detail=[error.pointer]) from None
    if named is None:
        return json_response({"state": "opened", "type": found.executor.op_type, "result": result})
    kind, described = named
    found.downward = handover.Downward(kind, described, operation_id, session_id)
    if kind == "result":
        return json_response({"state": "large", "type": found.executor.op_type})
    return json_response({"state": "archive", "type": found.executor.op_type, "result": result})


def _expected_length(downward: handover.Downward) -> int:
    return downward.size + downward.parts * (handover.FRAME_BYTES + handover.PART_OVERHEAD)


def transfer(context: ControlContext, request: Request) -> Response:
    session_id, operation_id = _key(request)
    session = _session(context, session_id)
    found = operations(context).get((session_id, operation_id))
    downward = found.downward
    if downward is None:
        raise HttpError("state_conflict")
    stream = request.stream
    assert stream is not None
    if stream.remaining != _expected_length(downward):
        raise HttpError("request_invalid", detail=["/body"])
    try:
        key = downward.open_key(context.boot_key, handover.unb64u(request.headers.get(KEY_HEADER), "/key"))
    except handover.Stale:
        return json_response({"state": "stale", "boot_key": context.boot_key.public_text})
    except handover.Invalid as error:
        raise HttpError("request_invalid", detail=[error.pointer]) from None
    if downward.header["kind"] == "result":
        return _large_result(found, key, stream)
    return _import(context, request, session, found, key)


def _large_result(found: Operation, key: bytes, stream: Any) -> Response:
    downward = found.downward
    assert downward is not None
    sink = io.BytesIO()
    try:
        downward.receive(key, stream, sink)
        body = handover.parse(sink.getvalue(), "/body")
    except handover.Invalid as error:
        raise HttpError("request_invalid", detail=[error.pointer]) from None
    if not isinstance(body, dict) or set(body) != {"result", "type"} or body["type"] != found.executor.op_type:
        raise HttpError("request_invalid", detail=["/body"])
    found.downward = None
    return json_response({"state": "opened", "type": body["type"], "result": body["result"]})


def _import(context: ControlContext, request: Request, session: Session, found: Operation, key: bytes) -> Response:
    downward = found.downward
    assert downward is not None
    replace = request.query["replace"] == "true"
    changes = request.query.get("changes") == "true"
    if changes and not replace:
        raise HttpError("request_invalid", detail=["/changes"])
    stage = files.make_stage(session)
    try:
        with tempfile.TemporaryFile(dir=stage) as sink:
            stream = request.stream
            assert stream is not None
            try:
                downward.receive(key, stream, sink)
            except handover.Invalid as error:
                raise HttpError("request_invalid", detail=[error.pointer]) from None
            sink.seek(0)
            guarded = capture.capture(context)
            try:
                if changes:
                    done = files.import_changes(
                        session, request.query["dir"], sink, guard=guarded.change_guard(session)
                    )
                else:
                    done = files.import_tar(
                        session, request.query["dir"], sink, replace=replace, guard=guarded.import_guard(session)
                    )
            except files.FilesError as error:
                raise HttpError(error.code) from None
    finally:
        files.remove_stage(stage)
    found.downward = None
    return json_response({"state": "imported", **done})


# -- the export ----------------------------------------------------------------------------------------------------


GIT_MODES = frozenset({files.MODE_FILE, files.MODE_EXEC})
"""The only modes a line of the listing names (HOT-62)."""


def listing(archive: Any, object_format: str, manifest: dict[str, Any]) -> bytes:
    """The workspace listing of an export archive: ``path NUL blob NUL mode LF`` per file, sorted by path, with the git
    blob SHA of ``object_format`` (``sha1`` or ``sha256``) and the mode of ``manifest``, the one ``files.export_tar``
    built and holds. The first member is the manifest and is skipped by its place, as the runner's ``read_export``
    does; every later member is a file whatever its name - a session's own ``.agent-export-manifest.json`` included -
    and a mode outside ``GIT_MODES`` (or a member the manifest does not name) is ``Invalid``, never a line."""
    modes = {str(entry["path"]): entry["mode"] for entry in manifest["files"]}
    lines: list[bytes] = []
    with tarfile.open(fileobj=archive, mode="r|") as tar:
        first = True
        for member in tar:
            if first:  # the export's own manifest, which `manifest` already is
                first = False
                continue
            reader = tar.extractfile(member)
            assert reader is not None  # the export writes regular members only
            mode = modes.get(member.name)
            if mode not in GIT_MODES:
                raise handover.Invalid("/export")
            blob = hashlib.sha256() if object_format == "sha256" else hashlib.sha1(usedforsecurity=False)
            blob.update(f"blob {member.size}\0".encode("ascii"))
            while chunk := reader.read(files.CHUNK):
                blob.update(chunk)
            lines.append(f"{member.name}\0{blob.hexdigest()}\0{mode}\n".encode())
    return b"".join(sorted(lines))


@dataclass
class Sealed:
    """The answer body of an export: the framed parts of the plaintext file, read from the stage, which is removed
    when the body ends or is closed."""

    upward: handover.Upward
    path: str
    stage: str

    def __iter__(self) -> Iterator[bytes]:
        try:
            with open(self.path, "rb") as source:
                yield from self.upward.frames(source)
        finally:
            self.close()

    def close(self) -> None:
        files.remove_stage(self.stage)


def export(context: ControlContext, request: Request) -> Response:
    session_id, operation_id = _key(request)
    session = _session(context, session_id)
    found = operations(context).get((session_id, operation_id))
    data = request.data
    kind = data["kind"]
    if handover.UP_KINDS[kind] != found.executor.op_type:
        raise HttpError("request_invalid", detail=["/kind"])
    if (kind == "workspace_listing") != ("object_format" in data):
        raise HttpError("request_invalid", detail=["/object_format"])
    try:
        exported = files.export_tar(session, data["dir"], data.get("paths"))
    except files.FilesError as error:
        raise HttpError(error.code) from None
    stage = files.make_stage(session)
    try:
        plain = os.path.join(stage, "plain")
        whole = hashlib.sha256()
        with open(plain, "w+b") as out:
            if kind == "commit_snapshot":
                for chunk in exported.stream:
                    out.write(chunk)
            else:
                with tempfile.TemporaryFile(dir=stage) as archive:
                    for chunk in exported.stream:
                        archive.write(chunk)
                    archive.seek(0)
                    out.write(listing(archive, str(data["object_format"]), exported.manifest))
            out.seek(0)
            while chunk := out.read(files.CHUNK):
                whole.update(chunk)
            size = out.tell()
        if size == 0:  # a listing of no file: the shared transfer format carries at least one byte
            raise HttpError("request_invalid", detail=["/dir"])
        sha256 = handover.b64u(whole.digest())
        upward = handover.Upward(
            found.executor, kind, operation_id=operation_id, session_id=session_id, size=size, sha256=sha256
        )
    except handover.TooLarge:
        files.remove_stage(stage)
        raise HttpError("size_exceeded") from None
    except BaseException:
        files.remove_stage(stage)
        raise
    found.envelope = upward.envelope
    manifest = exported.manifest
    headers = {
        "X-Export-Files": str(len(manifest["files"])),
        "X-Export-Bytes": str(sum(int(entry["size"]) for entry in manifest["files"])),
    }
    return Response(body=Sealed(upward, plain, stage), content_type=PARTS_TYPE, headers=headers)


PATH = "/v1/sessions/{id}/handover/{operation_id}"
PARAMS = {"id": "common.json#/$defs/uuid", "operation_id": "common.json#/$defs/uuid"}
ROUTES = [
    Route("PUT", PATH, put_executor, request_schema="guest/session-handover.request.json", path_params=PARAMS),
    Route(
        "POST",
        PATH + "/export",
        export,
        request_schema="guest/session-handover-export.request.json",
        path_params=PARAMS,
        max_body=files.MAX_EXPORT_REQUEST,
    ),
    Route(
        "POST",
        PATH + "/params",
        seal_params,
        request_schema="guest/session-handover-params.request.json",
        path_params=PARAMS,
        max_body=handover.RELAY_BYTES,
    ),
    Route(
        "POST",
        PATH + "/result",
        open_result,
        request_schema="guest/session-handover-result.request.json",
        path_params=PARAMS,
        max_body=2 * handover.RELAY_BYTES,
    ),
    Route(
        "POST",
        PATH + "/transfer",
        transfer,
        request_schema="guest/session-handover-transfer.request.json",
        body="raw",
        max_body=MAX_TRANSFER_BODY,
        path_params=PARAMS,
    ),
]
