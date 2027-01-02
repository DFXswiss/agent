"""The live service of one hub process: browser streams, device sockets and the bus (03-api.md sections 5 and 6.2).

The app's lifespan creates one `StreamService` (`app.state.stream`), starts it (the bus listens before the first
request is served) and attaches it to `agent_hub.stream.publish.LIVE`, so every frame published in this process
reaches it. All registries live on the event loop; publishers and the bus threads hand frames over in their order
(`_call`), a burst of them with one wake-up of the loop.

- `publish(item)` (any thread): sends the frame over the bus to the other processes and delivers it here.
- Bus callbacks: a committed event (`hub_events`) is read once per process - only when a stream of its org is open
  here - and offered to the org's streams, those of one scope in the order of their `scope_seq` whatever the order of
  their notifications (`_on_event`); a frame of another process is delivered like a local one; an oversized
  frame of another process becomes a `resync`/`reconcile` for its audience; a lost bus connection, or a gap a
  process reports whose bus gave up unsent messages, resyncs every stream and sends every device `reconcile`. A
  `close_keys` frame may be among what was lost, so the process then looks up the keys of its open streams and screens
  and ends those of a key that ended (`_check_keys`).
- Watched kinds (`agent_hub.events.watched`): a committed event of a watched kind is read only when a local stream
  watches its session with the kind's parameter (the event notification names kind and session).
- Platform browsers (KOR-44, `agent_hub.stream.browser`): the service keeps the lease of every session whose browser a
  local stream watches (written when the first stream starts watching, renewed every `renew_seconds` with the hint
  `browser` to the session's device, deleted when the last one stops) and turns a published `BROWSER_LIVE_REF` (local
  or from the bus) into one read of the stored frame per process and new frame, then into `browser_live` for the
  streams watching the session (`BrowserStream.offer_live`).
- A `close_keys` frame (`agent_hub.stream.publish.CLOSE_KEYS`, from any process) ends the user's streams opened with
  one of its keys (a revoked agent, an ended browser session; KOR-24) and the screens held with one of them (ADR-106
  section 3b, `agent_hub.vnc.relay`); it is never sent to a browser.
- An `org_models_named` frame (`agent_hub.stream.publish.LISTS_NAMED`) is for the hub processes themselves: one that
  runs no job of the stored model lists names what a committed write concerns, and each process that receives it hands
  the data to the area that computes those rows (`publish.TAKERS`, `agent_hub.models.listnames`, ADR-5092); it is
  never sent to a browser and never delivered in the process that published it.
- The streams of placed VMs and runs (`agent_hub.stream.backlog`): a device socket handles the frames of its streams and
  its heartbeats side by side, the admissions of all sockets are judged together, and their audit rows are written by
  one task. None of the two takes a thread or a connection of the device calls.
- Every stored connection of a device is announced, and every stored end, whatever cuts the socket short: a shutdown, a
  failed accept or a cancel, however often (`_uncut`).
- `close_all()` (shutdown): every stream gets `resync {hub_restart}` and ends, every device socket is closed with
  1012; new streams are refused with `503 unavailable` and new sockets with 1012 from then on. The command `agent-hub`
  calls it before uvicorn waits for open connections (`close_streams`), so the hub stops promptly with open streams.
  The bus outlives the channels (`end_channels`, `end_bus`): the jobs still running store events until they are stopped,
  and the other hub processes learn of those only through it.
"""

from __future__ import annotations

import asyncio
import contextlib
import contextvars
import functools
import logging
import math
import threading
from collections.abc import AsyncIterator, Callable, Collection, Coroutine, Mapping, Sequence
from dataclasses import replace
from datetime import datetime, timedelta
from functools import partial
from typing import Any, NamedTuple, TypeVar, cast
from uuid import UUID

import psycopg
from fastapi import FastAPI
from starlette.websockets import WebSocket, WebSocketDisconnect

from agent_hub.audit.chain import AuditRow, append_audits, prepare
from agent_hub.auth.keys import resolver_for
from agent_hub.crypto.encoding import format_time
from agent_hub.crypto.ids import uuid7
from agent_hub.db.pool import HubPool
from agent_hub.device import runner_version
from agent_hub.device.features import RUN_RELAY, SELF_PULL
from agent_hub.errors import HubError
from agent_hub.events import watched as watched_kinds
from agent_hub.events.notify import Appended
from agent_hub.features import PLACED_TEST_RUNS, WORK_VM_ANYWHERE
from agent_hub.http import timing
from agent_hub.http.context import HubContext
from agent_hub.http.limits import MAX_STREAMS_PER_USER
from agent_hub.jobs import wake as wake_job
from agent_hub.jobs.turns import bound
from agent_hub.push.store import counted
from agent_hub.relay import paths as relay_paths
from agent_hub.runplace import store as runplace_store
from agent_hub.runplace import stream as runstream
from agent_hub.sessions.effects import Effects
from agent_hub.stream import browser, presence
from agent_hub.stream.backlog import Asked, Backlog, Rows
from agent_hub.stream.bus import NO_INSTANCE, RELAY_JOB, Bus, BusMessage, Connect, encode
from agent_hub.stream.publish import (
    BROWSER_LIVE_REF,
    CLOSE_KEYS,
    LISTS_NAMED,
    LIVE,
    TAKERS,
    UNCONSUMED,
    UNUSABLE,
    Audience,
    Published,
    hint,
)
from agent_hub.stream.sse import (
    BUFFER_FRAMES,
    HEARTBEAT,
    HEARTBEAT_SECONDS,
    BrowserStream,
    LiveEvent,
    StreamQuery,
    live_bytes,
    opening,
    read_event,
    readable_scopes,
    watchable,
)
from agent_hub.stream.ws import BEATS, HINT_BUFFER, INTERNAL, POLICY, RESTART, DeviceSocket
from agent_hub.vnc.relay import TUNNELS
from agent_hub.workplace import stream as workstream

