"""The main orchestrator's routes, ops and socket (05-runner.md section 17; the logic is ``orchestrator.py``).

* ``POST /v1/sessions/{id}/orchestrator/keys`` - ``{pairing_id, pub, pop, fp}``; ``not_found`` for an unknown or ended
  session, ``state_conflict`` (not a running main session, another orchestrator, the handover already given),
  ``unavailable`` (the tool failed)
* ``POST /v1/sessions/{id}/orchestrator/handover`` - ``{}``; the claim runs in the background (``state_conflict`` for
  another pairing, no keys, or another handover)
* ``POST /v1/sessions/{id}/orchestrator/end`` - ``{}``; ends the orchestrator of the session when it is still that
  pairing (revoked at the hub, or the session ended while suspended); otherwise nothing changes
* ``POST /v1/sessions/{id}/orchestrator/export`` - ``{pairing_id, files}`` of the claimed orchestrator
  (``state_conflict`` otherwise, ``unavailable`` when its state cannot be read); ADR-320 section 4
* ``POST /v1/sessions/{id}/orchestrator/import`` - ``{}``; the state exported from the session's previous VM
  (``not_found`` unknown or ended session, ``state_conflict`` not a running main session or another orchestrator,
  ``request_invalid`` a path outside the state directory, ``unavailable`` the tool failed)
* ``POST /v1/sessions/{id}/orchestrator/telegram`` - ``{event_id, scope_seq, session_id}`` of the prompt the claimed
  orchestrator's tool signed from the Telegram text with the ID ``prompt_id`` (``not_found`` another session,
  ``state_conflict`` not claimed or not running or the tool found no hosted orchestrator of the session's task,
  ``request_invalid`` a text the tool refuses, ``id_conflict`` a prompt with that ID was sent before, ``unavailable``
  the tool failed: an unknown outcome; the tool's code as ``detail.cause``)
* ``POST /v1/sessions/{id}/orchestrator/telegram/voice`` (ADR-835) - as ``.../telegram`` for a voice message
  ``{audio, prompt_id}`` (b64u, at most ``VOICE_MAX_BODY``) the guest transcribes first; audio that is no canonical
  base64url ``request_invalid`` (``/audio``; the alphabet by the schema, the rest by ``canonical_b64u``), no
  transcript from this audio ``request_invalid`` with the cause ``untranscribable`` or ``voice_too_long`` (nothing
  was sent), a failed call of the transcription ``unavailable`` (503) with the cause ``transcriber_unavailable``
  (nothing sent, nothing kept), a hand-over of the same ``prompt_id`` that still runs ``state_conflict`` with the
  cause ``voice_in_progress``, a transcription of another voice message that still runs (one at a time)
  ``state_conflict`` with the cause ``transcriber_busy``
* ``POST /v1/sessions/{id}/orchestrator/telegram/file`` (ADR-908) - as ``.../telegram`` for a picture or a file
  ``{data, name, type, caption, album, prompt_id}`` (``data`` b64u, a body of at most ``FILE_MAX_BODY``); data that is
  no canonical base64url ``request_invalid`` (``/data``)
* ``POST /v1/relay/{id}/answer`` - ``{}``; answers a ``relay`` pending call only (``not_found`` for any other ID or
  kind, ``state_conflict`` for a second, different answer); bodies up to ``RELAY_ANSWER_MAX_BODY`` (the hub's answer
  of at most 8 MiB as b64u)
* op ``orchestrator.mcp {session_id} -> {socket}`` on ``api.sock`` - for the API process's ``/mcp-orchestrator``
* op ``orchestrator.tools_listed {session_id, token_sha256} -> {}`` on ``api.sock`` - the session's agent listed the
  orchestrator's tools with that token (``Orchestrator.tools_listed``)
* ``orch.sock`` (``root:<ORCH_GROUP> 0660``, bound at the start of the control process): JSON lines like ``api.sock``
  with the op ``relay {method, target, headers, body} -> {status, headers, body}`` and the ops of a WebSocket the tool
  opens at the hub through the relay (05-runner.md section 17.2a, ADR-5546): ``stream.open {target, headers} ->
  {status, stream?}``, ``stream.send {stream, messages, end?} -> {}`` and ``stream.recv {stream, wait} -> {messages,
  end}``
* ``POST /v1/relay/{id}/stream/down`` - ``{}``; the hub's messages of the stream the pending call ``id`` opened, and
  the runner's end of it; ``POST /v1/relay/{id}/stream/up`` - ``{messages, end}``, the tool's messages (a long poll of
  at most 25 s); both ``not_found`` for a stream that is unknown or ended
* ``SESSION_EVENTS["agent_ended"]``: the orchestrator ends with its session's agent run when the session is stopped or
  failed (``Orchestrator.ended``)
"""

