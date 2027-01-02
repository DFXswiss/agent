"""A WebSocket of the hosted orchestrator's tool at the hub (05-runner.md section 17.2a, ADR-5546).

The tool has no network in its VM. The tunnel of a screen is a WebSocket at the hub, so its signed upgrade request
comes as a `hub.relay` record with `upgrade` (`journal.parse`), admitted exactly like every other relay of the session
(`journal.hub_relay`: the session on the VM that carried the record, not ended, its registered pairing signing, its
organization still fitting). This module then

- opens the socket at this device's own hub only, with the tool's headers unchanged, for a target of `TARGETS` (the
  tunnel of a screen, `GET /v1/vnc/{request}`; any other target is refused and never reaches the hub). The hub alone
  decides who holds that end (`agent_hub.vnc.routes.joined_row`); the runner keeps no copy of that rule;
- answers the pending call: `{status: 101}` once the hub upgraded, the hub's own status when it did not, and
  `{"error": "hub_unreachable"}` when the hub could not be reached - never a refusal for a hub that did not answer;
- carries the messages both ways until one side ends: the hub's to `POST /v1/relay/{id}/stream/down`, the tool's from
  the long poll `POST /v1/relay/{id}/stream/up`. A message is passed on as it came, never opened (the records of a
  screen are sealed between the tool and the device, `agent_runner.vnc.tunnel`), never logged and never stored. The
  hub's end goes to the guest as `closed` (the hub closed the socket) or `unreachable` (the connection broke).

At most `MAX_STREAMS_PER_SESSION` streams of one session are open at a time (more are refused). A stream ends with
its socket, with the guest's answer `not_found` (the tool closed or abandoned it, or its orchestrator ended) and with
the daemon.
"""

from __future__ import annotations

import asyncio
import re
from collections.abc import Awaitable, Callable
from typing import Any

from websockets.exceptions import ConnectionClosed, InvalidStatus

from agent_runner.encoding import b64u_decode, b64u_encode
from agent_runner.errors import RunnerError
from agent_runner.guestlink.errors import GuestError
from agent_runner.sync.http import hub_origin
from agent_runner.sync.ws import websocket_connect

TARGETS = re.compile(r"^/v1/vnc/[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$")
"""The targets a stream may name: the tunnel of a screen (ADR-106 section 3)."""
MAX_STREAMS_PER_SESSION = 2
QUEUE = 256
"""Messages of the hub that wait for the guest; the socket is not read further while it is full."""
BATCH = 64
"""Messages of one call to the guest (`agent_guest.relaystream.MAX_BATCH`; a test keeps the two equal)."""
UP_WAIT_S = 20
"""The long poll for the tool's messages, below the guest's bound of 25 s."""
DRAIN_S = 10.0
"""How long the end of a stream whose socket closed may take to reach the guest."""
OPEN = {"status": 101, "headers": {}, "body": ""}

Post = Callable[[dict[str, Any]], Awaitable[None]]
Message = dict[str, str]


def allowed_target(target: str) -> bool:
    return TARGETS.fullmatch(target) is not None


def encoded(message: bytes | str) -> Message:
    return {"t": message} if isinstance(message, str) else {"b": b64u_encode(message)}


def decoded(message: Message) -> bytes | str:
    """The message of the guest's form (`ValueError` for another one)."""
    if set(message) == {"t"} and isinstance(message["t"], str):
        return message["t"]
    if set(message) == {"b"} and isinstance(message["b"], str):
        return b64u_decode(message["b"]) if message["b"] else b""
    raise ValueError("stream message")


def _end_of(closed: ConnectionClosed) -> str:
    return "closed" if closed.rcvd is not None else "unreachable"


async def _read(raw: Any, queue: asyncio.Queue[Message | str]) -> None:
    """The hub's messages into `queue`, then why the socket ended."""
    try:
        while True:
            await queue.put(encoded(await raw.recv()))
    except ConnectionClosed as closed:
        await queue.put(_end_of(closed))


async def _push(client: Any, pending_id: str, queue: asyncio.Queue[Message | str]) -> None:
    """`queue` to the guest in batches, until the socket's end was handed over."""
    while True:
        items = [await queue.get()]
        while len(items) < BATCH and not queue.empty() and not isinstance(items[-1], str):
            items.append(queue.get_nowait())
        end = items.pop() if isinstance(items[-1], str) else None
        messages = [item for item in items if isinstance(item, dict)]
        await client.relay_stream_down(pending_id, messages, end if isinstance(end, str) else None)
        if end is not None:
            return


async def _pull(client: Any, pending_id: str, raw: Any) -> bool:
    """The tool's messages to the hub until the guest names the stream's end (False) or the socket closed (True)."""
    while True:
        page = await client.relay_stream_up(pending_id, UP_WAIT_S)
        try:
            for message in page["messages"]:
                await raw.send(decoded(message))
        except ConnectionClosed:
            return True
        if page["end"] is not None:
            return False


async def pump(raw: Any, clients: Callable[[], Awaitable[Any]], pending_id: str) -> str:
    """Carry the messages of the open socket `raw` until one side ends; why: `hub` (the socket ended and the guest
    was told), `tool` (the guest named the end) or `guest` (the guest no longer knows the stream or cannot be
    reached)."""
    queue: asyncio.Queue[Message | str] = asyncio.Queue(QUEUE)
    async with await clients() as down, await clients() as up:
        tasks = {
            "read": asyncio.ensure_future(_read(raw, queue)),
            "push": asyncio.ensure_future(_push(down, pending_id, queue)),
            "pull": asyncio.ensure_future(_pull(up, pending_id, raw)),
        }
        try:
            push, pull = tasks["push"], tasks["pull"]
            done, _ = await asyncio.wait({push, pull}, return_when=asyncio.FIRST_COMPLETED)
            if push not in done and pull.exception() is None and pull.result():
                more, _ = await asyncio.wait({push}, timeout=DRAIN_S)  # the socket closed: its end follows
                done = done | more
            failed = [task for task in done if task.exception() is not None]
            if failed:
                error = failed[0].exception()
                if isinstance(error, GuestError | RunnerError | ValueError | KeyError | TypeError):
                    return "guest"
                assert error is not None
                raise error
            return "hub" if push in done else "tool"
        finally:
            for task in tasks.values():
                task.cancel()
            await asyncio.gather(*tasks.values(), return_exceptions=True)


async def serve(env: Any, vm: Any, pending_id: str, target: str, headers: dict[str, str], *, post: Post) -> None:
    """Open the socket of an admitted stream, answer its pending call through `post` and carry it (module
    docstring)."""
    connect = env.connect if env.connect is not None else websocket_connect
    url = hub_origin(env.hub_url).ws_base_url + target
    opened = False
    try:
        async with connect(url, headers) as raw:
            opened = True
            await post(dict(OPEN))
            ended = await pump(raw, lambda: env.sessions.client(vm), pending_id)
            env.line(f"stream_ended pending_id={pending_id} by={ended}")
    except InvalidStatus as refused:
        env.line(f"stream_refused pending_id={pending_id} status={refused.response.status_code}")
        await post({"status": refused.response.status_code, "headers": {}, "body": ""})
    except asyncio.CancelledError:
        raise
    except Exception as error:  # a stream must always be answered; the type goes to the log only
        env.line(f"stream_failed pending_id={pending_id} error={type(error).__name__}")
        if not opened:
            await post({"error": "hub_unreachable"})