LOG = logging.getLogger("agent_hub.stream")
LEASES_OWNER = "live.leases"
"""The owner of the statements of the watch leases (`task live.leases`, `agent_hub.http.timing`): their renewal and the
writes a closed stream starts, which outlive the stream's request."""
KEYS_OWNER = "live.keys"
"""The owner of the lookups of the keys after a gap (`task live.keys`, `StreamService._check_keys`)."""
KEYS_RETRY_SECONDS = 1.0
RECOUNT_SECONDS = 1.0
"""The longest the listener waits for a connection to count a person's unread notifications
(`StreamService._recounted`): every other frame of the process waits behind it."""
ENDS_OWNER = "live.ends"
"""The owner of the admissions of the ends of a stream (`task live.ends`, `StreamService._judged`)."""
ROWS_OWNER = "live.audit"
"""The owner of the audit rows of the streams (`task live.audit`, `StreamService._write_rows`)."""
FLUSH_SECONDS = 5.0
EVENT_FRAMES = frozenset({watched_kinds.EVENT_FRAME, *watched_kinds.FRAMES})
"""Frames announced for events: every process learns of them through `hub_events`, never through `hub_stream`."""
FILL_LIMIT = 100
"""The most events of a scope one notification makes the listener read (`StreamService._on_event`): as many as one batch
of the bus holds. Past it the streams pull (`resync`)."""
T = TypeVar("T")


class Place(NamedTuple):
    """Where the listener stands in a scope: it handed over every event from `first` to `last`."""

    first: int
    last: int


class EndAsked(NamedTuple):
    """An end of a stream that opens, or that goes on (`renewing`), and waits for its admission."""

    device: UUID
    placement: UUID
    phase: str
    role: str
    renewing: bool


def work_failed(socket: DeviceSocket, error: BaseException) -> None:
    """End a socket whose backlog failed: a frame that breaks the form as in `receive_loop`, all else as a failure of
    the hub, named in the log."""
    if isinstance(error, (ValueError, TypeError)):
        socket.close(POLICY)
        return
    LOG.error("device socket %s failed", socket.device_id, exc_info=error)
    socket.close(INTERNAL)


def go_on(running: set[asyncio.Task[None]], backlog: Backlog) -> None:
    """Keep in `running` that work of `backlog` is still open, until it has ended."""
    task = asyncio.create_task(backlog.drained())
    running.add(task)
    task.add_done_callback(running.discard)


def ended_keys(context: HubContext, keys: Collection[str]) -> set[str]:
    """Those of the keys the signature gate would refuse now (`agent_hub.auth.gate`), each looked up by its resolver
    (in a worker thread)."""
    ended: set[str] = set()
    for key in keys:
        resolver = resolver_for(context.resolvers, key)
        try:
            found = None if resolver is None else resolver(context, key)
        except HubError as error:
            if error.code not in ("key_revoked", "session_expired"):
                raise
            found = None
        if found is None or found.refusal is not None:
            ended.add(key)
    return ended


