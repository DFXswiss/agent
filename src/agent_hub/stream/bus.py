"""The live bus between hub processes: PostgreSQL `LISTEN`/`NOTIFY` (00-overview.md section 4, 03-api.md section 5).

Every hub process runs one `Bus` with one dedicated autocommit connection that listens to four channels:

- `hub_events` (`agent_hub.events.notify.CHANNEL`): one message per committed event, sent by the bus of the process
  that stored it right after the commit (`send_events`; the storing transaction itself notifies only where no bus
  runs, `agent_hub.events.notify`); the payload names the event (`org_id`, `scope`, `scope_id`, `scope_seq`), the
  process reads it from `hub.event`. Every process, including the storing one, learns of every committed event this
  way; messages of one scope may overtake each other, which `agent_hub.stream.service` puts right.
- `hub_stream` (`STREAM_CHANNEL`): every other published frame and hint, as compact ASCII JSON
  `{"i": instance, "a": [audience kind, audience id], "f": frame, "d": data, "w": workgroup or null}`. A process
  delivers its own frames at once and skips its own messages on the bus (`i`). A frame whose text exceeds
  `NOTIFY_LIMIT` bytes (PostgreSQL allows 8000) travels as `{"i", "a", "f", "w", "r": true}` instead (without the
  data): the other processes send `resync {buffer_overflow}` to the browsers of that audience that would have
  received the frame (same filter: workgroup, monitoring flag) or `reconcile` to the device, and the receivers pull.
  A rare frame that must not be lost is sent by the transaction of its change (`tell`), with an empty `i`: every
  process delivers it, the sending one included.
- `hub_job_wake` (`JOB_CHANNEL`): the name of a wakeable job, whose next pass begins in every process
  (`agent_hub.jobs.wake`). A command, a process of its own without a bus, sends it inside its transaction (`wake_job`).
  A channel of its own, so a hub process of a release before it does not listen to it and receives nothing. The
  triggers that mark the totals of a release send `TOTALS_JOB` the same way, with the commit of the rare change that
  moves one (migration `20270101203000_release_total`), and those of a membership or an access `ORGANIZATIONS_JOB`
  (migration `20270102011540_attention_org_total`). So does the trigger that leaves the claim of a held pull request to
  `CLAIMS_JOB` (migration `20270102101500_core_pull_claim_due`). A gap wakes these three jobs as well.
- `hub_deliveries` (`DELIVERY_CHANNEL`): the content-free message `DELIVERY` for a committed webhook delivery of GitHub
  (`agent_hub.webhooks.store.announce`), sent like an event notification: by the bus of the process that stored it
  right after the commit, kept and sent again until it is out. Every process, the storing one included, calls
  `on_delivery` for it, which wakes its relay of the stored deliveries (`agent_hub.webhooks.jobs`), so a delivery is
  handed on when it is committed and not at the relay's next timed pass. A gap of this channel (a lost connection, a
  given-up queue) calls `on_delivery` as well; the relay's timed pass covers a process that was not listening at all.

Messages carry identifiers, metadata and items that are signed or encrypted end to end; never plaintext content.
Sending is asynchronous: `send` and `send_events` queue the text, a sender thread issues `pg_notify` in order over the
hub's pool. Its transactions store nothing and a notification does not survive a crash of the database anyway, so their
commits do not wait for the disk (`synchronous_commit` off for each alone, `NOTIFY_ALL`); and since no transaction that
stores an event notifies in a hub process, none holds the server's one lock of notifying commits while its own commit
goes to the disk (ADR-1191, #3300).
A batch that cannot be sent is logged. Its event notifications and its `close_keys` frames stay first in line and are
sent again (backoff 0.2 s doubling to 5 s) until they are out, since a listener learns of a stored event, and of a
revoked key, only this way; one that was sent after all arrives twice, which changes nothing. The other frames
and hints of the batch are dropped, as the hub never queues them for a receiver (03-api.md section 6.2). `stop`
sends what is queued; what is handed over later, or still unsent then, goes out on a connection of its own
(`_send_apart`); what that cannot send either is lost and logged. The next event of its scope closes the gap of a lost
event; the gap of a lost `close_keys` frame closes only when a process next checks its open keys (below).
The queue is bounded, and no caller ever waits for it: once more than `QUEUE_MAX` messages wait (a database out of
reach for long), they all give way to one `GAP` on `hub_events`. It is sent again like an event notification, and every
process that receives it, this one included, reports the gap (`on_gap`).
When the listening connection breaks, the bus reconnects (backoff 0.2 s doubling to 5 s) and reports the gap
(`on_gap`) as well: notifications sent meanwhile are lost. After a gap the process resyncs every local receiver and
checks the keys of its open streams and screens itself (`agent_hub.stream.service`).
"""

