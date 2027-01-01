"""Device-request handler `browser.operate` (`<area>/requests.py:HANDLERS`; ADR-5285,
`contracts/requests/browser.operate.*`): a person's tool operates the platform browser of a session directly.

1. The root body names the session (`{session}`). It must run here and its task must belong to the user the request acts
   for, else `failed` `no_session`. A session the hub placed here a moment ago is awaited for at most `session_wait`.
   The right is that of the screen of the same browser (`vnc.open`, ADR-106 section 4): the owner, and the owner's agent
   alike (ADR-4749). The rights profile of the session binds the session's model, not its person.
2. The device answers `{step: "operate", key}` and joins the tunnel of the request at the hub
   (`GET /v1/device/vnc/{request}`, the encrypted records of `agent_runner.vnc.tunnel`). The hub relays records it
   cannot open and stores nothing of them: no page content, no picture, no file.
3. The tool sends one message per step (`agent_runner.vnc.messages`) and gets one answer for each:

   - `{tool, arguments, files?}`, followed by the bytes of the `files` (`[{name, bytes}]`, one per path of
     `browser_upload`); `tool` is a `browser_*` tool of a session, `open`, `close` or `key`;
   - `{ok: true, result, file?}`, followed by the bytes of `file` (a download or a screenshot), or
     `{ok: false, error: {code, message}}`.

   Every step goes through the same code as a session's call: the argument rules of `workvm.journal`, the gate of a task
   that moves (ADR-631), `Browsers` with its lock, its person rule and its records. `browser_type` takes a `secret`
   instead of `text`: a value sealed to the browser helper's key (`key`), which this process cannot open.
4. The conversation ends when the tool leaves (`closed`), after `idle` seconds without a step (`idle`), or with the
   request's time (`timeout`); the other reasons are those of `vnc.open`. The browser stays open: its own idle time,
   which every step starts again, ends it.

Nothing of a step is logged here; the record of an action is its `browser.action` event.
"""

from __future__ import annotations

import asyncio
import re
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from types import SimpleNamespace
from typing import Any

from websockets.exceptions import WebSocketException

from agent_runner import bulkio
from agent_runner.crypto.encoding import b64u_encode
from agent_runner.errors import RunnerError
from agent_runner.operations.extensions import OperationFailed
from agent_runner.operations.journal import storable
from agent_runner.requests.service import Flow
from agent_runner.sessions import records
from agent_runner.sessions.moving import MOVING, effect_of, moves_of, session_moving, watch
from agent_runner.sessions.records import LocalSession
from agent_runner.sync.ws import websocket_connect
from agent_runner.vnc.messages import Channel, ChannelEnded
from agent_runner.vnc.requests import (
    JOIN_PAUSES,
    PAIR_SECONDS,
    PAIRED,
    UUID_RE,
    WsSocket,
    first_done,
    hub_end,
    usable,
)
from agent_runner.vnc.tunnel import DEVICE, Connect, SocketClosed, Tunnel, TunnelBroken, new_key
from agent_runner.workvm.browser import UPLOAD_BYTES, Browsers, Exchange
from agent_runner.workvm.journal import BROWSER_RULES, arguments_valid
from agent_runner.workvm.manager import CallFailed
from agent_runner.workvm.service import browsers_for

KIND = "browser.operate"
IDLE_SECONDS = 120.0
"""How long the device waits for the tool's next step."""
SESSION_SECONDS = 60.0
"""How long the device waits for a session the hub placed here a moment ago."""
POLL_SECONDS = 0.5
SECRET_RE = re.compile(r"[A-Za-z0-9_-]{64,32768}")
OPEN, CLOSE, KEY = "open", "close", "key"
ENDED = "The session has ended."
INVALID = "The step is not valid."
TOO_LARGE = "The files are larger than the browser accepts (100 MiB)."


def _idle(value: object) -> bool:
    return type(value) is int and 60 <= value <= 3600


def _secret(value: object) -> bool:
    return isinstance(value, str) and SECRET_RE.fullmatch(value) is not None


_TYPE_FIELDS = BROWSER_RULES["browser_type"][0]
OPERATE_RULES: Mapping[str, Any] = {
    **BROWSER_RULES,
    "browser_type": ({**_TYPE_FIELDS, "secret": _secret}, frozenset({"target"})),
    OPEN: ({"url": BROWSER_RULES["browser_navigate"][0]["url"], "idle_seconds": _idle}, frozenset()),
    CLOSE: ({}, frozenset()),
    KEY: ({}, frozenset()),
}
"""The steps of a person's tool: the tools of a session with their rules, the sealed `secret` of `browser_type`, and the
opening, the closing and the key of the browser."""