from __future__ import annotations

import contextlib
import os
import threading
from typing import Any

from agent_guest import orchestrator, relaystream
from agent_guest.apisock import ApiSockServer
from agent_guest.control import POLL_SECONDS, ControlContext, bind_unix
from agent_guest.orchestrator import OrchestratorError
from agent_guest.routing import HttpError, Request, Response, Route, json_response
from agent_guest.state import StateError

UUID = {"id": "common.json#/$defs/uuid"}
RELAY_ANSWER_MAX_BODY = 12 * 1024 * 1024
RELAY_STREAM_MAX_BODY = 6 * 1024 * 1024
"""A batch of a relayed WebSocket: ``relaystream.MAX_BATCH`` messages of ``relaystream.MAX_MESSAGE_CHARS`` with their
frame (5.4 MiB)."""
IMPORT_MAX_BODY = 2 * 1024 * 1024
"""An imported state of at most 1 MiB as b64u with its frame (``orchestrator.STATE_MAX_BYTES``)."""
VOICE_MAX_BODY = 28 * 1024 * 1024
"""A voice message of at most ``transcribe.MAX_AUDIO_BYTES`` (20 MiB) as b64u (27962027 characters) with its frame."""
FILE_MAX_BODY = VOICE_MAX_BODY
"""A Telegram picture or file of at most 20 MiB as b64u with its name, type, caption and album (ADR-908): the frame
around the bytes - the longest name and caption escaped as JSON, at most about 50 KiB - lies well within the room
``VOICE_MAX_BODY`` leaves above 27962027 characters (a test holds it)."""


def keys(context: ControlContext, request: Request) -> Response:
    try:
        result = orchestrator.orchestrator(context).keys(request.params["id"], request.data)
    except OrchestratorError as error:
        raise HttpError(error.code) from None
    return json_response(result)


def handover(context: ControlContext, request: Request) -> Response:
    try:
        orchestrator.orchestrator(context).handover(request.params["id"], request.data)
    except OrchestratorError as error:
        raise HttpError(error.code) from None
    return json_response({})


def end(context: ControlContext, request: Request) -> Response:
    orchestrator.orchestrator(context).end_pairing(request.params["id"], request.data["pairing_id"])
    return json_response({})


def export(context: ControlContext, request: Request) -> Response:
    try:
        result = orchestrator.orchestrator(context).export(request.params["id"])
    except OrchestratorError as error:
        raise HttpError(error.code) from None
    return json_response(result)


def import_state(context: ControlContext, request: Request) -> Response:
    try:
        orchestrator.orchestrator(context).import_state(request.params["id"], request.data)
    except OrchestratorError as error:
        raise HttpError(error.code) from None
    return json_response({})


def telegram(context: ControlContext, request: Request) -> Response:
    try:
        result = orchestrator.orchestrator(context).telegram(
            request.params["id"], request.data["text"], request.data["prompt_id"]
        )
    except OrchestratorError as error:
        raise HttpError(error.code, cause=error.cause) from None
    return json_response(result)


LAST_OF_TWO = frozenset("AQgw")
"""The last character of a base64url text of length 2 mod 4 (one byte) whose 4 unused bits are 0."""
LAST_OF_THREE = frozenset("AEIMQUYcgkosw048")
"""The last character of a base64url text of length 3 mod 4 (two bytes) whose 2 unused bits are 0."""