from __future__ import annotations

import contextlib
import json
import logging
import queue
import threading
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from typing import Any, cast
from uuid import UUID

import psycopg
from psycopg_pool import ConnectionPool

from agent_hub.events.notify import CHANNEL as EVENT_CHANNEL
from agent_hub.events.notify import Appended, parse
from agent_hub.http import timing
from agent_hub.jobs import wake
from agent_hub.stream.publish import CLOSE_KEYS, Audience, Published, check

LOG = logging.getLogger("agent_hub.stream")
STREAM_CHANNEL = "hub_stream"
JOB_CHANNEL = "hub_job_wake"
DELIVERY_CHANNEL = "hub_deliveries"
DELIVERY = "stored"
"""The one message of `DELIVERY_CHANNEL`: a webhook delivery is committed. It names none: the relay has its position."""
RELAY_JOB = "webhooks.relay"
"""The job a message of `DELIVERY_CHANNEL` wakes in every hub process (`agent_hub.webhooks.jobs`)."""
TOTALS_JOB = "release.totals"
"""The job the database wakes itself, by a trigger (`agent_hub.release.totals`): it looks again after every gap."""
ORGANIZATIONS_JOB = "attention.organizations"
"""Another job the database wakes itself (`agent_hub.attention.organizations`), and after every gap."""
CLAIMS_JOB = "pulls.claims"
"""The third job the database wakes itself (`agent_hub.pulls.claims`), and after every gap."""
NO_INSTANCE = ""
"""The sender of a frame a transaction sends (`tell`): no process delivered it itself, so none skips it."""
NOTIFY_LIMIT = 7900
POLL_SECONDS = 0.25
RECONNECT_MIN_SECONDS = 0.2
RECONNECT_MAX_SECONDS = 5.0
READY_TIMEOUT_SECONDS = 30.0
WAKE = ""  # the empty message: wakes listeners (stop), ignored by every process
GAP = "gap"  # on `EVENT_CHANNEL`: messages were given up, so every process resyncs its receivers
QUEUE_MAX = 10_000
"""The most messages that wait for the sender: at most about 80 MB (`NOTIFY_LIMIT` each), and far more than one request
publishes (a page that completes 50 tasks sends about 250)."""
_ENDS_KEYS = f'],"f":"{CLOSE_KEYS}",'  # how `encode` writes the frame type of a `close_keys` frame
_AUDIENCE_KINDS = frozenset({"org", "user", "device", "all"})
NOTIFY_ALL = (
    "SELECT pg_notify(m.channel, m.text)"
    " FROM (SELECT pg_catalog.set_config('synchronous_commit', 'off', true) OFFSET 0) s,"
    " (SELECT channel, text FROM unnest(%b::text[], %b::text[])"
    " WITH ORDINALITY AS q(channel, text, n) ORDER BY n) AS m"
)
"""The messages of one batch of the sender (at most 100), each with its channel, in one statement, in their order: one
round trip instead of one per message (ADR-1191: a page that completes 50 tasks sends about 250 frames). They are sent
in one transaction as before, so PostgreSQL delivers them at its commit, in this order. The arrays go in psycopg's
binary format (`%b`): its text format escapes every quote of every frame's JSON with a regular expression in Python."""


@dataclass(frozen=True)
class BusMessage:
    """One decoded message of `STREAM_CHANNEL`: a frame, or (`oversized`) the frame type and workgroup of a frame that
    was too large for a notification (its data is empty)."""

    instance: str
    item: Published
    oversized: bool = False