@dataclass(frozen=True)
class OperateOptions:
    """Time limits and seams (tests replace them through `context.operate_options`)."""

    idle: float = IDLE_SECONDS
    pair_wait: float = PAIR_SECONDS
    session_wait: float = SESSION_SECONDS
    connect: Connect = websocket_connect
    pauses: Sequence[float] = JOIN_PAUSES


def options(context: Any) -> OperateOptions:
    found = getattr(context, "operate_options", None)
    return found if isinstance(found, OperateOptions) else OperateOptions()


def _line(flow: Flow, text: str) -> None:
    flow.context.log.write(f"runner.operate {text} request_id={flow.id}\n")
    flow.context.log.flush()


async def _fail(flow: Flow, code: str) -> None:
    _line(flow, f"failed code={code}")
    await flow.respond({"step": "failed", "code": code}, final=True)


class StepInvalid(Exception):
    """A step that breaks its form: answered and the conversation ends, since its bytes cannot be told apart."""

    def __init__(self, message: str) -> None:
        super().__init__(message)
        self.message = message


@dataclass(frozen=True)
class Step:
    tool: str
    arguments: dict[str, Any]
    sizes: Sequence[int]
    """The sizes of the files that follow, one per path of `browser_upload`."""


def _names(tool: str, arguments: Mapping[str, Any]) -> list[str]:
    return [path.rpartition("/")[2] for path in arguments["paths"]] if tool == "browser_upload" else []


def parse_step(message: Mapping[str, Any]) -> Step:
    """The checked step of a message (`StepInvalid` otherwise, module docstring)."""
    tool, arguments, files = message.get("tool"), message.get("arguments"), message.get("files", [])
    if set(message) - {"files"} != {"tool", "arguments"} or not isinstance(tool, str) or tool not in OPERATE_RULES:
        raise StepInvalid(INVALID)
    if not isinstance(arguments, dict) or not storable(arguments):
        raise StepInvalid(INVALID)
    if not arguments_valid(tool, arguments, OPERATE_RULES):
        raise StepInvalid(INVALID)
    if tool == "browser_type" and ("text" in arguments) == ("secret" in arguments):
        raise StepInvalid(INVALID)
    sizes: list[int] = []
    names: list[object] = []
    for file in files if isinstance(files, list) else [None]:
        if not isinstance(file, dict) or set(file) != {"name", "bytes"} or type(file["bytes"]) is not int:
            raise StepInvalid(INVALID)
        names.append(file["name"])
        sizes.append(file["bytes"])
    if names != _names(tool, arguments) or any(size < 0 for size in sizes):
        raise StepInvalid(INVALID)
    if sum(sizes) > UPLOAD_BYTES:
        raise StepInvalid(TOO_LARGE)
    return Step(tool, arguments, sizes)


async def session_of(context: Any, session_id: str, user: str) -> LocalSession | None:
    """The session when it runs here and `user` owns its task."""
    async with context.pool.connection() as conn:
        local = await records.get(conn, session_id)
    if local is None or local.owner_id != user or local.state in records.FINAL:
        return None
    return local


async def awaited(flow: Flow, session_id: str, seconds: float) -> LocalSession | None:
    """`session_of`, awaited for at most `seconds` (module docstring, 1)."""
    waited = 0.0
    while (found := await session_of(flow.context, session_id, flow.user)) is None and waited < seconds:
        await flow.sleep(POLL_SECONDS)
        waited += POLL_SECONDS
    return found


async def session_vm(context: Any, session_id: str) -> str | None:
    """The state this device has for the VM the session itself runs in (None: none), named with an opened browser: the
    browser has a VM of its own, but a session whose VM stands still is ended sooner or later and takes its browser
    along, and the hub learns of it late."""
    async with context.pool.connection() as conn:
        cursor = await conn.execute(
            "SELECT v.state FROM runner.session s JOIN runner.vm v ON v.id = s.vm_id WHERE s.id = %s", (session_id,)
        )
        row = await cursor.fetchone()
    return None if row is None else str(row[0])


def _refusal(code: str, message: str | None) -> dict[str, Any]:
    return {"ok": False, "error": {"code": code, "message": message or code}}


async def perform(
    context: Any, browsers: Browsers, session: LocalSession, step: Step, exchange: Exchange
) -> dict[str, Any]:
    """The answer of one step, with the gate and the counts a session's call has (`workvm.journal.Calls`)."""
    moves = moves_of(context)
    async with context.pool.connection() as conn:
        ending = await session_moving(conn, session.id)
    if ending or moves.closed(session.task_id, session.id):
        return _refusal("unavailable", MOVING)
    try:
        if step.tool == OPEN:
            opened = await browsers.open_for(context, session, step.arguments, exchange)
            result = {**opened, "session_vm": await session_vm(context, session.id)}
        elif step.tool == CLOSE:
            result = await browsers.close_for(session)
        elif step.tool == KEY:
            result = {"key": await browsers.key(session)}
        else:
            with watch() as found:
                try:
                    env = SimpleNamespace(context=context)
                    result = await browsers.call(env, session, step.tool, step.arguments, exchange)
                finally:
                    if effect_of(step.tool, bool(found)):
                        moves.effect(session.task_id)
    except CallFailed as failed:
        return _refusal(failed.error, failed.message)
    except OperationFailed as refused:
        return _refusal(refused.code, refused.message)
    except RunnerError as error:
        return _refusal(error.code, None)
    finally:
        moves.call_ended(session.task_id)
    return {"ok": True, "result": result}


