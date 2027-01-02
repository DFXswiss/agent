"""HTTP/1.1 client of the guest control protocol (docs/platform/spec/03-api.md section 7, 05-runner.md section 3.2).

Transport: the Unix socket `<lima instance dir>/sock/agent-guest.sock` that Lima forwards from the guest's
`/run/agent-guest/control.sock` (golden template). Only the host connects. Every request carries
`Authorization: Bearer <control token>`; bodies are JSON except the tar streams of the file endpoints.

| Method | Endpoint |
|---|---|
| `health()` | `GET /v1/health` -> `Health` |
| `assign(vm_id, org_id, wg_id)` | `POST /v1/assign` |
| `create_session(request)` | `POST /v1/sessions` (request of the session start, RUN-04; `restore`: longer timeout) |
| `put_credential(session_id, credential)` | `PUT /v1/sessions/{id}/credential` |
| `register_prompt(session_id, prompt_id, text, speaker?)` | `POST /v1/sessions/{id}/prompts` (sender line, ADR-083) |
| `control(session_id, action)` | `POST /v1/sessions/{id}/control` |
| `import_files(session_id, dir, data, replace=)` | `POST /v1/sessions/{id}/files/import` (tar body) |
| `export_files(session_id, dir, write, paths=, known=)` | `POST /v1/sessions/{id}/files/export` (tar chunks) |
| `export_context(session_id, write, ...)` | `POST /v1/sessions/{id}/context/export` (tar chunks to `write`, KOR-33) |
| `stage_context(session_id, data, size)` | `POST /v1/contexts/{id}/stage` (tar body, KOR-33) |
| `ping(session_id, ping)` | `POST /v1/sessions/{id}/pings` |
| `journal(after, limit=, wait=)` | `GET /v1/journal` (long poll) -> `JournalPage` |
| `ack(through)` | `POST /v1/journal/ack` |
| `answer_pending(pending_id, answer)` | `POST /v1/pending/{id}/answer` |
| `monitor_check(session_id, path)` | `POST /v1/sessions/{id}/monitor/check` (a check's file, ADR-940) |
| `monitor_run(session_id, request, timeout_s)` | `POST /v1/sessions/{id}/monitor/run` (a monitor's run, ADR-940) |
| `handover_executor(session_id, operation_id, request)` | `PUT /v1/sessions/{id}/handover/{operation_id}` (ADR-538) |
| `handover_params(session_id, operation_id, params)` | `POST /v1/sessions/{id}/handover/{operation_id}/params` |
| `handover_result(session_id, operation_id, sealed)` | `POST /v1/sessions/{id}/handover/{operation_id}/result` |
| `orchestrator_keys(session_id, request)` | `POST /v1/sessions/{id}/orchestrator/keys` (05-runner.md section 17.3) |
| `orchestrator_handover(session_id, request)` | `POST /v1/sessions/{id}/orchestrator/handover` |
| `orchestrator_export(session_id)` | `POST /v1/sessions/{id}/orchestrator/export` (ADR-320 section 4) |
| `orchestrator_import(session_id, state)` | `POST /v1/sessions/{id}/orchestrator/import` |
| `orchestrator_telegram(session_id, text, prompt_id)` | `POST /v1/sessions/{id}/orchestrator/telegram` (Telegram) |
| `orchestrator_telegram_voice(session_id, audio, prompt_id)` | `POST /v1/sessions/{id}/orchestrator/telegram/voice` |
| `orchestrator_telegram_file(session_id, data, ...)` | `POST /v1/sessions/{id}/orchestrator/telegram/file` |
| `answer_relay(pending_id, answer)` | `POST /v1/relay/{id}/answer` (the hub's answer to a `hub.relay` record) |
| `relay_stream_down(pending_id, messages, end=)` | `POST /v1/relay/{id}/stream/down` (a relayed WebSocket) |
| `relay_stream_up(pending_id, wait)` | `POST /v1/relay/{id}/stream/up` (long poll) |
| `metrics()` | `GET /v1/metrics` |
| `profile(request)` | `POST /v1/profile` (a py-spy profile of the control or API process, 05-runner.md section 5.6) |

The tar answers go chunk by chunk to an awaitable `write`: the caller writes them outside the event loop's thread
(`bulkio.FileSink`, HOT-49), never with a blocking call in it. A streamed body goes out piece by piece in the turns
all transfers share (`bulkio.in_turn`), so no number of transfers holds up the calls of the sessions.

A client is made per call (`async with await env.client(vm) as client:`); every client of one socket uses the
socket's shared transport (`httpshare.guest_transport`, HOT-63), so a call builds no TLS context and no connection
pool. A transport handed in (tests) is used instead.

Failures raise the classes of `guestlink.errors`. Path segments (session and pending IDs) are checked before they
are put into a URL. The token is only ever sent in the header, never logged and never part of an error.
"""

from __future__ import annotations