def _json(value: object) -> str:
    """Compact ASCII JSON (frames may carry numbers such as `cpu_ratio`, so not the canonical form of the crypto)."""
    return json.dumps(value, separators=(",", ":"), ensure_ascii=True, allow_nan=False)


def encode(instance: str, item: Published) -> str:
    """The bus text of a published frame (the resync form when the frame is too large for a notification)."""
    audience = [item.audience.kind, str(item.audience.id)]
    wg = None if item.wg_id is None else str(item.wg_id)
    text = _json({"i": instance, "a": audience, "f": item.frame, "d": dict(item.data), "w": wg})
    if len(text) <= NOTIFY_LIMIT:
        return text
    return _json({"i": instance, "a": audience, "f": item.frame, "w": wg, "r": True})


def _uuid(value: object) -> UUID:
    if not isinstance(value, str):
        raise ValueError("not a UUID")
    parsed = UUID(value)
    if str(parsed) != value:
        raise ValueError("not a canonical UUID")
    return parsed


def decode(text: str) -> BusMessage:
    """A message of `STREAM_CHANNEL` (`ValueError` for anything else)."""
    data = json.loads(text)
    if not isinstance(data, dict) or not isinstance(data.get("i"), str):
        raise ValueError("not a bus message")
    pair = data.get("a")
    if not isinstance(pair, list) or len(pair) != 2 or pair[0] not in _AUDIENCE_KINDS:
        raise ValueError("not a bus audience")
    audience = Audience(pair[0], _uuid(pair[1]))
    oversized = set(data) == {"i", "a", "f", "w", "r"} and data["r"] is True
    if not oversized and (set(data) != {"i", "a", "f", "d", "w"} or not isinstance(data["d"], dict)):
        raise ValueError("not a bus frame")
    if not isinstance(data["f"], str):
        raise ValueError("not a bus frame")
    wg = None if data["w"] is None else _uuid(data["w"])
    body = {} if oversized else cast(dict[str, Any], data["d"])
    item = Published(audience=audience, frame=data["f"], data=body, wg_id=wg)
    check(item)
    return BusMessage(data["i"], item, oversized)


def wake_job(connection: psycopg.Connection[Any], job: str) -> None:
    """Wake the wakeable job `job` in every hub process when the running transaction is committed, never on a rollback:
    for a command, a process of its own without a bus, that changes what the job works on (ADR-4753). The notification
    is part of the transaction, so it is never sent without the change nor the change made without it."""
    connection.execute("SELECT pg_notify(%s, %s)", (JOB_CHANNEL, job))


def tell(connection: psycopg.Connection[Any], item: Published) -> None:
    """Send a frame to the receivers of every hub process, this one included, when the running transaction is committed,
    never on a rollback: for a rare change whose frame must not be lost when the process stops right after the commit.
    The notification is part of the transaction, as in `wake_job`; a process that does not listen at that moment resyncs
    its receivers once it listens again (`on_gap`). The commit holds the server's one lock of notifying commits, also
    while it goes to the disk, so nothing a request writes often may use this (ADR-1191)."""
    tell_all(connection, [item])


def tell_all(connection: psycopg.Connection[Any], items: Sequence[Published]) -> None:
    """`tell` of many frames, in their order and in one statement however many they are (ADR-1191)."""
    for item in items:
        check(item)
    connection.execute(
        "SELECT pg_notify(%s, q.text) FROM unnest(%b::text[]) WITH ORDINALITY AS q(text, n) ORDER BY q.n",
        (STREAM_CHANNEL, [encode(NO_INSTANCE, item) for item in items]),
    )


Connect = Callable[..., psycopg.Connection[Any]]