async def _take_files(channel: Channel, step: Step, scratch: Path, idle: float) -> list[Path]:
    """The files that follow a step, each in the scratch directory of the task; `TimeoutError` when nothing of them
    came for `idle` seconds, however long they take together."""
    sent: list[Path] = []
    for index, size in enumerate(step.sizes):
        path = scratch / f"sent-{index}"
        async with bulkio.FileSink(path) as sink:
            pieces = channel.read(size)
            while (piece := await asyncio.wait_for(anext(pieces, None), idle)) is not None:
                await sink.write(piece)
        sent.append(path)
    return sent


async def _step(flow: Flow, browsers: Browsers, session: LocalSession, channel: Channel, idle: float) -> bool:
    """Take one step and answer it; False when the conversation ends with it."""
    message = await asyncio.wait_for(channel.receive(), idle)
    try:
        step = parse_step(message)
    except StepInvalid as invalid:
        await channel.send(_refusal("params_invalid", invalid.message))
        return False
    async with bulkio.scratch_dir(browsers.workvms.deps.scratch, session.task_id) as scratch:
        exchange = Exchange(Path(scratch))
        exchange.sent = await _take_files(channel, step, exchange.scratch, idle)
        current = await session_of(flow.context, session.id, flow.user)
        if current is None:
            await channel.send(_refusal("not_found", ENDED))
            return False
        answer = await perform(flow.context, browsers, current, step, exchange)
        file = answer["result"].get("file") if answer["ok"] else None
        if exchange.brought is None or file is None:
            await channel.send(answer)
            return True
        await channel.send({**answer, "file": file})
        async for piece in bulkio.in_turn(bulkio.read_chunks(exchange.brought)):
            await channel.write(piece)
    return True


async def converse(flow: Flow, browsers: Browsers, session: LocalSession, channel: Channel, idle: float) -> str:
    """Answer the tool's steps until it leaves; why the conversation ended."""
    try:
        while await _step(flow, browsers, session, channel, idle):
            pass
    except TimeoutError:
        return "idle"
    except (ChannelEnded, SocketClosed):
        return "closed"
    return "closed"


async def _paired(socket: WsSocket) -> bool:
    try:
        return bool(await socket.recv() == PAIRED)
    except SocketClosed:
        return False


async def serve(flow: Flow, browsers: Browsers, session: LocalSession, key: bytes, opts: OperateOptions) -> str:
    """Join the tunnel and answer the tool's steps (module docstring); why it ended."""
    try:
        async with hub_end(flow, opts.connect, opts.pauses) as socket:
            paired = asyncio.ensure_future(_paired(socket))
            try:
                done = await first_done(paired, timeout=min(opts.pair_wait, usable(flow)))
            finally:
                paired.cancel()
            if paired not in done:
                return "unpaired"
            if not paired.result():
                return "closed"
            channel = Channel(socket, Tunnel(key, flow.id, DEVICE))
            talking = asyncio.ensure_future(converse(flow, browsers, session, channel, opts.idle))
            try:
                done = await first_done(talking, timeout=usable(flow))
                return talking.result() if talking in done else "timeout"
            finally:
                talking.cancel()
                await asyncio.gather(talking, return_exceptions=True)
    except TunnelBroken:
        return "broken"
    except (OSError, WebSocketException):
        return "unreachable"


async def browser_operate(flow: Flow) -> None:
    session_id = flow.body.get("session")
    if set(flow.body) != {"session"} or not isinstance(session_id, str) or not UUID_RE.fullmatch(session_id):
        await _fail(flow, "upstream_error")
        return
    opts = options(flow.context)
    browsers = browsers_for(flow.context)
    session = None if browsers is None else await awaited(flow, session_id, opts.session_wait)
    if browsers is None or session is None:
        await _fail(flow, "no_session")
        return
    key = new_key()
    _line(flow, f"offered session_id={session.id} by={'person' if flow.person else 'agent'}")
    await flow.respond({"step": "operate", "key": b64u_encode(key)})
    reason = await serve(flow, browsers, session, key, opts)
    _line(flow, f"closed reason={reason}")
    await flow.respond({"step": "done", "reason": reason}, final=True)


HANDLERS: Mapping[str, Callable[..., Any]] = {KIND: browser_operate}