import asyncio
import base64
import json
import re
from collections.abc import AsyncIterable, Awaitable, Callable, Mapping, Sequence
from dataclasses import dataclass
from types import TracebackType
from typing import Any

import httpx

from agent_guest import profiler
from agent_runner.bulkio import in_turn
from agent_runner.guestlink.errors import GuestProtocolError, GuestRefused, GuestUnauthorized, GuestUnreachable
from agent_runner.httpshare import AsyncClient, guest_transport

DEFAULT_TIMEOUT_S = 10.0
# Long poll: the guest waits at most 25 s (03-api.md section 7.1); the read limit adds a margin for the answer.
JOURNAL_WAIT_MAX_S = 25
JOURNAL_MARGIN_S = 10.0
DEFAULT_JOURNAL_LIMIT = 200
FILES_TIMEOUT_S = 600.0
CONTEXT_TIMEOUT_S = 3600.0
"""Read and write limit of a context export or stage (archives of several GiB through the forwarded socket)."""
RESTORE_CREATE_TIMEOUT_S = 300.0
"""Limit of a `POST /v1/sessions` with `restore`: the guest renames the staged tree and hands every entry to the
session user (the rewriting happened at the stage, KOR-33 review no. 9), which takes longer than a plain create for a
workspace of many files."""
ORCHESTRATOR_TIMEOUT_S = 60.0
"""Limit of the orchestrator keys call (the guest runs the agent tool, which draws the keys) and of a relay answer
(up to 8 MiB of the hub's answer, b64u)."""
TELEGRAM_MARGIN_S = 10.0
"""What the read limit of a Telegram text adds to the guest's run of the agent tool: the guest's answer."""
TELEGRAM_TIMEOUT_S = 120.0 + TELEGRAM_MARGIN_S
"""Read limit of a Telegram text handed to the hosted orchestrator: the guest runs the agent tool for up to 120 s
(`agent_guest.orchestrator.TOOL_TIMEOUT_SECONDS`, which the runner cannot import; a test keeps the two equal), whose
hub requests go through the relay, then answers (`TELEGRAM_MARGIN_S`). Another job than `ORCHESTRATOR_TIMEOUT_S` (the
keys call and a relay answer of up to 8 MiB): this one must outlast the whole tool run and its answer."""
TRANSCRIBE_TIMEOUT_S = 420.0
"""The guest's bound of one transcription (`agent_guest.transcribe.TIMEOUT_SECONDS`; a test keeps the two equal)."""
TRANSCRIBE_GRACE_S = 30.0
"""How much longer than its bound the guest waits for the transcription's unit to end and answer
(`agent_guest.transcribe.GRACE_SECONDS`; a test keeps the two equal)."""
VOICE_TIMEOUT_S = TRANSCRIBE_TIMEOUT_S + TRANSCRIBE_GRACE_S + TELEGRAM_TIMEOUT_S
"""Read limit of a Telegram voice message handed to the hosted orchestrator (ADR-835): the guest's worst case - the
transcription with its grace (`TRANSCRIBE_TIMEOUT_S` and `TRANSCRIBE_GRACE_S`; the guest's stops of the units a former
transcription left and of its own unit count to that bound), then the agent tool's run as for a text - and the margin
of its answer (both in `TELEGRAM_TIMEOUT_S`), so the runner never gives up on a guest that is still within its own
bounds."""
FILE_TOOL_TIMEOUT_S = 600.0
"""The guest's bound of the agent tool's run for a Telegram picture or file (`agent_guest.orchestrator.
FILE_TOOL_TIMEOUT_SECONDS`, which the runner cannot import; a test keeps the two equal): the tool seals the file and
uploads it in up to 20 chunks of 1 MiB and the commit through the relay before it sends the prompt (ADR-908)."""
FILE_TIMEOUT_S = FILE_TOOL_TIMEOUT_S + TELEGRAM_MARGIN_S
"""Read limit of a Telegram picture or file handed to the hosted orchestrator (ADR-908): the tool's run and the margin
of the guest's answer, as `TELEGRAM_TIMEOUT_S` for a text."""
PROFILE_MARGIN_S = profiler.GRACE_SECONDS + 30.0
"""Read limit of a profile beyond its duration: py-spy's grace (`profiler.GRACE_SECONDS`) and 30 s for packing and
sending up to 64 MiB compressed."""
MONITOR_MARGIN_S = 20.0
"""What the read limit of a monitor's run adds to its time limit: the guest's start of the run's unit, its stop of a
run past the limit and its answer (ADR-940 section 3)."""
BASE_URL = "http://agent-guest"
HEALTH_STATES = frozenset({"unassigned", "assigned", "broken"})
CONTROL_ACTIONS = frozenset({"interrupt", "stop", "suspend", "end_turn", "purge"})
_SEGMENT_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_-]{0,127}$")


FOLDER_KEY_HEADER = "X-Folder-Key"
"""The header of a context stage and of a context export that names the session's folder key
(`agent_guest.fscrypt.KEY_HEADER`)."""