class Bus:
    """The process's listener and sender threads (module docstring)."""

    def __init__(
        self,
        connect_kwargs: Mapping[str, Any],
        pool: ConnectionPool[psycopg.Connection[Any]],
        instance: str,
        *,
        on_event: Callable[[Appended], object],
        on_message: Callable[[BusMessage], object],
        on_gap: Callable[[], object],
        connect: Connect = psycopg.connect,
        on_delivery: Callable[[], object] | None = None,
    ) -> None:
        self._connect_kwargs = dict(connect_kwargs)
        self._pool = pool
        self.instance = instance
        self._own = '{"i":' + _json(instance) + ","
        """How every message this process sends begins (`encode` writes the instance first)."""
        self._on_event = on_event
        self._on_message = on_message
        self._on_gap = on_gap
        self._on_delivery = on_delivery
        self._connect = connect
        self._stop = threading.Event()
        self._ready = threading.Event()
        self._queue: queue.SimpleQueue[tuple[str, str] | None] = queue.SimpleQueue()
        """The messages to send, each with its channel; None ends the sender."""
        self._ending = threading.Lock()
        self._ended = False
        """Whether `stop` ended the queue: no event notification is queued behind its end. Read and set under `_ending`,
        which every caller that queues holds, so `_enqueue` alone empties an overfull queue."""
        self._threads: list[threading.Thread] = []
        self.listener_pid: int | None = None

    def start(self) -> None:
        """Start the listener and the sender."""
        # a new thread carries no context: the statements of each count under its own owner (agent_hub.http.timing)
        self._threads = [
            threading.Thread(
                target=timing.owned("thread", "live_bus.listen", self._listen), name="agent-hub-bus-listen", daemon=True
            ),
            threading.Thread(
                target=timing.owned("thread", "live_bus.send", self._send_loop), name="agent-hub-bus-send", daemon=True
            ),
        ]
        for thread in self._threads:
            thread.start()

    def wait_ready(self, timeout: float = READY_TIMEOUT_SECONDS) -> bool:
        """Block until the listener listens (True) or the timeout passed (False)."""
        return self._ready.wait(timeout)

    def stop(self, timeout: float = 5.0) -> None:
        """Stop both threads (queued messages are sent first); an empty notification wakes the listener."""
        self._stop.set()
        with self._ending:
            self._ended = True
            self._queue.put((STREAM_CHANNEL, WAKE))
            self._queue.put(None)
        for thread in self._threads:
            thread.join(timeout)
        self._threads = []

    def send(self, text: str) -> None:
        """Queue one message for `STREAM_CHANNEL`."""
        with self._ending:
            self._enqueue([(STREAM_CHANNEL, text)])

    def send_events(self, texts: Sequence[str]) -> None:
        """Queue the notifications of events that are committed, in their order (`agent_hub.db.pool.HubPool.carry`);
        once the bus stopped, the caller sends them itself (a pass of a job that outlived the hub's stop). The message
        `DELIVERY` among them, held by the transaction that stored a webhook delivery, goes to its own channel."""
        messages = [(DELIVERY_CHANNEL if text == DELIVERY else EVENT_CHANNEL, text) for text in texts]
        with self._ending:
            if not self._ended:
                self._enqueue(messages)
                return
        self._send_apart(messages)

    def _enqueue(self, messages: Sequence[tuple[str, str]]) -> None:
        """Queue messages (under `_ending`). When more than `QUEUE_MAX` wait then, all of them give way to one `GAP`.
        The events, deliveries and revocations given up are committed already, so what each process reads after the gap
        holds them. After the stop the queue only empties: nothing is given up."""
        for message in messages:
            self._queue.put(message)
        if self._ended or self._queue.qsize() <= QUEUE_MAX:
            return
        given_up = 0
        with contextlib.suppress(queue.Empty):
            while True:
                self._queue.get_nowait()
                given_up += 1
        self._queue.put((EVENT_CHANNEL, GAP))
        LOG.error("live bus: %d unsent message(s) given up; every process resyncs its receivers instead", given_up)

    def _send_loop(self) -> None:
        kept: list[tuple[str, str]] = []  # the event notifications and `close_keys` frames of a batch that failed
        delay = RECONNECT_MIN_SECONDS
        while True:
            batch = kept
            if not batch:
                first = self._queue.get()
                if first is None:
                    return
                batch = [first]
            with contextlib.suppress(queue.Empty):
                while len(batch) < 100:
                    following = self._queue.get_nowait()
                    if following is None:
                        self._queue.put(None)
                        break
                    batch.append(following)
            if self._send(batch):
                kept, delay = [], RECONNECT_MIN_SECONDS
                continue
            kept = [message for message in batch if message[0] != STREAM_CHANNEL or _ENDS_KEYS in message[1]]
            if not kept:
                continue  # nothing waits, so the next message kept is still sent again after the shortest wait
            if self._stop.wait(delay):
                self._send_apart(kept)
                kept = []
            delay = min(delay * 2, RECONNECT_MAX_SECONDS)

    def _send(self, batch: Sequence[tuple[str, str]]) -> bool:
        """Send one batch over the pool; False, with the failure logged, when that did not work."""
        try:
            with self._pool.connection() as connection:
                channels, texts = [channel for channel, _ in batch], [text for _, text in batch]
                connection.execute(NOTIFY_ALL, (channels, texts))
        except Exception:
            LOG.error("live bus: %d message(s) could not be sent", len(batch), exc_info=True)
            return False
        return True

    def _send_apart(self, messages: Sequence[tuple[str, str]]) -> None:
        """Send messages the sender no longer takes, on a connection of their own: the bus is stopping, and the pool
        may be closing. Its statement, the commit included (autocommit), is timed as those of the pool
        (`timing.TimedCursor`). When this fails too, the messages are lost and logged."""
        kwargs = {**self._connect_kwargs, "autocommit": True, "cursor_factory": timing.TimedCursor}
        try:
            with self._connect(**kwargs) as connection:
                channels, texts = [channel for channel, _ in messages], [text for _, text in messages]
                connection.execute(NOTIFY_ALL, (channels, texts))
        except Exception:
            LOG.error("live bus: %d message(s) are lost at the stop", len(messages), exc_info=True)

    def _dispatch(self, channel: str, payload: str) -> None:
        if payload == WAKE:
            return
        try:
            if channel == DELIVERY_CHANNEL:
                self._delivered()
                return
            if channel == EVENT_CHANNEL:
                if payload == GAP:
                    self._gap()
                    return
                self._on_event(parse(payload))
                return
            if channel == JOB_CHANNEL:
                wake(payload)
                return
            if payload.startswith(self._own):
                return  # a message of this process, which delivered it at once: skipped before it is parsed
            message = decode(payload)
            if message.instance != self.instance:
                self._on_message(message)
        except Exception:
            LOG.error("live bus: a %s notification was not handled", channel, exc_info=True)

    def _delivered(self) -> None:
        """A webhook delivery is committed, or one may have been while nobody listened (`_gap`)."""
        if self._on_delivery is not None:
            self._on_delivery()

    def _gap(self) -> None:
        """Notifications were lost: the receivers resync (`on_gap`), the relay looks for deliveries and the jobs
        `TOTALS_JOB`, `ORGANIZATIONS_JOB` and `CLAIMS_JOB` for marks."""
        try:
            self._on_gap()
        finally:
            wake(TOTALS_JOB)
            wake(ORGANIZATIONS_JOB)
            wake(CLAIMS_JOB)
            self._delivered()

    def _listen(self) -> None:
        delay = RECONNECT_MIN_SECONDS
        listened = False
        while not self._stop.is_set():
            try:
                with self._connect(**self._connect_kwargs, autocommit=True) as connection:
                    connection.execute(f"LISTEN {EVENT_CHANNEL}")
                    connection.execute(f"LISTEN {STREAM_CHANNEL}")
                    connection.execute(f"LISTEN {JOB_CHANNEL}")
                    connection.execute(f"LISTEN {DELIVERY_CHANNEL}")
                    self.listener_pid = connection.info.backend_pid
                    if listened:
                        self._gap()
                    listened = True
                    delay = RECONNECT_MIN_SECONDS
                    self._ready.set()
                    while not self._stop.is_set():
                        for notification in connection.notifies(timeout=POLL_SECONDS):
                            self._dispatch(notification.channel, notification.payload)
                            # `notifies` waits out its whole timeout, also after a notification: the wake of `stop`
                            # ends the wait at once instead of after up to POLL_SECONDS
                            if self._stop.is_set():
                                break
            except Exception:
                LOG.error("live bus: the listening connection failed; reconnecting", exc_info=True)
                self._stop.wait(delay)
                delay = min(delay * 2, RECONNECT_MAX_SECONDS)