class StreamService:
    """The live channels of one hub process (module docstring)."""

    def __init__(
        self,
        context: HubContext,
        *,
        heartbeat_seconds: float = HEARTBEAT_SECONDS,
        buffer: int = BUFFER_FRAMES,
        hint_buffer: int = HINT_BUFFER,
        connect: Connect = psycopg.connect,
        renew_seconds: float = browser.RENEW_SECONDS,
    ) -> None:
        self.context = context
        self.renew_seconds = renew_seconds
        self.instance = uuid7()
        self.heartbeat_seconds = heartbeat_seconds
        self.buffer = buffer
        self.hint_buffer = hint_buffer
        self.closing = False
        self.loop: asyncio.AbstractEventLoop | None = None
        self.by_org: dict[UUID, set[BrowserStream]] = {}
        self.by_user: dict[UUID, set[BrowserStream]] = {}
        self.devices: dict[UUID, DeviceSocket] = {}
        origin = context.config.relay_origin
        self.relay = None if origin is None else relay_paths.Paths(origin, context.config.signer().sign)
        """The way through the relay process (`agent_hub.relay.paths`); None without its address."""
        self._connected: dict[UUID, datetime] = {}
        self._turns: dict[UUID, asyncio.Lock] = {}
        """One lock per device: a write of its presence and the announcement of it are one turn (`_came`, `_left`)."""
        self._orgs: frozenset[UUID] = frozenset()
        self.browser_watchers: dict[UUID, set[BrowserStream]] = {}
        """The local streams watching each session's browser (event-loop thread)."""
        self._watching: dict[str, frozenset[UUID]] = {}
        """The sessions watched by local streams per stream parameter (read by the bus and publishing threads)."""
        self._live_sent: dict[UUID, tuple[str, int]] = {}
        self._places: dict[UUID, dict[UUID, Place]] = {}
        """The place in each scope of the orgs with a stream here, by org and scope (listener thread alone)."""
        self._lease_lock = asyncio.Lock()
        self._swept = browser.Swept()
        """Where this process's next sweep of the leases and frames starts (`agent_hub.stream.browser.sweep`)."""
        self._tasks: set[asyncio.Task[Any]] = set()
        self._ends = Asked(ENDS_OWNER, self._judged)
        """The ends that wait for their admission, of all device sockets (`_admitted_peer`)."""
        self._rows = Rows(ROWS_OWNER, self._write_rows)
        """The audit rows of the streams that are not written yet (`_audit_run_stream`)."""
        self._beats: set[asyncio.Task[None]] = set()
        """The heartbeats of sockets that ended, still being recorded (`_serve`)."""
        self._renewer: asyncio.Task[None] | None = None
        self._keys_asked = False
        """Whether a gap waits for its lookup of the open keys, and whether a check runs (`_ask_key_check`)."""
        self._keys_checking = False
        self._calls_lock = threading.Lock()
        self._calls: list[tuple[contextvars.Context, Callable[..., object], tuple[Any, ...]]] = []
        """The calls handed over to the event loop and not run yet (`_call`)."""
        self._drain_scheduled = False
        self.bus = Bus(
            context.config.database.connect_kwargs(),
            context.pool,
            self.instance,
            on_event=self._on_event,
            on_message=self._on_message,
            on_gap=self._on_gap,
            connect=connect,
            # a committed webhook delivery of GitHub: this process's relay hands it on now (`agent_hub.webhooks.jobs`)
            on_delivery=functools.partial(wake_job, RELAY_JOB),
        )

    # --- lifecycle ---

    async def start(self) -> None:
        """Listen on the bus and attach to the process's publisher."""
        self.loop = asyncio.get_running_loop()
        self.bus.start()
        if not await asyncio.to_thread(self.bus.wait_ready):
            LOG.error("live bus: not listening yet; frames of other hub processes arrive once it is")
        LIVE.attach(self)
        if isinstance(self.context.pool, HubPool):
            self.context.pool.carry(self.bus.send_events)
        self._renewer = asyncio.create_task(self._renew_loop(), context=timing.owned_context("task", LEASES_OWNER))

    async def stop(self) -> None:
        """`end_channels`, then `end_bus`; the hub stops its jobs in between."""
        await self.end_channels()
        await self.end_bus()

    async def end_channels(self) -> None:
        """Close every stream and socket, end the renewals and delete the leases. The bus still sends what is published
        and stored in this process."""
        self.close_all()
        if self._renewer is not None:
            self._renewer.cancel()
            await asyncio.gather(self._renewer, return_exceptions=True)
        while self._tasks:  # also what a connection starts that ends meanwhile; waiting cancels none of them (`_uncut`)
            await asyncio.wait(self._tasks)
        if self._beats and (late := (await asyncio.wait(self._beats, timeout=FLUSH_SECONDS))[1]):
            LOG.error("live service: the last heartbeats of %d sockets are not recorded", len(late))
        await self._rows.flushed(FLUSH_SECONDS)
        try:
            await asyncio.to_thread(self._transaction, browser.release_instance, self.instance, self.context.clock())
        except Exception:
            LOG.error("live service: the watch leases could not be deleted (they end with their time)", exc_info=True)

    async def end_bus(self) -> None:
        """Detach from the publisher and stop the bus, once nothing in this process stores events any more."""
        LIVE.detach(self)
        pool = self.context.pool
        if isinstance(pool, HubPool) and pool.carrier == self.bus.send_events:
            pool.carry(None)  # what is stored from now on notifies in its own transaction
        await asyncio.to_thread(self.bus.stop)

    def is_closing(self) -> bool:
        """`close_all` has run (read again after every await of a connect)."""
        return self.closing

    def close_all(self) -> None:
        """End every stream (`resync {hub_restart}`) and socket (1012); refuse new ones (event-loop thread)."""
        self.closing = True
        for streams in list(self.by_org.values()):
            for stream in list(streams):
                stream.close("hub_restart")
        for socket in list(self.devices.values()):
            socket.close(RESTART)

    # --- publishing (any thread) ---

    def _call(self, function: Callable[..., object], *args: Any) -> None:
        """Run `function(*args)` on the event loop, after every call handed over before it, in the caller's context
        (as `call_soon_threadsafe` runs it). The calls wait in `_calls`, and one scheduled `_drain` runs all that
        arrived until it starts: a burst of frames - a page that closes 50 tasks publishes about 250 - wakes the loop
        once instead of once per frame (ADR-1191: each wake-up wrote to the loop's pipe and took the interpreter from
        the publishing request)."""
        loop = self.loop
        if loop is None or loop.is_closed():
            return  # nobody is connected any more
        with self._calls_lock:
            self._calls.append((contextvars.copy_context(), function, args))
            if self._drain_scheduled:
                return
            self._drain_scheduled = True
        try:
            loop.call_soon_threadsafe(self._drain)
        except RuntimeError:  # the loop closed meanwhile: nobody is connected any more
            with self._calls_lock:
                self._calls.clear()
                self._drain_scheduled = False

    def _drain(self) -> None:
        """Run the calls handed over by `_call`, in their order (event-loop thread); a call that raises is reported to
        the loop's exception handler, as the loop reports a callback of its own, and the next one runs."""
        with self._calls_lock:
            calls, self._calls = self._calls, []
            self._drain_scheduled = False
        for context, function, args in calls:
            try:
                context.run(function, *args)
            except (SystemExit, KeyboardInterrupt):
                raise
            except BaseException as error:
                cast(asyncio.AbstractEventLoop, self.loop).call_exception_handler(
                    {"message": f"Exception in callback {function!r}", "exception": error}
                )

    def publish(self, item: Published) -> None:
        """A frame published in this process: to the other processes and to the receivers here."""
        if item.audience.kind != "device" and item.frame in EVENT_FRAMES:
            return  # events reach every process through hub_events (agent_hub.stream.bus)
        self.bus.send(encode(self.instance, item))
        if item.frame == LISTS_NAMED:
            return  # for the other hub processes alone: this one has no job for it (`agent_hub.models.listnames`)
        if item.frame == BROWSER_LIVE_REF:
            self._read_live(item)  # the publisher's worker thread (agent_hub.stream.routes)
            return
        self._call(self._deliver, item)

    # --- bus callbacks (listener thread) ---

    def _on_event(self, appended: Appended) -> None:
        """A committed event. Its notification left after the commit (`agent_hub.events.notify`), so it may arrive
        before that of an earlier event of its scope, or that one may be lost. The `scope_seq` has no gap, and the head
        of a scope is held to the commit, so every smaller one is committed too: the listener reads what lies between
        its place in the scope and this event, in order, and ignores a notification it has passed. A stream drops
        everything at or below what it sent, so an event before the first one seen here can only be pulled."""
        org, scope, seq = appended.org_id, appended.scope_id, appended.scope_seq
        if org not in self._orgs:
            self._places.pop(org, None)  # a stream opened later reads the heads itself
            return
        places = self._places.setdefault(org, {})
        place = places.get(scope, Place(seq, seq - 1))
        if seq <= place.last:
            if seq < place.first:
                places[scope] = Place(0, place.last)  # the pull brings everything before it as well
                self._call(self._resync_scope, org, scope)
            return
        if seq - place.last > FILL_LIMIT:
            places[scope] = Place(0, seq)
            self._call(self._resync_scope, org, scope)
            return
        watching = self._watching
        spec = watched_kinds.BY_KIND.get(appended.kind)
        unwatched = spec is not None and appended.session_id not in watching.get(spec.param, frozenset())
        # a watched kind nobody here watches is not read: this event by its notification, one before it by `read_event`
        numbers = range(place.last + 1, seq if unwatched else seq + 1)
        found: list[LiveEvent | None] = []
        if numbers:
            with self.context.pool.connection() as connection:
                found = [read_event(connection, scope, number, watching) for number in numbers]
        for event in found:
            if event is not None:
                self._call(self._deliver_event, event)
        if unwatched or found[-1] is not None:
            places[scope] = Place(place.first, seq)

    def _on_message(self, message: BusMessage) -> None:
        if message.item.frame == LISTS_NAMED:
            # a write of a process without the jobs of the stored model lists: the jobs here compute what it names
            taker = TAKERS.get(LISTS_NAMED)
            if taker is not None and not message.oversized:
                taker(message.item.data)
            return
        if not message.oversized and message.item.frame == BROWSER_LIVE_REF:
            self._read_live(message.item)
            return
        if message.oversized:
            self._call(self._deliver_resync, message.item)
        elif (
            message.instance == NO_INSTANCE
            and message.item.frame == "notification"
            and "counted_at" not in message.item.data
        ):
            self._call(self._deliver, self._recounted(message.item))
        else:
            self._call(self._deliver, message.item)

    def _recounted(self, item: Published) -> Published:
        """A notification sent by the transaction that wrote its row (`agent_hub.stream.bus.tell`), with the unread
        count of the person as it is now and when it was counted: the transaction counted before its commit, without a
        row or a marking that committed beside it. A frame that says when it was counted never comes here, since every
        later message waits for this read. Read only where a stream of the person is open. One that cannot be read, or
        for which no connection is free within `RECOUNT_SECONDS`, leaves the count of the transaction."""
        if item.audience.id not in self.by_user:
            return item
        try:
            with self.context.pool.connection(timeout=RECOUNT_SECONDS) as connection:
                count, at = counted(connection, item.audience.id)
        except Exception:
            LOG.error("live bus: the unread count of a notification could not be read", exc_info=True)
            return item
        return replace(item, data={**item.data, "unread": count, "counted_at": at})

    def _on_gap(self) -> None:
        self._places.clear()
        self._call(self._gap)

    def _read_live(self, item: Published) -> None:
        """Read the frame a `BROWSER_LIVE_REF` names, only when a local stream watches the session (any thread but
        the event loop's)."""
        session = UUID(str(item.data["session_id"]))
        if session not in self._watching.get("browser", frozenset()):
            return
        with self.context.pool.connection() as connection:
            stored = browser.read_live(connection, session)
        if stored is not None:
            self._call(self._deliver_live, session, stored)

    # --- delivery (event-loop thread) ---

    def _browsers(self, audience: Audience) -> list[BrowserStream]:
        if audience.kind == "all":
            return [stream for streams in self.by_user.values() for stream in streams]
        table = self.by_org if audience.kind == "org" else self.by_user
        return list(table.get(audience.id, ()))

    def _deliver(self, item: Published) -> None:
        if item.frame == CLOSE_KEYS:
            keys = set(item.data.get("key_ids", ()))
            self._end_keys(keys, self._browsers(item.audience))
            return
        if item.audience.kind == "device":
            if item.frame in ("decertified", UNUSABLE):
                self._end_relayed(item.audience.id)
            if item.frame == UNUSABLE:
                return
            socket = self.devices.get(item.audience.id)
            if socket is None:
                return
            if item.frame != "events" or UNCONSUMED not in item.data:
                socket.offer(item.frame, item.data)
            elif not socket.self_pull:
                # a kind no device consumes: only a runner without `wait.self_pull` still waits for its hint, which
                # it gets without the internal field, as before (`UNCONSUMED`)
                socket.offer(item.frame, {key: value for key, value in item.data.items() if key != UNCONSUMED})
            return
        for stream in self._browsers(item.audience):
            stream.offer(item)

    def _deliver_live(self, session: UUID, stored: browser.Stored) -> None:
        """A stored frame to the streams watching the session, once per frame (a repeated reference of a frame that
        was already sent, or of a row replaced meanwhile by one that was sent, is dropped)."""
        if self._live_sent.get(session) == (stored.browser_id, stored.seq):
            return
        watchers = self.browser_watchers.get(session)
        if not watchers:
            return
        self._live_sent[session] = (stored.browser_id, stored.seq)
        chunk = live_bytes(session, stored.frame)
        for stream in list(watchers):
            stream.offer_live(session, chunk)

    def _deliver_event(self, item: LiveEvent) -> None:
        for stream in list(self.by_org.get(item.org_id, ())):
            stream.offer_event(item)

    def _resync_scope(self, org: UUID, scope: UUID) -> None:
        for stream in list(self.by_org.get(org, ())):
            if scope in stream.scopes:
                stream.resync("buffer_overflow")

    def _deliver_resync(self, item: Published) -> None:
        if item.audience.kind == "device":
            socket = self.devices.get(item.audience.id)
            if socket is not None:
                socket.offer("reconcile", {})
            return
        for stream in self._browsers(item.audience):
            stream.resync_for(item)

    def _gap(self) -> None:
        for streams in list(self.by_org.values()):
            for stream in list(streams):
                stream.resync("buffer_overflow")
        for socket in list(self.devices.values()):
            socket.offer("reconcile", {})
        TUNNELS.gap()
        self._ask_key_check()

    def _ask_key_check(self) -> None:
        """Have the keys of what is open here looked up: by the running check once more, or by a new one. So however
        many gaps there are, one check runs at a time, and the last lookup starts after the last gap."""
        self._keys_asked = True
        if not self._keys_checking:
            self._keys_checking = True
            self._spawn(self._check_keys(), KEYS_OWNER)

    @staticmethod
    def _end_keys(keys: set[str], streams: Sequence[BrowserStream]) -> None:
        """End those of the streams, and every screen here, that were opened with one of the keys."""
        for stream in streams:
            if stream.key_id in keys:
                stream.close()
        TUNNELS.close_keys(keys)

    async def _check_keys(self) -> None:
        """After a gap: end the streams and screens here whose key was revoked or whose session ended, since the
        `close_keys` frame of it may be lost. A lookup that fails is repeated until it succeeds or the hub stops. A
        screen that is not paired yet is checked at its pairing as well (`agent_hub.vnc.relay`), and a stream opened
        soon after a gap asks for a check of its own (`open_browser`)."""
        try:
            while self._keys_asked and not self.closing:
                self._keys_asked = False
                streams = [stream for found in self.by_user.values() for stream in found]
                keys = {stream.key_id for stream in streams} | {pair.key for pair in TUNNELS.pairs.values()}
                try:
                    ended = await asyncio.to_thread(ended_keys, self.context, {key for key in keys if key is not None})
                except Exception:
                    LOG.error("live service: the keys of the open streams could not be checked", exc_info=True)
                    self._keys_asked = True
                    await asyncio.sleep(KEYS_RETRY_SECONDS)
                    continue
                self._end_keys(ended, streams)
        finally:
            self._keys_checking = False

    # --- browser streams ---

    def _transaction(self, function: Callable[..., T], *args: Any, **kwargs: Any) -> T:
        with self.context.pool.connection() as connection, connection.transaction():
            return function(connection, *args, **kwargs)

    def _rights(self, connection: psycopg.Connection[Any], org: UUID, user: UUID, sessions: frozenset[UUID]) -> Any:
        scopes = readable_scopes(connection, org, user)
        watched = frozenset() if scopes is None else watchable(connection, org, sessions, scopes)
        return scopes, watched

    def _add(self, stream: BrowserStream) -> None:
        self.by_org.setdefault(stream.org, set()).add(stream)
        self.by_user.setdefault(stream.user_id, set()).add(stream)
        self._orgs = frozenset(self.by_org)
        for session in stream.browsers:
            self.browser_watchers.setdefault(session, set()).add(stream)
        self._snapshot()

    def _snapshot(self) -> None:
        self._watching = {"browser": frozenset(self.browser_watchers)}

    def abandon(self, stream: BrowserStream) -> None:
        """Forget a stream that was opened but will never be served (its route failed after `open_browser`)."""
        self._remove(stream)

    def _remove(self, stream: BrowserStream) -> None:
        for table, key in ((self.by_org, stream.org), (self.by_user, stream.user_id)):
            streams = table.get(key)
            if streams is not None:
                streams.discard(stream)
                if not streams:
                    del table[key]
        self._orgs = frozenset(self.by_org)
        self._unwatch(stream, stream.browsers)

    def _unwatch(self, stream: BrowserStream, sessions: frozenset[UUID]) -> None:
        """The stream no longer watches these browsers: a session nobody here watches any more loses its lease."""
        ended: set[UUID] = set()
        for session in sessions:
            watchers = self.browser_watchers.get(session)
            if watchers is None or stream not in watchers:
                continue
            watchers.discard(stream)
            if not watchers:
                del self.browser_watchers[session]
                self._live_sent.pop(session, None)
                ended.add(session)
        self._snapshot()
        if ended:
            self._spawn(self._sync(ended))

    def _spawn(self, work: Any, owner: str = LEASES_OWNER) -> None:
        # the work outlives the stream or request that started it: its statements count under `task <owner>`
        task = asyncio.get_running_loop().create_task(work, context=timing.owned_context("task", owner))
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)

    # --- watch leases (event-loop thread; agent_hub.stream.browser) ---

    def _wishes(self, sessions: set[UUID] | frozenset[UUID]) -> dict[UUID, int | None]:
        watchers = self.browser_watchers
        return {
            session: max(stream.query.browser_kbps for stream in watchers[session]) if session in watchers else None
            for session in sessions
        }

    def _leases(
        self, connection: psycopg.Connection[Any], wishes: dict[UUID, int | None], sweep: bool
    ) -> list[tuple[UUID, UUID]]:
        now = self.context.clock()
        hints = browser.write_leases(connection, self.instance, wishes, now)
        if sweep:  # serialized by `_lease_lock`: one sweep of this process at a time moves its position
            self._swept = browser.sweep(connection, now, self._swept)
        return hints

    def _write_leases(self, wishes: dict[UUID, int | None], sweep: bool) -> None:
        hints = self._transaction(self._leases, wishes, sweep)
        for session, device in hints:
            hint(device, browser.HINT, {"session_id": str(session)})

    async def _sync(self, sessions: set[UUID] | frozenset[UUID], *, sweep: bool = False) -> None:
        """Bring this process's leases of the sessions in line with its streams (serialized, so a lease is never
        written after the deletion that followed it)."""
        async with self._lease_lock:
            try:
                await asyncio.to_thread(self._write_leases, self._wishes(sessions), sweep)
            except Exception:
                LOG.error("live service: the watch leases could not be written", exc_info=True)

    async def _renew_loop(self) -> None:
        while True:
            await asyncio.sleep(self.renew_seconds)
            await self._sync(set(self.browser_watchers), sweep=True)

    async def open_browser(self, user_id: UUID, query: StreamQuery, key_id: str | None = None) -> BrowserStream:
        """Check the rights and the number of the user's open streams
        (`agent_hub.http.limits.MAX_STREAMS_PER_USER`), register the stream and queue its opening frames (`HubError`
        before streaming); `key_id` is the key that signed the request (its revocation ends the stream)."""
        if self.closing:
            raise HubError("unavailable")
        scopes, watched = await asyncio.to_thread(self._transaction, self._rights, query.org, user_id, query.sessions)
        if scopes is None or watched != query.sessions:
            raise HubError("not_found")
        if self.is_closing():  # the hub began to shut down during the read: never register after `close_all`
            raise HubError("unavailable")
        if len(self.by_user.get(user_id, ())) >= MAX_STREAMS_PER_USER:
            # counted with no await before `_add`; a closed connection ends its stream by the next heartbeat
            raise HubError("rate_limited", headers={"Retry-After": str(max(1, math.ceil(self.heartbeat_seconds)))})
        stream = BrowserStream(user_id, query, scopes, buffer=self.buffer, key_id=key_id, browsers=query.browsers)
        self._add(stream)
        if TUNNELS.missed():  # its key may have ended between the signature gate and a gap this stream was not open at
            self._ask_key_check()
        try:
            if query.browsers:
                await self._sync(query.browsers)
            opened = await asyncio.to_thread(
                self._transaction,
                opening,
                stream.stream_id,
                query,
                scopes=scopes,
                watching=stream.watching(),
                now=self.context.clock(),
            )
        except BaseException:
            self._remove(stream)
            raise
        stream.prime(opened)
        return stream

    async def _refresh(self, stream: BrowserStream) -> None:
        try:
            scopes, watched = await asyncio.to_thread(
                self._transaction, self._rights, stream.org, stream.user_id, stream.browsers
            )
        except Exception:
            LOG.error("stream %s: the rights could not be read again", stream.stream_id, exc_info=True)
            return
        lost = stream.browsers - watched
        stream.update_rights(scopes, stream.browsers & watched)
        if scopes is not None and lost:
            self._unwatch(stream, lost)

    async def browser_body(self, stream: BrowserStream) -> AsyncIterator[bytes]:
        """The bytes of an open stream: frames, a heartbeat comment every `heartbeat_seconds`, until it ends."""
        loop = asyncio.get_running_loop()
        beat = loop.time() + self.heartbeat_seconds
        try:
            while True:
                chunks = await stream.take(max(0.0, beat - loop.time()))
                if chunks:
                    yield b"".join(chunks)
                if stream.finished:
                    return
                if loop.time() >= beat:
                    yield HEARTBEAT
                    beat = loop.time() + self.heartbeat_seconds
                    stream.refresh = True
                if stream.refresh:
                    stream.refresh = False
                    await self._refresh(stream)
        finally:
            self._remove(stream)

    # --- device sockets ---

    async def run_device(
        self,
        websocket: WebSocket,
        device_id: UUID,
        features: Sequence[str] = (),
        *,
        name: str | None = None,
        runner: runner_version.Reported | None = None,
        host: str | None = None,
    ) -> None:
        """Serve one device socket from the upgrade to the disconnect (agent_hub.stream.ws); `features` are the
        capabilities the device announced (`agent_hub.device.features`), `name` the hardware name it proposed
        (`agent_hub.device.name_hint`), `host` its host name (`agent_hub.device.host_name`), `runner` the runner
        version it named (`agent_hub.device.runner_version`)."""
        if self.closing:
            await websocket.close(RESTART)
            return
        now = self._connect_time(device_id)
        connect = partial(presence.connect, features=features, name=name, host=host, runner=runner)
        try:
            if not await self._uncut(self._came(device_id, now, connect)):
                self._end_relayed(device_id)
                await websocket.close(POLICY)
                return
            if self.is_closing():  # the hub began to shut down during the write
                await websocket.close(RESTART)
                return
            await websocket.accept()
            previous = self.devices.get(device_id)
            if previous is not None and previous.connected_at > now:  # a newer connection was accepted first
                await websocket.close(POLICY)
                return
            self_pull = SELF_PULL in features
            socket = DeviceSocket(
                device_id, websocket, now, buffer=self.hint_buffer, self_pull=self_pull, clock=self._arrival
            )
            socket.run_relay = RUN_RELAY in features
            self.devices[device_id] = socket
            socket.offer("hello", {"hub_time": format_time(now)})
            if previous is not None:
                previous.close(POLICY)
            try:
                # a retirement or decertification between `_came` and the entry above sent its closing hint to no socket
                # (ADR-5845); one after this read finds the entry, so none leaves the device its connection. The `hello`
                # only waits in the queue until `_serve`, so a device that is refused here never gets it
                if device_id not in await asyncio.to_thread(self._transaction, presence.usable, [device_id]):
                    self._end_relayed(device_id)
                    await websocket.close(POLICY)
                    return
                await self._serve(socket, self.context.config.device_online_seconds)
            finally:
                if self.devices.get(device_id) is socket:
                    del self.devices[device_id]
        finally:  # also after a cancel during `_came`: its turn came first, so its row is there to end
            await self._uncut(self._left(device_id, now))

    def _uncut(self, work: Coroutine[Any, Any, T]) -> asyncio.Future[T]:
        """`work` in a task of its own, which goes on to its end however often its caller is cancelled; `end_channels`
        waits for it."""
        task = asyncio.create_task(work)
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)
        return asyncio.shield(task)

    async def _came(self, device_id: UUID, now: datetime, connect: Callable[..., bool | None]) -> bool:
        """Store the connection of `now` and announce it; False when the device may no longer be used (changed since the
        gate resolved the key). The device's turn holds the write and its announcement together, so the connections of a
        device are announced in the order of their commits, and each connect before its end (`_left`)."""
        adopted = Effects()
        async with self._turns.setdefault(device_id, asyncio.Lock()):
            window = self.context.config.device_online_seconds
            was_online = await asyncio.to_thread(
                self._transaction, connect, device_id, self.instance, now, window, effects=adopted
            )
            if was_online is None:
                return False
            # what the orders of a runner that starts to obey announce: the `session` frame of a wait (ADR-818 §7)
            adopted.flush()
            if was_online:  # the connection took the place of another one and may name another runner or host
                await asyncio.to_thread(presence.announce_renewed, device_id)
            else:
                await asyncio.to_thread(presence.announce_presence, device_id, True)
            return True

    async def _left(self, device_id: UUID, now: datetime) -> None:
        """End the connection of `now` and announce it; neither when its row is not there, was taken over or ended."""
        async with self._turns.setdefault(device_id, asyncio.Lock()):
            offline = await asyncio.to_thread(
                self._transaction, presence.disconnect, device_id, self.instance, now, self.context.clock()
            )
            if offline:
                await asyncio.to_thread(presence.announce_presence, device_id, False)

    def _connect_time(self, device_id: UUID) -> datetime:
        """The connection time of a new socket, strictly after the last one of the device in this process: it
        identifies the presence row of the socket (with the instance), so an old socket never ends a new row."""
        now = self.context.clock()
        last = self._connected.get(device_id)
        if last is not None and now <= last:
            now = last + timedelta(microseconds=1)
        self._connected[device_id] = now
        return now

    def _arrival(self) -> datetime:
        """The time of a heartbeat that arrives now. Its arrival shows that the hub is reachable, not its record, which
        may follow long after: a lease of a placed run is judged only after a whole lease of this (in memory)."""
        now = self.context.clock()
        runplace_store.served(now)
        return now

    async def _relayed(self, socket: DeviceSocket, frame: Any) -> bool:
        """Handle a `run.*` frame of a stream that goes through the relay process (`agent_hub.relay.paths`); False for
        one that belongs to the device sockets, whose handling is unchanged. With the switch `work_vm_anywhere` off the
        renewal of a stream of calls is refused like any end, and its reports are still taken."""
        kind = frame.get("type") if isinstance(frame, Mapping) else None
        if kind not in ("run.open", "run.renew", "run.began", "run.ended"):
            return False
        calls = kind != "run.open" or self.context.config.features.enabled(WORK_VM_ANYWHERE)
        kind, placement, phase, role = runstream.parse(frame, calls=calls)
        if kind == "run.ended":
            detail = relay_paths.ended(frame)
            known = None if self.relay is None else self.relay.ended(socket.device_id, placement, phase)
            if known is not None:
                if known.unrecorded:  # it was paired, only the word of its beginning got lost
                    await self._record(socket, "run_stream.connect", socket.device_id, placement, {"phase": phase})
                await self._record(socket, "run_stream.close", socket.device_id, placement, detail)
            return True
        if kind == "run.began":
            if self.relay is not None and self.relay.began(socket.device_id, placement, phase):
                await self._record(socket, "run_stream.connect", socket.device_id, placement, {"phase": phase})
            return True
        if kind == "run.renew":
            await self._renewed(socket, placement, phase, role)
            return True
        if kind != "run.open" or self.relay is None or not socket.run_relay:
            return False
        return await self._relayed_open(self.relay, socket, placement, phase, role)

    async def _relayed_open(
        self, relay: relay_paths.Paths, socket: DeviceSocket, placement: UUID, phase: str, role: str
    ) -> bool:
        """Admit an end that opens and send it to the relay; False when it joins on the device sockets, where it is
        then admitted and hinted as before."""
        if runstream.CHANNELS.holds(placement, phase):
            return False
        peer = await self._admitted_peer(socket.device_id, placement, phase, role, opening=False)
        if peer is None:
            runstream.CHANNELS.refuse(socket, placement, phase, role, "not_found")
            return True
        other = self.devices.get(peer)
        # the check ran in a thread: the peer may have joined on the device sockets meanwhile
        if runstream.CHANNELS.holds(placement, phase) or not relay.relayed(
            placement, phase, peer=None if other is None else other.run_relay
        ):
            return False
        sent = self._send_ticket(relay, socket, (placement, phase, role), peer=peer)
        if sent and phase == runstream.CALLS and role == "source":
            hint(peer, workstream.HINT, {"placement_id": str(placement)})
        return True

    @staticmethod
    def _send_ticket(
        relay: relay_paths.Paths,
        socket: DeviceSocket,
        end: tuple[UUID, str, str],
        *,
        peer: UUID | None = None,
        renewing: UUID | None = None,
    ) -> bool:
        """Send an admitted `end` (placement, phase, role) its ticket and remember it; neither when its socket takes no
        frame any more. One that leaves too many frames unread loses its socket, as for a refusal
        (`Channels.refuse`)."""
        if not socket.takes_data():
            if socket.close_code is None:
                raise runstream.FrameInvalid("refusals")
            return False
        return socket.offer_data(relay.frame(socket.device_id, *end, peer=peer, renewing=renewing))

    async def _renewed(self, socket: DeviceSocket, placement: UUID, phase: str, role: str) -> None:
        """Answer `run.renew`: the open end is admitted again and gets a fresh ticket; a refusal ends its stream. The
        target gets no hint, since it holds its end already."""
        peer = None
        if self.relay is not None:
            peer = await self._admitted_peer(socket.device_id, placement, phase, role, opening=False, renewing=True)
        if self.relay is None or peer is None:
            runstream.CHANNELS.refuse(socket, placement, phase, role, "not_found")
            return
        self._send_ticket(self.relay, socket, (placement, phase, role), renewing=peer)

    def _end_relayed(self, device: UUID) -> None:
        """End the relayed streams of a device that may no longer be used: the other end is told and leaves the relay.
        Called when the device is decertified, whether it is connected or not, and when its heartbeat or its connection
        finds it unusable, also one the signature gate refuses (`UNUSABLE`). An end that cannot be told ends with the
        other one's ticket."""
        if self.relay is None:
            return
        for peer, placement, phase, role in self.relay.peers(device):
            other = self.devices.get(peer)
            if other is not None:
                with contextlib.suppress(runstream.FrameInvalid):  # too many refusals wait there: the next end is told
                    runstream.CHANNELS.refuse(other, placement, phase, role, "not_found")

    async def _admit_run_end(self, device: UUID, placement: UUID, phase: str, role: str) -> bool:
        return await self._admitted_peer(device, placement, phase, role) is not None

    async def _admitted_peer(
        self, device: UUID, placement: UUID, phase: str, role: str, *, opening: bool = True, renewing: bool = False
    ) -> UUID | None:
        """The device of the other end when an end may join a placed run's stream, or a placed work VM's for the phase
        `calls`, else None; answered with the other ends that ask now (`_judged`). Never while the switch of the
        phase, `placed_test_runs` or `work_vm_anywhere`, is off (no statement).
        A source's end of `calls` that opens hints the target (`work.call`), whose runner then joins its end within the
        pairing time; the hint carries the placement's ID only."""
        calls = phase == runstream.CALLS
        if not self.context.config.features.enabled(WORK_VM_ANYWHERE if calls else PLACED_TEST_RUNS):
            return None
        peer = await self._ends.ask(EndAsked(device, placement, phase, role, renewing))
        if calls and peer is not None and role == "source" and opening:
            hint(peer, workstream.HINT, {"placement_id": str(placement)})
        return peer

    def _judged(self, ends: Sequence[EndAsked]) -> list[UUID | None]:
        """The peer of each end that may join, None for one that may not (`agent_hub.runplace.stream.admitted`,
        `agent_hub.workplace.stream.admitted`: one or two reads over the primary key each), in one transaction. The end
        of a device that may no longer be used joins nothing: the heartbeat that ends its socket may still wait."""
        return self._transaction(self._judge, ends)

    def _judge(self, connection: psycopg.Connection[Any], ends: Sequence[EndAsked]) -> list[UUID | None]:
        now = self.context.clock()
        usable = presence.usable(connection, [end.device for end in ends])
        peers: list[UUID | None] = []
        for device, placement, phase, role, renewing in ends:
            if device not in usable:
                peers.append(None)
                continue
            try:
                if phase == runstream.CALLS:
                    source, target = workstream.admitted(connection, device, placement, phase=phase, role=role, now=now)
                else:
                    found = runstream.admitted(
                        connection, device, placement, phase=phase, role=role, now=now, renewing=renewing
                    )
                    source, target = found.source, found.target
            except HubError:
                peers.append(None)
            else:
                peers.append(target if role == "source" else source)
        return peers

    def _write_rows(self, rows: Sequence[AuditRow], wait_ms: int) -> None:
        self._transaction(self._append_rows, rows, wait_ms)

    @staticmethod
    def _append_rows(connection: psycopg.Connection[Any], rows: Sequence[AuditRow], wait_ms: int) -> None:
        bound(connection, wait_ms)
        append_audits(connection, rows)

    async def _audit_run_stream(self, action: str, device: UUID, placement: UUID, detail: Any) -> None:
        """One audit row of a placed run's stream (`run_stream.connect`, `run_stream.close`), checked here and written
        soon after with the time of now (`agent_hub.stream.backlog.Rows`); the device is the actor and the attempt the
        target (a placed work VM's placement for the phase `calls`)."""
        entry = AuditRow(
            at=self.context.clock(),
            actor_kind="device",
            actor_id=device,
            action=action,
            result="ok",
            device_id=device,
            target_kind="work_placement" if detail.get("phase") == runstream.CALLS else "run_placement",
            target_id=str(placement),
            detail=dict(detail),
        )
        self._rows.add(prepare(entry))

    async def _record(self, socket: DeviceSocket, action: str, device: UUID, placement: UUID, detail: Any) -> None:
        """`_audit_run_stream` for a frame of `socket`, which is then read no further while too many rows wait."""
        socket.wrote_rows = True
        await self._audit_run_stream(action, device, placement, detail)

    async def _serve(self, socket: DeviceSocket, window: float) -> None:
        async def on_heartbeat(capacity: dict[str, Any], states: dict[str, str] | None, arrived: datetime) -> bool:
            result = await asyncio.to_thread(
                self._transaction,
                presence.heartbeat,
                socket.device_id,
                instance=self.instance,
                connected_at=socket.connected_at,
                now=arrived,  # a device that reports late is not fresher for it
                capacity=capacity,
                states=states,
                clock=self.context.clock,
            )
            if result.revoked:
                self._end_relayed(socket.device_id)
            if result.returned:  # the heartbeat cleared an offline time: the device is announced as after a connect
                await asyncio.to_thread(presence.announce_presence, socket.device_id, True)
            if result.capacity_changed:
                await asyncio.to_thread(presence.announce_capacity, socket.device_id)
            return result.current

        async def handle(frame: Any) -> None:
            if await self._relayed(socket, frame):
                return
            await runstream.CHANNELS.frame(
                socket,
                frame,
                admit=self._admit_run_end,
                audit=partial(self._record, socket),
                calls=self.context.config.features.enabled(WORK_VM_ANYWHERE),
            )

        async def on_frame(frame: Any) -> None:
            """An end that opens or renews waits for its admission beside the other streams of the device; the frames of
            one stream keep their order. A fragment never waits in memory: the socket is read no further before it."""
            runplace_store.served(self.context.clock())
            kind, key = frame.get("type"), (str(frame.get("placement")), str(frame.get("phase")))
            if kind == "run.data":
                await backlog.settled(key)
            if kind in ("run.open", "run.renew") or (kind != "run.data" and backlog.waits(key)):
                await backlog.add(key, partial(handle, frame))
            else:
                await handle(frame)
            if socket.wrote_rows:  # by this frame, or by one that waited; a socket that ends here loses none of them
                socket.wrote_rows = False
                await self._rows.room()

        backlog = Backlog(partial(work_failed, socket), kept=BEATS)
        sender = asyncio.create_task(socket.send_loop())
        receiver = asyncio.create_task(socket.receive_loop(window, on_heartbeat, on_frame, backlog))
        try:
            done, _ = await asyncio.wait({sender, receiver, backlog.broken}, return_when=asyncio.FIRST_COMPLETED)
        finally:
            # first, unless it ends with a code already: `left` waits for its audit rows, and an end the receiver joined
            # meanwhile would stay on a socket that sends nothing more
            socket.close(INTERNAL)
            await runstream.CHANNELS.left(socket, audit=self._audit_run_stream)
        if backlog.broken in done or (receiver in done and receiver.exception() is None):
            with contextlib.suppress(Exception):
                await asyncio.wait_for(asyncio.shield(sender), FLUSH_SECONDS)
        for task in (sender, receiver):
            task.cancel()
        await asyncio.gather(sender, receiver, return_exceptions=True)
        failures = [task.exception() for task in (sender, receiver) if not task.cancelled()]
        gone = any(isinstance(failure, WebSocketDisconnect) for failure in failures)
        for failure in failures:
            if failure is not None and not gone:
                LOG.error("device socket %s failed", socket.device_id, exc_info=failure)
                socket.close(INTERNAL)
        if socket.close_code is not None and not gone:
            with contextlib.suppress(Exception):
                await socket.websocket.close(socket.close_code)
        # what the device reported of its streams before it left is recorded first; its heartbeats would hold up the
        # word that it is offline, so they go on beside it (`end_channels`)
        go_on(self._beats, backlog)
        await backlog.drained(without=BEATS)


def service_of(app: FastAPI) -> StreamService | None:
    """The live service of a running app."""
    found = getattr(app.state, "stream", None)
    return found if isinstance(found, StreamService) else None


async def close_streams(app: FastAPI) -> None:
    """Close every stream and socket of the app before the server waits for its connections (shutdown)."""
    service = service_of(app)
    if service is not None:
        service.close_all()