@dataclass(frozen=True)
class SessionState:
    session_id: str
    state: str


@dataclass(frozen=True)
class Health:
    """`GET /v1/health` (guest/health.response.json)."""

    state: str
    guest_version: str
    claude_version: str
    landlock_abi: int
    boot_id: str
    org_id: str | None
    wg_id: str | None
    sessions: tuple[SessionState, ...]

    @classmethod
    def parse(cls, data: Mapping[str, Any]) -> Health:
        state, sessions = data.get("state"), data.get("sessions")
        strings = [data.get(key) for key in ("guest_version", "claude_version", "boot_id")]
        optional = [data.get(key) for key in ("org_id", "wg_id")]
        abi = data.get("landlock_abi")
        if (
            state not in HEALTH_STATES
            or not all(isinstance(value, str) for value in strings)
            or not all(value is None or isinstance(value, str) for value in optional)
            or type(abi) is not int
            or not isinstance(sessions, list)
        ):
            raise GuestProtocolError("health")
        parsed = []
        for item in sessions:
            if not isinstance(item, dict) or not all(isinstance(item.get(k), str) for k in ("session_id", "state")):
                raise GuestProtocolError("health")
            parsed.append(SessionState(session_id=item["session_id"], state=item["state"]))
        return cls(
            state=str(state),
            guest_version=str(strings[0]),
            claude_version=str(strings[1]),
            boot_id=str(strings[2]),
            landlock_abi=abi,
            org_id=optional[0],
            wg_id=optional[1],
            sessions=tuple(parsed),
        )


@dataclass(frozen=True)
class JournalRecord:
    """One journal record (03-api.md section 7.2); `body` is the kind's JSON object."""

    seq: int
    ts: str
    session_id: str | None
    kind: str
    body: Mapping[str, Any]


@dataclass(frozen=True)
class JournalPage:
    records: tuple[JournalRecord, ...]
    head: int


def _record(item: object) -> JournalRecord:
    if not isinstance(item, dict):
        raise GuestProtocolError("journal")
    seq, ts, session, kind, body = (item.get(k) for k in ("seq", "ts", "session_id", "kind", "body"))
    if (
        type(seq) is not int
        or not isinstance(ts, str)
        or not (session is None or isinstance(session, str))
        or not isinstance(kind, str)
        or not isinstance(body, dict)
    ):
        raise GuestProtocolError("journal")
    return JournalRecord(seq=seq, ts=ts, session_id=session, kind=kind, body=body)


def _segment(value: str, operation: str) -> str:
    if not _SEGMENT_RE.fullmatch(value):
        raise GuestProtocolError(operation)
    return value