def canonical_b64u(text: str) -> bool:
    """Whether ``text``, which the schema holds to the base64url alphabet, is canonical base64url without padding: a
    length base64url can have and no unused bits set in its last character (04-crypto.md section 1). The route checks
    it, not the schema: ``common.json#/$defs/b64u`` repeats a group of four characters, and Python's regex engine keeps
    state per pass of that group - about 780 MB more for the largest audio in a control process of 2 GiB."""
    rest = len(text) % 4
    if rest == 1:
        return False
    if rest == 2:
        return text[-1] in LAST_OF_TWO
    return rest == 0 or text[-1] in LAST_OF_THREE


def telegram_voice(context: ControlContext, request: Request) -> Response:
    text = request.data["audio"]
    if not canonical_b64u(text):  # so the decoding never fails, and one audio has one text
        raise HttpError("request_invalid", detail=["/audio"])
    audio = orchestrator.b64u_decode(text)
    try:
        result = orchestrator.orchestrator(context).telegram_voice(
            request.params["id"], audio, request.data["prompt_id"]
        )
    except OrchestratorError as error:
        raise HttpError(error.code, cause=error.cause) from None
    return json_response(result)


def telegram_file(context: ControlContext, request: Request) -> Response:
    text = request.data["data"]
    if not canonical_b64u(text):  # as for a voice message: the decoding never fails, and one file has one text
        raise HttpError("request_invalid", detail=["/data"])
    data = orchestrator.b64u_decode(text)
    try:
        result = orchestrator.orchestrator(context).telegram_file(
            request.params["id"], data, request.data, request.data["prompt_id"]
        )
    except OrchestratorError as error:
        raise HttpError(error.code, cause=error.cause) from None
    return json_response(result)


def relay_answer(context: ControlContext, request: Request) -> Response:
    pending_id = request.params["id"]
    with context.journal.transaction() as db:
        row = db.execute("SELECT kind FROM pending WHERE id = ?", (pending_id,)).fetchone()
    if row is None or row[0] != "relay":
        raise HttpError("not_found")
    try:
        context.pending.answer(pending_id, request.data)
    except StateError as error:
        raise HttpError(error.code) from None
    return json_response({})


def relay_stream_down(context: ControlContext, request: Request) -> Response:
    streams = orchestrator.orchestrator(context).streams
    try:
        streams.down(request.params["id"], request.data["messages"], request.data.get("end"))
    except relaystream.StreamError as error:
        raise HttpError(error.code) from None
    return json_response({})


def relay_stream_up(context: ControlContext, request: Request) -> Response:
    streams = orchestrator.orchestrator(context).streams
    try:
        return json_response(streams.up(request.params["id"], float(request.data["wait"])))
    except relaystream.StreamError as error:
        raise HttpError(error.code) from None


def mcp(context: ControlContext, args: dict[str, Any]) -> dict[str, Any]:
    session_id = args.get("session_id")
    if set(args) != {"session_id"} or not isinstance(session_id, str):
        raise StateError("request_invalid")
    try:
        return {"socket": orchestrator.orchestrator(context).mcp_socket(session_id)}
    except OrchestratorError:
        raise StateError("not_found") from None


def tools_listed(context: ControlContext, args: dict[str, Any]) -> dict[str, Any]:
    session_id, token = args.get("session_id"), args.get("token_sha256")
    if set(args) != {"session_id", "token_sha256"} or not isinstance(session_id, str) or not isinstance(token, str):
        raise StateError("request_invalid")
    orchestrator.orchestrator(context).tools_listed(session_id, token)
    return {}


def relay(context: ControlContext, args: dict[str, Any]) -> dict[str, Any]:
    return orchestrator.orchestrator(context).relay(args)


def stream_open(context: ControlContext, args: dict[str, Any]) -> dict[str, Any]:
    return orchestrator.orchestrator(context).stream_open(args)


def stream_send(context: ControlContext, args: dict[str, Any]) -> dict[str, Any]:
    return orchestrator.orchestrator(context).stream_send(args)