class GuestClient:
    """Control calls to one guest; use as `async with GuestClient(path, token) as guest:` or call `aclose()`."""

    def __init__(
        self,
        socket_path: str,
        token: str,
        *,
        timeout: float = DEFAULT_TIMEOUT_S,
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        self.socket_path = socket_path
        # The socket's shared transport (HOT-63, `httpshare`): a client per call builds no TLS context and no
        # connection pool. No environment: no proxy transport (with a TLS context of its own) for a Unix socket.
        self._client = AsyncClient(
            transport=transport if transport is not None else guest_transport(socket_path),
            base_url=BASE_URL,
            headers={"Authorization": f"Bearer {token}"},
            timeout=timeout,
            trust_env=False,
        )

    async def __aenter__(self) -> GuestClient:
        return self

    async def __aexit__(
        self, kind: type[BaseException] | None, exc: BaseException | None, traceback: TracebackType | None
    ) -> None:
        await self.aclose()

    async def aclose(self) -> None:
        await self._client.aclose()

    # -- transport ---------------------------------------------------------------------------------------------

    @staticmethod
    async def _check(operation: str, response: httpx.Response) -> None:
        if response.status_code < 400:
            return
        if response.status_code == 401:
            raise GuestUnauthorized(operation)
        await response.aread()
        try:
            body = response.json()
        except ValueError:
            body = None
        if not isinstance(body, dict):
            raise GuestRefused(operation, response.status_code, None)
        detail = body.get("detail")
        pointers = detail.get("pointers") if isinstance(detail, dict) else None
        cause = detail.get("cause") if isinstance(detail, dict) else None
        raise GuestRefused(operation, response.status_code, body.get("error"), pointers, cause)

    async def _request(self, operation: str, method: str, path: str, **kwargs: Any) -> httpx.Response:
        try:
            response = await self._client.request(method, path, **kwargs)
        except httpx.TransportError:
            raise GuestUnreachable(operation) from None
        await self._check(operation, response)
        return response

    async def _json(self, operation: str, method: str, path: str, **kwargs: Any) -> dict[str, Any]:
        response = await self._request(operation, method, path, **kwargs)
        try:
            value = response.json()
        except ValueError:
            raise GuestProtocolError(operation) from None
        if not isinstance(value, dict):
            raise GuestProtocolError(operation)
        return value

    # -- endpoints ---------------------------------------------------------------------------------------------

    async def health(self, *, timeout: float | None = None) -> Health:
        extra = {} if timeout is None else {"timeout": timeout}
        return Health.parse(await self._json("health", "GET", "/v1/health", **extra))

    async def assign(self, vm_id: str, org_id: str, wg_id: str, *, timeout: float | None = None) -> None:
        extra = {} if timeout is None else {"timeout": timeout}
        body = {"vm_id": vm_id, "org_id": org_id, "wg_id": wg_id}
        await self._json("assign", "POST", "/v1/assign", json=body, **extra)

    async def hub_link(self, code: str, hub: str, expires_at: str, *, timeout: float | None = None) -> None:
        """`POST /v1/hub-link` (guest/hub-link.request.json, ML-06 second part): the hub's single-use code of the
        session VM's own link; the guest answers at once and signs in at the hub in the background."""
        extra = {} if timeout is None else {"timeout": timeout}
        body = {"code": code, "hub": hub, "expires_at": expires_at}
        await self._json("hub_link", "POST", "/v1/hub-link", json=body, **extra)

    async def create_session(self, request: Mapping[str, Any]) -> dict[str, Any]:
        extra = {"timeout": RESTORE_CREATE_TIMEOUT_S} if request.get("restore") is not None else {}
        return await self._json("sessions", "POST", "/v1/sessions", json=dict(request), **extra)

    async def put_credential(self, session_id: str, credential: Mapping[str, Any]) -> dict[str, Any]:
        """The answer: empty for the direct form, `{grant, boot_key}` for the relay form (ADR-538 section 3a)."""
        path = f"/v1/sessions/{_segment(session_id, 'credential')}/credential"
        answer = await self._json("credential", "PUT", path, json=dict(credential))
        return answer if isinstance(answer, dict) else {}

    async def register_prompt(
        self,
        session_id: str,
        prompt_id: str,
        text: str,
        speaker: str | None = None,
        *,
        first: bool = False,
        turn: int | None = None,
        again: bool = False,
        attempt: str | None = None,
    ) -> dict[str, Any]:
        """`first`: the hub's priority-1 order (ADR-1088 section 6), queued ahead of the waiting prompts; a guest
        without it refuses the field (`400 request_invalid`). `turn`: the turn the hub's continuation of an early stop
        answers (#2335), only for a guest of `guest_features.CONTINUATION_TURN`. `again`: the registration again of
        that continuation, with `turn`, only for a guest of `guest_features.CONTINUATION_AGAIN`. `attempt`: the
        identity of this registration, with `turn` (Review 2 of #2335 at 25f020d, finding 3), and without it only for a
        guest of `guest_features.JOBS_ATTEMPT`."""
        path = f"/v1/sessions/{_segment(session_id, 'prompts')}/prompts"
        body: dict[str, Any] = {"prompt_id": prompt_id, "text": text}
        if speaker is not None:
            body["speaker"] = speaker
        if first:
            body["first"] = True
        if turn is not None:
            body["turn"] = turn
        if again:
            body["again"] = True
        if attempt is not None:
            body["attempt"] = attempt
        return await self._json("prompts", "POST", path, json=body)

    async def control(self, session_id: str, action: str, *, task_id: str | None = None) -> None:
        """`task_id` only with `purge` (ADR-776: the task whose draft pull-request state goes with the session)."""
        if action not in CONTROL_ACTIONS or (task_id is not None and action != "purge"):
            raise GuestProtocolError("control")
        path = f"/v1/sessions/{_segment(session_id, 'control')}/control"
        body = {"action": action} if task_id is None else {"action": action, "task_id": task_id}
        await self._json("control", "POST", path, json=body)

    async def ping(self, session_id: str, ping: Mapping[str, Any]) -> None:
        await self._json("pings", "POST", f"/v1/sessions/{_segment(session_id, 'pings')}/pings", json=dict(ping))

    async def import_files(
        self,
        session_id: str,
        directory: str,
        data: bytes | AsyncIterable[bytes],
        *,
        replace: bool = False,
        size: int | None = None,
        changes: bool = False,
    ) -> dict[str, Any]:
        """Send a tar stream into `directory` of the session (the guest checks members and size); `changes` (with
        `replace`): the stream holds only changes (`agent_guest.files.import_changes`, HOT-52 stage 4).

        The guest takes no chunked request body: a stream (`AsyncIterable`, sent as it is read, never held in memory -
        decisions KOR-03, AUD-01 A-27) needs its `size` for `Content-Length`.
        """
        headers = {"Content-Type": "application/x-tar"}
        if not isinstance(data, bytes):
            if size is None or size < 0:
                raise ValueError("a streamed import needs its size")
            headers["Content-Length"] = str(size)
        path = f"/v1/sessions/{_segment(session_id, 'files_import')}/files/import"
        return await self._json(
            "files_import",
            "POST",
            path,
            params={
                "dir": directory,
                "replace": "true" if replace else "false",
                **({"changes": "true"} if changes else {}),
            },
            content=data if isinstance(data, bytes) else in_turn(data),
            headers=headers,
            timeout=FILES_TIMEOUT_S,
        )

    async def export_files(
        self,
        session_id: str,
        directory: str,
        write: Callable[[bytes], Awaitable[object]],
        *,
        paths: Sequence[str] | None = None,
        known: Sequence[str] | None = None,
        head: int | None = None,
        exclude: Mapping[str, Any] | None = None,
    ) -> str:
        """Stream the tar answer chunk by chunk to `await write`; returns the `X-Manifest-Sha256` header. `known` are
        the keys of files the caller already has (their content is left out, FIX-02); `head` sends only the first bytes
        of each file (ADR-390); `exclude` is the hub's rule of what an export into the hub's storage leaves out
        (ADR-072 addendum 2026-12-12, a guest with `CHECKPOINT-EXCLUDE`)."""
        path = f"/v1/sessions/{_segment(session_id, 'files_export')}/files/export"
        body: dict[str, Any] = {"dir": directory}
        if paths is not None:
            body["paths"] = list(paths)
        if known is not None:
            body["known"] = list(known)
        if head is not None:
            body["head"] = head
        if exclude is not None:
            body["exclude"] = dict(exclude)
        try:
            async with self._client.stream("POST", path, json=body, timeout=FILES_TIMEOUT_S) as response:
                await self._check("files_export", response)
                manifest = str(response.headers.get("X-Manifest-Sha256", ""))
                if not re.fullmatch(r"[0-9a-f]{64}", manifest):
                    raise GuestProtocolError("files_export")
                async for chunk in response.aiter_bytes():
                    await write(chunk)
        except httpx.TransportError:
            raise GuestUnreachable("files_export") from None
        return manifest

    async def export_context(
        self,
        session_id: str,
        write: Callable[[bytes], Awaitable[object]],
        *,
        workspace_max_bytes: int,
        transcript_max_bytes: int,
        exclude: Mapping[str, Any] | None = None,
        folder_key: str | None = None,
        body: bytes | None = None,
    ) -> None:
        """Stream the context archive of the session (ADR-072 section 2) chunk by chunk to `await write`. `folder_key`
        (ADR-776 section 4, a guest with `GUEST-FSCRYPT`): the session folder's key, which the guest adds before it
        reads - the folder of a session that ended with a restart of its VM is locked until then. `body` (a guest with
        `CONTEXT-NO-WORKSPACE`, ADR-072 addendum 2026-12-12): the whole JSON request body with the `trees` of the
        session's repositories, against which the guest counts what of the workspace git does not hold (`unsaved`) -
        built in a worker process (`contexts.offload.export_body`) and sent as these bytes, never encoded or copied on
        the event loop; without it the request carries the two limits alone, and `exclude` - the hub's rule of what
        the checkpoint leaves out (ADR-072 addendum 2026-12-12; a guest with `CHECKPOINT-EXCLUDE`, None for an older
        one) - when given (a `body` carries the rule itself, `export_body`)."""
        path = f"/v1/sessions/{_segment(session_id, 'context_export')}/context/export"
        headers = {} if folder_key is None else {FOLDER_KEY_HEADER: folder_key}
        sent: dict[str, Any]
        if body is None:
            plain: dict[str, Any] = {
                "workspace_max_bytes": workspace_max_bytes,
                "transcript_max_bytes": transcript_max_bytes,
            }
            if exclude is not None:
                plain["exclude"] = dict(exclude)
            sent = {"json": plain}
        else:
            sent = {"content": body}
            headers["Content-Type"] = "application/json"
        try:
            async with self._client.stream(
                "POST", path, headers=headers, timeout=CONTEXT_TIMEOUT_S, **sent
            ) as response:
                await self._check("context_export", response)
                async for chunk in response.aiter_bytes():
                    await write(chunk)
        except httpx.TransportError:
            raise GuestUnreachable("context_export") from None

    async def stage_context(
        self, session_id: str, data: AsyncIterable[bytes], size: int, *, folder_key: str | None = None
    ) -> dict[str, Any]:
        """Send a verified context archive (`size` bytes, streamed) into the guest's staging for `session_id`; with the
        session's `folder_key` (`taskwipe.folders`, a guest with `GUEST-FSCRYPT`) the staging is encrypted with it."""
        path = f"/v1/contexts/{_segment(session_id, 'context_stage')}/stage"
        headers = {"Content-Type": "application/x-tar", "Content-Length": str(size)}
        if folder_key is not None:
            headers[FOLDER_KEY_HEADER] = folder_key
        return await self._json(
            "context_stage", "POST", path, content=in_turn(data), headers=headers, timeout=CONTEXT_TIMEOUT_S
        )

    async def journal(
        self, after: int, *, limit: int = DEFAULT_JOURNAL_LIMIT, wait: int = JOURNAL_WAIT_MAX_S
    ) -> JournalPage:
        wait = max(0, min(wait, JOURNAL_WAIT_MAX_S))
        data = await self._json(
            "journal",
            "GET",
            "/v1/journal",
            params={"after": str(after), "limit": str(limit), "wait": str(wait)},
            timeout=wait + JOURNAL_MARGIN_S,
        )
        records, head = data.get("records"), data.get("head")
        if not isinstance(records, list) or type(head) is not int:
            raise GuestProtocolError("journal")
        return JournalPage(records=tuple(_record(item) for item in records), head=head)

    async def ack(self, through: int) -> None:
        await self._json("journal_ack", "POST", "/v1/journal/ack", json={"through": through})

    async def answer_pending(self, pending_id: str, answer: Mapping[str, Any]) -> None:
        path = f"/v1/pending/{_segment(pending_id, 'pending')}/answer"
        await self._json("pending", "POST", path, json=dict(answer))

    async def metrics(self) -> dict[str, Any]:
        return await self._json("metrics", "GET", "/v1/metrics")

    async def profile(self, request: Mapping[str, Any]) -> dict[str, Any]:
        """A py-spy profile of the guest's control or API process (`guest/profile.request.json`); the read limit is
        the capture's duration plus `PROFILE_MARGIN_S`."""
        seconds = request.get("seconds", profiler.DEFAULT_SECONDS) if request.get("mode") == "record" else 0
        timeout = float(seconds) + PROFILE_MARGIN_S
        return await self._json("profile", "POST", "/v1/profile", json=dict(request), timeout=timeout)

    async def monitor_check(self, session_id: str, path: str) -> dict[str, Any]:
        """The file of a check in the session's workspace, at most 256 KiB: `{script (b64u), size}` (ADR-940
        section 2)."""
        target = f"/v1/sessions/{_segment(session_id, 'monitor')}/monitor/check"
        return await self._json("monitor", "POST", target, json={"path": path})

    async def monitor_run(self, session_id: str, request: Mapping[str, Any], timeout_s: int) -> dict[str, Any]:
        """Run a monitor's check in the session's VM (ADR-940 section 3): the guest's report of the run; the read
        limit is the run's time limit plus `MONITOR_MARGIN_S`."""
        target = f"/v1/sessions/{_segment(session_id, 'monitor')}/monitor/run"
        timeout = float(timeout_s) + MONITOR_MARGIN_S
        return await self._json("monitor", "POST", target, json=dict(request), timeout=timeout)

    def _handover_path(self, session_id: str, operation_id: str) -> str:
        return f"/v1/sessions/{_segment(session_id, 'handover')}/handover/{_segment(operation_id, 'handover')}"

    async def handover_executor(self, session_id: str, operation_id: str, request: Mapping[str, Any]) -> None:
        """Hand the guest the central executor the hub named for an operation, `{executor, seq, kem, type}`, as the
        runner checked it against its verified platform log (ADR-538 section 4b, guest change `ADR-538-P4-transfer`)."""
        await self._json("handover", "PUT", self._handover_path(session_id, operation_id), json=dict(request))

    async def handover_params(self, session_id: str, operation_id: str, params: Mapping[str, Any]) -> dict[str, Any]:
        """The `params` item the guest sealed to the operation's executor (`{item}`, 04-crypto.md section 4.15g); the
        runner carries it to the hub unopened."""
        path = f"{self._handover_path(session_id, operation_id)}/params"
        return await self._json("handover", "POST", path, json={"params": dict(params)})

    async def handover_result(self, session_id: str, operation_id: str, sealed: str) -> dict[str, Any]:
        """Hand the guest the result the executor sealed to the boot key, its signature verified by the runner:
        `{state}` - `opened`, `archive`, `large` or `stale` with this start's `boot_key` (03-api.md section 7.1)."""
        path = f"{self._handover_path(session_id, operation_id)}/result"
        return await self._json("handover", "POST", path, json={"sealed": sealed})

    async def orchestrator_keys(self, session_id: str, request: Mapping[str, Any]) -> dict[str, Any]:
        path = f"/v1/sessions/{_segment(session_id, 'orchestrator')}/orchestrator/keys"
        return await self._json("orchestrator", "POST", path, json=dict(request), timeout=ORCHESTRATOR_TIMEOUT_S)

    async def orchestrator_handover(self, session_id: str, request: Mapping[str, Any]) -> None:
        path = f"/v1/sessions/{_segment(session_id, 'orchestrator')}/orchestrator/handover"
        await self._json("orchestrator", "POST", path, json=dict(request))

    async def orchestrator_end(self, session_id: str, pairing_id: str) -> None:
        """End the session's orchestrator in the VM (its keys deleted) when it is still `pairing_id`."""
        path = f"/v1/sessions/{_segment(session_id, 'orchestrator')}/orchestrator/end"
        await self._json("orchestrator", "POST", path, json={"pairing_id": pairing_id})

    async def orchestrator_export(self, session_id: str) -> dict[str, Any]:
        """The claimed orchestrator's `{pairing_id, files}` (ADR-320 section 4)."""
        path = f"/v1/sessions/{_segment(session_id, 'orchestrator')}/orchestrator/export"
        return await self._json("orchestrator", "POST", path, json={})

    async def orchestrator_import(self, session_id: str, state: Mapping[str, Any]) -> None:
        """Put an exported orchestrator state into this VM for the session (ADR-320 section 4)."""
        path = f"/v1/sessions/{_segment(session_id, 'orchestrator')}/orchestrator/import"
        await self._json("orchestrator", "POST", path, json=dict(state))

    async def orchestrator_telegram(self, session_id: str, text: str, prompt_id: str) -> dict[str, Any]:
        """Hand a text the user sent over Telegram to the session's claimed hosted orchestrator, which signs it as a
        prompt of its own task with the event ID `prompt_id`; the answer `{event_id, scope_seq, session_id}` names that
        prompt. `GuestRefused` with `state_conflict` or `not_found` (or `request_invalid`): nothing was sent;
        `id_conflict`: a prompt with that ID was sent before; `unavailable` or `GuestUnreachable` (a timeout among
        them): the outcome is unknown. The text is the user's content: only in the body, never in a log line or an
        error. That the runner device holds this text in plaintext is part of the deviation (`telegram.inbound`):

        The deviation from E-62 / ADR-538 named in ADR-706 (open owner decision): the runner device that serves the
        hosted orchestrator holds the bot token in plaintext, writes new versions of the `telegram_bot` record and
        handles the Telegram chat texts in plaintext; ADR-538 already places the bridge, its token and `telegram.link`
        at the central executor (Summary, §1, §4), only their package step (a §2 row and an entry in P4) waits for the
        owner's decision, and the deviation ends at the latest with P6, whose strip removes the credential cache the
        bridge reads the record through; the chat texts it handles are session content
        under ADR-538 §4a / P7 (D-538-3). ADR-835 widens it: the same device downloads a linked account's voice
        messages with the token (`getFile` and the download) and carries the audio in memory, for the one hand-over
        only, to the orchestrator's guest, which transcribes it offline; the transcript becomes the prompt."""
        path = f"/v1/sessions/{_segment(session_id, 'orchestrator')}/orchestrator/telegram"
        body = {"text": text, "prompt_id": prompt_id}
        answer = await self._json("orchestrator", "POST", path, json=body, timeout=TELEGRAM_TIMEOUT_S)
        return _prompt_answer(answer)

    async def orchestrator_telegram_voice(self, session_id: str, audio: bytes, prompt_id: str) -> dict[str, Any]:
        """Hand a voice message the user sent over Telegram (its OGG/Opus bytes) to the session's claimed hosted
        orchestrator (ADR-835): the guest transcribes it and the orchestrator's tool signs the transcript as a prompt
        of its own task with the event ID `prompt_id`. Answers and refusals as `orchestrator_telegram`, and
        `request_invalid` with the cause `untranscribable` or `voice_too_long` when the audio has no transcript
        (nothing was sent), and `unavailable` (503) with the cause `transcriber_unavailable` when the transcription's
        call failed (nothing sent, nothing kept), and `state_conflict` with the cause `voice_in_progress` (a hand-over
        of the same `prompt_id` still runs) or `transcriber_busy` (another voice message is being transcribed). The
        audio is the user's content: only in the body, never in a log line or an error. The body (up to 20 MiB as b64u
        in JSON) is built in a worker thread, never on the event loop. The request is bounded as a whole by
        `VOICE_TIMEOUT_S` (not only each of its reads): one not answered within it is `GuestUnreachable`, an outcome
        nobody can tell, so the poller never waits longer for a hand-over."""
        path = f"/v1/sessions/{_segment(session_id, 'orchestrator')}/orchestrator/telegram/voice"
        body = await asyncio.to_thread(voice_body, audio, prompt_id)
        headers = {"Content-Type": "application/json"}
        answer: dict[str, Any] = {}
        timed_out = False
        try:
            async with asyncio.timeout(VOICE_TIMEOUT_S):
                answer = await self._json(
                    "orchestrator", "POST", path, content=body, headers=headers, timeout=VOICE_TIMEOUT_S
                )
        except TimeoutError:
            timed_out = True
        if timed_out:  # raised outside the handler: no chained exception
            raise GuestUnreachable("orchestrator")
        return _prompt_answer(answer)

    async def orchestrator_telegram_file(
        self, session_id: str, data: bytes, described: Mapping[str, Any], prompt_id: str
    ) -> dict[str, Any]:
        """Hand a picture or a file the user sent over Telegram (its bytes; `described`: its `name`, `type`, `caption`
        and `album`) to the session's claimed hosted orchestrator (ADR-908): the orchestrator's tool attaches it to a
        prompt of its own task with the event ID `prompt_id`, whose text is the caption after a fixed first line.
        Answers and refusals as `orchestrator_telegram` (`request_invalid`: the tool would not attach it, nothing was
        sent). The file and its caption are the user's content: only in the body, never in a log line or an error. The
        body (up to 20 MiB as b64u in JSON) is built in a worker thread, and the request is bounded as a whole by
        `FILE_TIMEOUT_S`, as a voice message's by its own."""
        path = f"/v1/sessions/{_segment(session_id, 'orchestrator')}/orchestrator/telegram/file"
        body = await asyncio.to_thread(file_body, data, described, prompt_id)
        headers = {"Content-Type": "application/json"}
        answer: dict[str, Any] = {}
        timed_out = False
        try:
            async with asyncio.timeout(FILE_TIMEOUT_S):
                answer = await self._json(
                    "orchestrator", "POST", path, content=body, headers=headers, timeout=FILE_TIMEOUT_S
                )
        except TimeoutError:
            timed_out = True
        if timed_out:  # raised outside the handler: no chained exception
            raise GuestUnreachable("orchestrator")
        return _prompt_answer(answer)

    async def answer_relay(self, pending_id: str, answer: Mapping[str, Any]) -> None:
        path = f"/v1/relay/{_segment(pending_id, 'relay')}/answer"
        await self._json("relay", "POST", path, json=dict(answer), timeout=ORCHESTRATOR_TIMEOUT_S)

    async def relay_stream_down(
        self, pending_id: str, messages: Sequence[Mapping[str, str]], end: str | None = None
    ) -> None:
        """The hub's next messages of the WebSocket the relay `pending_id` opened, for the orchestrator's tool, and
        the runner's end of it (`closed`, `unreachable`); `GuestRefused` with `not_found` once the stream is gone
        (05-runner.md section 17.2a)."""
        path = f"/v1/relay/{_segment(pending_id, 'relay')}/stream/down"
        body: dict[str, Any] = {"messages": [dict(message) for message in messages]}
        if end is not None:
            body["end"] = end
        await self._json("relay", "POST", path, json=body, timeout=ORCHESTRATOR_TIMEOUT_S)

    async def relay_stream_up(self, pending_id: str, wait: int) -> dict[str, Any]:
        """`{messages, end}`: the tool's next messages of that WebSocket, waiting up to `wait` seconds for the first,
        and why the stream ended once the last one was taken (None while it is open)."""
        path = f"/v1/relay/{_segment(pending_id, 'relay')}/stream/up"
        wait = max(0, min(wait, JOURNAL_WAIT_MAX_S))
        answer = await self._json("relay", "POST", path, json={"wait": wait}, timeout=wait + JOURNAL_MARGIN_S)
        messages, end = answer.get("messages"), answer.get("end")
        if not isinstance(messages, list) or not (end is None or isinstance(end, str)):
            raise GuestProtocolError("relay")
        return {"messages": messages, "end": end}


def voice_body(audio: bytes, prompt_id: str) -> bytes:
    """The JSON body of `orchestrator_telegram_voice`: `{"audio": b64u, "prompt_id"}`, the bytes `json.dumps` with
    compact separators writes. Up to 20 MiB of audio: its base64url encoding is copied once into the body (`join` of a
    view without the padding), never decoded to text, escaped or encoded again."""
    encoded = base64.urlsafe_b64encode(audio)
    unpadded = memoryview(encoded)[: len(encoded) - (-len(audio) % 3)]
    tail = json.dumps(prompt_id).encode("ascii")
    return b"".join((b'{"audio":"', unpadded, b'","prompt_id":', tail, b"}"))


def file_body(data: bytes, described: Mapping[str, Any], prompt_id: str) -> bytes:
    """The JSON body of `orchestrator_telegram_file`: `{"data": b64u, "name", "type", "caption", "album",
    "prompt_id"}`, the file's base64url copied once into the body as `voice_body` does."""
    encoded = base64.urlsafe_b64encode(data)
    unpadded = memoryview(encoded)[: len(encoded) - (-len(data) % 3)]
    rest = {key: described[key] for key in ("name", "type", "caption", "album")}
    tail = json.dumps({**rest, "prompt_id": prompt_id}, separators=(",", ":")).encode("utf-8")
    return b"".join((b'{"data":"', unpadded, b'",', tail[1:]))


def _prompt_answer(answer: Mapping[str, Any]) -> dict[str, Any]:
    """`{event_id, scope_seq, session_id}` of the guest's answer to a Telegram hand-over (`GuestProtocolError`
    otherwise)."""
    event_id, scope_seq, session = (answer.get(key) for key in ("event_id", "scope_seq", "session_id"))
    if not isinstance(event_id, str) or type(scope_seq) is not int or not isinstance(session, str):
        raise GuestProtocolError("orchestrator")
    return {"event_id": event_id, "scope_seq": scope_seq, "session_id": session}