def stream_recv(context: ControlContext, args: dict[str, Any]) -> dict[str, Any]:
    return orchestrator.orchestrator(context).stream_recv(args)


def ended(context: ControlContext, session_id: str) -> None:
    orchestrator.orchestrator(context).ended(session_id)


def startup(context: ControlContext) -> None:
    """Serve ``orch.sock``, start the stop of every transcription unit a former control process left in the background
    (``Orchestrator.stop_transcriptions``), then end an orchestrator whose session no longer runs."""
    config = context.config
    server = bind_unix(config.orch_socket, config.orch_group, lambda path: ApiSockServer(path, OPS, context))
    thread = threading.Thread(target=lambda: server.serve_forever(POLL_SECONDS), name="agent-guest-orch", daemon=True)
    thread.start()

    def close() -> None:
        server.shutdown()
        server.server_close()
        thread.join(5)
        with contextlib.suppress(FileNotFoundError):
            os.unlink(config.orch_socket)  # bind_unix made it a socket; nobody else writes /run/agent-guest

    context.on_close(close)
    found = orchestrator.orchestrator(context)
    found.spawn(found.stop_transcriptions)  # first: the check below may take time, the leftovers should not wait for it
    found.check()


OPS = {"relay": relay, "stream.open": stream_open, "stream.send": stream_send, "stream.recv": stream_recv}
ROUTES = [
    Route(
        "POST",
        "/v1/sessions/{id}/orchestrator/keys",
        keys,
        request_schema="guest/orchestrator-keys.request.json",
        path_params=UUID,
    ),
    Route(
        "POST",
        "/v1/sessions/{id}/orchestrator/handover",
        handover,
        request_schema="guest/orchestrator-handover.request.json",
        path_params=UUID,
    ),
    Route(
        "POST",
        "/v1/sessions/{id}/orchestrator/end",
        end,
        request_schema="guest/orchestrator-end.request.json",
        path_params=UUID,
    ),
    Route(
        "POST",
        "/v1/sessions/{id}/orchestrator/export",
        export,
        request_schema="guest/orchestrator-export.request.json",
        path_params=UUID,
    ),
    Route(
        "POST",
        "/v1/sessions/{id}/orchestrator/import",
        import_state,
        request_schema="guest/orchestrator-import.request.json",
        path_params=UUID,
        max_body=IMPORT_MAX_BODY,
    ),
    Route(
        "POST",
        "/v1/sessions/{id}/orchestrator/telegram",
        telegram,
        request_schema="guest/orchestrator-telegram.request.json",
        path_params=UUID,
    ),
    Route(
        "POST",
        "/v1/sessions/{id}/orchestrator/telegram/voice",
        telegram_voice,
        request_schema="guest/orchestrator-telegram-voice.request.json",
        path_params=UUID,
        max_body=VOICE_MAX_BODY,
    ),
    Route(
        "POST",
        "/v1/sessions/{id}/orchestrator/telegram/file",
        telegram_file,
        request_schema="guest/orchestrator-telegram-file.request.json",
        path_params=UUID,
        max_body=FILE_MAX_BODY,
    ),
    Route(
        "POST",
        "/v1/relay/{id}/answer",
        relay_answer,
        request_schema="guest/relay-answer.request.json",
        path_params=UUID,
        max_body=RELAY_ANSWER_MAX_BODY,
    ),
    Route(
        "POST",
        "/v1/relay/{id}/stream/down",
        relay_stream_down,
        request_schema="guest/relay-stream-down.request.json",
        path_params=UUID,
        max_body=RELAY_STREAM_MAX_BODY,
    ),
    Route(
        "POST",
        "/v1/relay/{id}/stream/up",
        relay_stream_up,
        request_schema="guest/relay-stream-up.request.json",
        path_params=UUID,
    ),
]
API_OPS = {"orchestrator.mcp": mcp, "orchestrator.tools_listed": tools_listed}
STARTUP = startup
SESSION_EVENTS = {"agent_ended": ended}
