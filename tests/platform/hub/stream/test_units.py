"""U-HUB-stream (units): the per-stream state machine (held-back frames, overflow, filters, closing), the device
socket queue, the sender batches of the bus and the service's edges (not started, closed loop, missing event,
failing opening or heartbeat, an app without a live service)."""

from __future__ import annotations

import asyncio
import contextvars
import json
import threading
import uuid
from collections.abc import Awaitable, Callable, Iterator
from contextlib import contextmanager
from dataclasses import replace
from datetime import datetime
from typing import Any, cast

import httpx
import pytest
from fastapi import FastAPI
from websockets.exceptions import InvalidStatus

from agent_hub.auth.keys import ANONYMOUS, ResolvedKey
from agent_hub.errors import HubError
from agent_hub.events import notify
from agent_hub.events.notify import Appended
from agent_hub.stream import bus as bus_module
from agent_hub.stream import presence, sse
from agent_hub.stream import service as service_module
from agent_hub.stream.bus import Bus, BusMessage
from agent_hub.stream.publish import Audience, MemoryPublisher, Published, current_publisher, set_publisher
from agent_hub.stream.service import StreamService, close_streams, service_of
from agent_hub.stream.sse import BrowserStream, LiveEvent, Opening, StreamQuery
from agent_hub.stream.ws import DeviceSocket
from agent_hub.vnc.relay import TUNNELS
from tests.platform.hub.conftest import FIXED_NOW, HubHarness
from tests.platform.hub.events.support import Scene
from tests.platform.hub.stream.support import LiveHub, Refused, browser_key, wait_for

ORG = uuid.UUID("01a20000-0000-7000-8000-000000000001")
WG = uuid.UUID("01a20000-0000-7000-8000-000000000002")
USER = uuid.UUID("01a20000-0000-7000-8000-000000000003")
SESSION = uuid.UUID("01a20000-0000-7000-8000-000000000004")
EVENT = {"header": {}, "ct": "", "sig": ""}


def _stream(
    *, monitoring: bool = False, buffer: int = 10, watched: frozenset[uuid.UUID] = frozenset()
) -> BrowserStream:
    query = StreamQuery(ORG, {}, monitoring, browsers=watched)
    return BrowserStream(USER, query, frozenset({ORG, WG}), buffer=buffer, browsers=watched)


def _event(seq: int, *, scope: uuid.UUID = WG, kind: str = "session.output", org: uuid.UUID = ORG) -> LiveEvent:
    return LiveEvent(org, scope, seq, kind, SESSION, EVENT)


def _frames(stream: BrowserStream) -> list[str]:
    chunks = asyncio.run(stream.take(0.01))
    return [chunk.split(b"\n", 1)[0].decode() for chunk in chunks]


def test_frames_before_the_opening_are_held_back_and_filtered() -> None:
    stream = _stream()
    stream.offer_event(_event(3))
    stream.offer_event(_event(5))
    stream.offer(Published(Audience("user", USER), "wraps", {}))
    stream.prime(Opening([b"event: hello\ndata: {}\n\n"], {ORG: 0, WG: 4}))
    assert _frames(stream) == ["event: hello", "event: event", "event: wraps"]  # seq 3 was below the head
    assert stream.sent[WG] == 5


def test_held_back_overflow_and_resync_before_the_opening() -> None:
    stream = _stream(buffer=2)
    for seq in range(1, 4):
        stream.offer_event(_event(seq))
    stream.prime(Opening([], {WG: 0}))
    assert _frames(stream) == ["event: resync", "event: event"]
    early = _stream()
    early.resync("buffer_overflow")
    early.prime(Opening([], {}))
    assert _frames(early) == ["event: resync"]


def test_event_filters() -> None:
    stream = _stream(watched=frozenset({SESSION}))
    stream.prime(Opening([], {WG: 2}))
    stream.offer_event(_event(3, org=uuid.UUID(int=9)))  # another org
    stream.offer_event(_event(3, scope=uuid.UUID(int=8)))  # unreadable scope
    stream.offer_event(_event(2))  # already sent
    stream.offer_event(_event(3, kind="browser.action"))
    other = LiveEvent(ORG, WG, 4, "browser.action", uuid.UUID(int=7), EVENT)
    stream.offer_event(other)  # not watched
    stream.offer_event(LiveEvent(ORG, WG, 5, "browser.action", None, EVENT))
    assert _frames(stream) == ["event: browser_action"]
    assert stream.watching() == {"browser": frozenset({SESSION})}


def test_published_filters_and_closing() -> None:
    stream = _stream()
    stream.prime(Opening([], {}))
    stream.offer(Published(Audience("org", ORG), "metrics", {"samples": []}))  # no monitoring flag
    stream.offer(Published(Audience("org", ORG), "task", {"wg_id": 7}))  # not a workgroup ID: org-wide
    stream.offer(Published(Audience("org", ORG), "operation", {"wg_id": str(uuid.UUID(int=8))}))  # unreadable
    stream.offer(Published(Audience("org", ORG), "notification", {"wg_id": str(uuid.UUID(int=8))}))
    assert _frames(stream) == ["event: notification"]  # a row without a workgroup reaches nobody
    stream.close()
    stream.close("hub_restart")  # already closed: nothing more
    stream.offer(Published(Audience("org", ORG), "log", {}))
    assert stream.finished
    assert _frames(stream) == []
    assert asyncio.run(_stream().take(0.01)) == []


def test_device_socket_queue() -> None:
    socket = DeviceSocket(USER, None, FIXED_NOW, buffer=2)  # type: ignore[arg-type]
    socket.close(1008)
    socket.close(1012)
    assert socket.close_code == 1008
    socket.offer("reconcile", {})
    assert not socket._hints


def test_receive_loop_stops_when_the_socket_is_closed_meanwhile() -> None:
    frame = {
        "type": "heartbeat",
        "capacity": dict.fromkeys(("vm_memory_budget_mib", "vm_memory_used_mib", "pool_ready"), 0),
        "sessions": [{"session_id": str(SESSION), "state": "working"}],
        "vms": [],
    }

    class Socket:
        async def receive(self) -> dict[str, Any]:
            return {"type": "websocket.receive", "text": json.dumps(frame)}

    device = DeviceSocket(USER, Socket(), FIXED_NOW)  # type: ignore[arg-type]

    named: list[tuple[dict[str, str] | None, datetime]] = []

    async def on_heartbeat(_capacity: dict[str, int], states: dict[str, str] | None, arrived: datetime) -> bool:
        named.append((states, arrived))
        device.close(1012)
        return True

    device.clock = lambda: FIXED_NOW
    asyncio.run(device.receive_loop(1.0, on_heartbeat))
    assert device.close_code == 1012
    assert named == [({str(SESSION): "working"}, FIXED_NOW)]  # what the frame named, for the watchdog


def test_sender_batches(monkeypatch: pytest.MonkeyPatch) -> None:
    sent: list[int] = []

    statements: list[str] = []
    messages: list[tuple[str, str]] = []

    class Connection:
        def execute(self, query: str, params: tuple[list[str], list[str]]) -> None:
            # one statement per batch (`NOTIFY_ALL`), its messages in their order, each with its channel
            statements.append(query)
            messages.extend(zip(*params, strict=True))
            sent.extend(1 for _ in params[1])

    class Pool:
        def __init__(self) -> None:
            self.batches: list[int] = []

        @contextmanager
        def connection(self) -> Iterator[Connection]:
            before = len(sent)
            yield Connection()
            self.batches.append(len(sent) - before)

    pool = Pool()
    bus = Bus({}, pool, "me", on_event=print, on_message=print, on_gap=print)  # type: ignore[arg-type]
    for index in range(150):
        bus.send(str(index))
    bus._queue.put(None)
    bus._send_loop()
    assert pool.batches == [100, 50]
    bus.send("late")
    bus._queue.put(None)
    bus.send("after the end")
    bus._send_loop()
    assert pool.batches == [100, 50, 1, 1]  # everything queued before the stop is still sent
    assert statements == [bus_module.NOTIFY_ALL] * 4
    assert bus_module.WAKE == ""
    messages.clear()
    bus.send("a frame")
    bus.send_events(["an event", "the next one"])
    bus.send("another frame")
    bus._queue.put(None)
    bus._send_loop()
    stream, events = bus_module.STREAM_CHANNEL, notify.CHANNEL
    assert messages == [
        (stream, "a frame"),
        (events, "an event"),
        (events, "the next one"),
        (stream, "another frame"),
    ]


def test_the_events_of_a_failed_batch_are_sent_again_first(monkeypatch: pytest.MonkeyPatch) -> None:
    """A batch that fails keeps its event notifications, in their order and before what follows, until one gets
    through; its frames are dropped. The waits double, up to their bound, and start anew after a success; a failed
    batch of frames alone waits for nothing and lengthens no wait."""
    sent: list[list[str]] = []
    waits: list[float] = []
    failures = [True, True, True, False, True, False]

    class Pool:
        @contextmanager
        def connection(self) -> Iterator[Any]:
            if failures.pop(0):
                raise RuntimeError("no connection")
            yield self

        def execute(self, _query: str, params: tuple[list[str], list[str]]) -> None:
            sent.append(params[1])
            bus._queue.put(None)

    monkeypatch.setattr(bus_module, "RECONNECT_MAX_SECONDS", 0.3)
    bus = Bus({}, cast(Any, Pool()), "me", on_event=print, on_message=print, on_gap=print)

    def wait(delay: float) -> bool:
        waits.append(delay)
        if len(waits) == 2:
            bus.send("the next frame")
            bus.send_events(["the third"])
        return False

    monkeypatch.setattr(bus._stop, "wait", wait)
    bus.send("a frame alone")
    bus._queue.put(None)
    bus._send_loop()
    assert (failures, waits) == ([True, True, False, True, False], [])
    bus.send("a frame")
    bus.send_events(["the first", "the second"])
    bus._send_loop()
    assert sent == [["the first", "the second", "the next frame", "the third"]]
    bus.send_events(["the fourth"])
    bus._send_loop()
    assert sent[1:] == [["the fourth"]]
    assert waits == [0.2, 0.3, 0.2]


def test_a_revocation_outlives_failed_batches_also_after_the_queue_overflowed(monkeypatch: pytest.MonkeyPatch) -> None:
    """A `close_keys` frame is sent again like an event notification, also one that joins a batch kept from before the
    queue gave way to a gap; at the stop it goes out on its own channel."""
    sent: list[list[tuple[str, str]]] = []
    waits: list[float] = []
    revoked = bus_module.encode("me", Published(Audience("user", USER), "close_keys", {"key_ids": ["a key"]}))
    keys, gap = (bus_module.STREAM_CHANNEL, revoked), (notify.CHANNEL, bus_module.GAP)

    class Pool:
        @contextmanager
        def connection(self) -> Iterator[Any]:
            if len(waits) < 2:
                raise RuntimeError("no connection")
            yield self

        def execute(self, _query: str, params: tuple[list[str], list[str]]) -> None:
            sent.append(list(zip(*params, strict=True)))
            bus._queue.put(None)

    monkeypatch.setattr(bus_module, "QUEUE_MAX", 3)
    bus = Bus({}, cast(Any, Pool()), "me", on_event=print, on_message=print, on_gap=print)

    def wait(delay: float) -> bool:
        waits.append(delay)
        if len(waits) == 1:
            bus.send_events(["the second", "the third", "the fourth", "the fifth"])  # more than may wait
            bus.send(revoked)
        return False

    monkeypatch.setattr(bus._stop, "wait", wait)
    bus.send_events(["the first"])
    bus._send_loop()
    assert sent == [[(notify.CHANNEL, "the first"), gap, keys]]
    assert len(waits) == 2  # the batch with the gap and the revocation failed once more in between
    waits.clear()
    apart: list[Any] = []
    monkeypatch.setattr(bus._stop, "wait", lambda _delay: True)
    monkeypatch.setattr(bus, "_send_apart", apart.append)
    bus.send(revoked)
    bus._queue.put(None)
    bus._send_loop()
    assert apart == [[keys]]


def test_a_message_of_this_process_is_skipped_before_it_is_parsed() -> None:
    """The listener skips a message this process sent (it delivered it at once) by the start `encode` gives it, before
    parsing it; one of this instance in another form is still skipped after parsing, and one of another instance is
    delivered."""
    delivered: list[BusMessage] = []
    bus = Bus({}, None, "me", on_event=print, on_message=delivered.append, on_gap=print)  # type: ignore[arg-type]
    item = Published(audience=Audience("org", uuid.UUID("0193002d-0000-7000-8000-000000000001")), frame="task", data={})
    own, other = bus_module.encode("me", item), bus_module.encode("other", item)
    assert own.startswith(bus._own)
    bus._dispatch(bus_module.STREAM_CHANNEL, own)
    bus._dispatch(bus_module.STREAM_CHANNEL, json.dumps(json.loads(own)))  # the same message with spaces
    assert delivered == []
    bus._dispatch(bus_module.STREAM_CHANNEL, other)
    assert [message.instance for message in delivered] == ["other"]


def test_a_delivery_and_a_gap_wake_the_relay_of_the_stored_deliveries() -> None:
    """`hub_deliveries` calls `on_delivery`, whatever its text; a gap of the bus does too, after the receivers' resync
    and also when that fails, since a delivery may have been committed while nobody listened. Without `on_delivery`
    (a bus of a test) the channel does nothing."""
    calls: list[str] = []
    bus = Bus(
        {},
        cast(Any, None),
        "me",
        on_event=print,
        on_message=print,
        on_gap=lambda: calls.append("gap"),
        on_delivery=lambda: calls.append("delivery"),
    )
    bus._dispatch(bus_module.DELIVERY_CHANNEL, bus_module.DELIVERY)
    bus._dispatch(bus_module.DELIVERY_CHANNEL, bus_module.WAKE)
    assert calls == ["delivery"]
    bus._dispatch(notify.CHANNEL, bus_module.GAP)
    assert calls == ["delivery", "gap", "delivery"]

    def failing() -> None:
        raise RuntimeError("no resync")

    bus._on_gap = failing
    bus._dispatch(notify.CHANNEL, bus_module.GAP)  # logged, and the relay is woken all the same
    assert calls == ["delivery", "gap", "delivery", "delivery"]
    plain = Bus({}, cast(Any, None), "me", on_event=print, on_message=print, on_gap=lambda: calls.append("plain"))
    plain._dispatch(bus_module.DELIVERY_CHANNEL, bus_module.DELIVERY)
    plain._dispatch(notify.CHANNEL, bus_module.GAP)
    assert calls[4:] == ["plain"]
    # what a storing transaction held goes to the channel of its kind, in its order
    plain.send_events(["an event", bus_module.DELIVERY])
    queued = [plain._queue.get_nowait(), plain._queue.get_nowait()]
    assert queued == [(notify.CHANNEL, "an event"), (bus_module.DELIVERY_CHANNEL, bus_module.DELIVERY)]


def test_the_wake_of_stop_ends_the_listeners_wait_at_once() -> None:
    """`notifies(timeout=...)` waits out its whole timeout, also after a notification arrived: the listener leaves it
    after the notification that finds the stop set (the wake of `stop`), so a hub stops without waiting out
    POLL_SECONDS (each hub test's teardown waited about 0.25 s for it)."""
    received: list[BusMessage] = []
    waited: list[float] = []
    frame = bus_module.encode("other", Published(Audience("org", ORG), "task", {}))

    class Connection:
        info = type("Info", (), {"backend_pid": 7})()

        def __enter__(self) -> Connection:
            return self

        def __exit__(self, *_exc: object) -> None:
            return None

        def execute(self, _statement: str) -> None:
            return None

        def notifies(self, *, timeout: float) -> Iterator[Any]:
            yield type("Notify", (), {"channel": bus_module.STREAM_CHANNEL, "payload": frame})()
            bus._stop.set()
            yield type("Notify", (), {"channel": bus_module.STREAM_CHANNEL, "payload": bus_module.WAKE})()
            waited.append(timeout)  # the rest of the timeout: never reached

    bus = Bus(
        {},
        cast(Any, None),
        "me",
        on_event=print,
        on_message=received.append,
        on_gap=print,
        connect=cast(Any, lambda **_kwargs: Connection()),
    )
    bus._listen()
    assert [message.item.frame for message in received] == ["task"]
    assert waited == []


def test_memory_publisher_clear() -> None:
    fake = MemoryPublisher()
    previous = set_publisher(fake)
    try:
        assert current_publisher() is fake
        fake.publish(Published(Audience("org", ORG), "task", {}))
        fake.clear()
        assert fake.items() == []
    finally:
        set_publisher(previous)


def test_service_edges(hub: HubHarness, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture) -> None:
    service = StreamService(hub.app.state.hub)
    item = Published(Audience("org", ORG), "task", {})
    service.publish(item)  # not started: no loop, nothing delivered here
    closed = asyncio.new_event_loop()
    closed.close()
    service.loop = closed
    service.publish(item)  # the loop closed meanwhile: dropped
    service._orgs = frozenset({ORG})
    service._on_event(Appended(ORG, "org", ORG, 999))  # no such event
    service._remove(_stream())  # never registered
    monkeypatch.setattr(Bus, "wait_ready", lambda _self, timeout=0: False)

    async def cycle() -> None:
        await service.start()
        await service.stop()

    asyncio.run(cycle())
    assert "not listening yet" in caplog.text
    assert service_of(FastAPI()) is None
    asyncio.run(close_streams(FastAPI()))


def test_the_listener_restores_the_order_of_a_scope(hub: HubHarness, monkeypatch: pytest.MonkeyPatch) -> None:
    """Notifications leave after the commits, so they may overtake each other or be missing: the streams get every
    event of a scope once and in order all the same, or a resync for what can only be pulled."""
    service = StreamService(hub.app.state.hub)
    got: list[Any] = []
    missing: set[int] = set()
    asked: list[int] = []

    def read(_connection: Any, scope: uuid.UUID, seq: int, watching: sse.Watching) -> LiveEvent | None:
        assert watching is service._watching
        asked.append(seq)
        return None if seq in missing else _event(seq, scope=scope)

    def call(function: Any, *args: Any) -> None:
        got.append(args[0].scope_seq if function == service._deliver_event else "resync")

    monkeypatch.setattr(service_module, "read_event", read)
    monkeypatch.setattr(service, "_call", call)

    def arrive(*seqs: int, kind: str = "session.output") -> list[Any]:
        got.clear()
        for seq in seqs:
            service._on_event(Appended(ORG, "wg", WG, seq, kind, SESSION))
        return list(got)

    assert arrive(5) == []  # no stream of the organization here
    service._orgs = frozenset({ORG})
    assert arrive(7, 8) == [7, 8]
    assert arrive(8, 7) == []  # a repetition
    assert arrive(11, 9, 10) == [9, 10, 11]  # 11 overtook two
    assert arrive(12, kind="browser.action") == []  # nobody here watches it: passed without a read
    assert arrive(13) == [13]
    assert arrive(15, kind="browser.action") == [14]  # 14 is missing: read, 15 itself is not
    assert asked == [7, 8, 9, 10, 11, 13, 14]
    missing.add(16)
    assert arrive(16) == []  # not found: the place stays, and the next event looks again
    missing.clear()
    assert arrive(17) == [16, 17]
    assert arrive(6) == ["resync"]  # before the first one seen here: the streams have passed it
    assert arrive(6, 5) == []  # that pull brought everything before it
    far = 17 + service_module.FILL_LIMIT + 1
    assert arrive(far, far + 1, far - 1) == ["resync", far + 1]
    service._on_gap()
    assert got[-1] == "resync"
    assert arrive(3) == [3]  # a new start after a lost connection
    service._orgs = frozenset()
    assert arrive(4) == []
    assert service._places == {}


def test_gaps_during_a_check_of_the_keys_lead_to_one_more_check(
    hub: HubHarness, monkeypatch: pytest.MonkeyPatch
) -> None:
    """However many gaps there are, one check of the open keys runs at a time, and the last one starts after the last
    gap, also while lookups fail; a hub that stops ends the repetition."""
    service = StreamService(hub.app.state.hub)
    monkeypatch.setattr(service_module, "KEYS_RETRY_SECONDS", 0.01)
    monkeypatch.setattr(TUNNELS, "gap_at", None)  # the gaps of this test end with it
    going, asked, release = [0], [0], threading.Event()
    failures = [RuntimeError("no connection")]

    def look_up(_context: Any, _keys: Any) -> set[str]:
        asked[0] += 1
        going[0] += 1
        try:
            assert going[0] == 1
            assert release.wait(10)
            if failures:
                raise failures.pop()
            return set()
        finally:
            going[0] -= 1

    monkeypatch.setattr(service_module, "ended_keys", look_up)

    async def ended(tasks: int) -> None:
        assert len(service._tasks) == tasks
        await asyncio.wait_for(asyncio.gather(*service._tasks), 10)

    async def main() -> None:
        service._gap()
        while not asked[0]:
            await asyncio.sleep(0.005)
        for _ in range(5):
            service._gap()
        release.set()
        await ended(1)
        assert asked[0] == 2  # the failed one, and one for the five gaps during it
        service._gap()  # a gap after the check: a new one
        await ended(1)
        assert asked[0] == 3
        failures.extend(RuntimeError("no connection") for _ in range(1000))
        service._gap()
        while asked[0] < 6:
            await asyncio.sleep(0.005)
        service.closing = True
        await ended(1)
        assert failures

    asyncio.run(main())
    assert not service._keys_checking


def test_gaps_during_a_successful_check_lead_to_one_more_with_the_keys_open_then(
    hub: HubHarness, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The gaps during a lookup that succeeds are not forgotten: exactly one more lookup takes the keys open by then,
    and ends the stream of one that ended meanwhile."""
    service = StreamService(hub.app.state.hub)
    monkeypatch.setattr(TUNNELS, "gap_at", None)  # the gaps and the ended key of this test end with it
    monkeypatch.setattr(TUNNELS, "ended", {})
    first, late = _stream(), _stream()
    first.key_id, late.key_id = "agent.first", "agent.late"
    service.by_user[USER] = {first}
    asked: list[set[str]] = []
    release = threading.Event()

    def look_up(_context: Any, keys: Any) -> set[str]:
        asked.append(set(keys))
        assert release.wait(10)
        return set(keys) & {"agent.late"}

    monkeypatch.setattr(service_module, "ended_keys", look_up)

    async def main() -> None:
        service._gap()
        async with asyncio.timeout(10):
            while not asked:
                await asyncio.sleep(0.005)
        service.by_user[USER].add(late)
        for _ in range(3):
            service._gap()
        release.set()
        await asyncio.wait_for(asyncio.gather(*service._tasks), 10)

    asyncio.run(main())
    assert asked == [{"agent.first"}, {"agent.first", "agent.late"}]
    assert (first.finished, late.finished) == (False, True)


def test_only_a_refusal_of_the_key_itself_ends_what_it_opened(hub: HubHarness) -> None:
    """A key counts as ended when its resolver does not know it, or refuses it as revoked or expired; another error is
    no answer about the key, so the lookup fails and is repeated."""

    def resolve(_context: Any, key: str) -> Any:
        if key == "agent.unknown":
            return None
        if key == "agent.valid":
            return ResolvedKey(ANONYMOUS, lambda _signature, _text: True)
        if key == "agent.refused":
            return ResolvedKey(ANONYMOUS, lambda _signature, _text: True, refusal="key_revoked")
        raise HubError(key.removeprefix("agent."))

    context = replace(hub.app.state.hub, resolvers={"agent.": resolve})
    keys = [f"agent.{name}" for name in ("unknown", "valid", "refused", "key_revoked", "session_expired")]
    assert service_module.ended_keys(context, [*keys, "other"]) == {*keys, "other"} - {"agent.valid"}
    with pytest.raises(HubError):
        service_module.ended_keys(context, ["agent.unavailable"])


def test_a_scope_resync_reaches_the_streams_that_read_the_scope(hub: HubHarness) -> None:
    service = StreamService(hub.app.state.hub)
    stream = _stream()
    stream.prime(Opening([], {}))
    service.by_org[ORG] = {stream}
    service._resync_scope(ORG, uuid.UUID(int=8))  # a scope it does not read
    service._resync_scope(uuid.UUID(int=9), WG)  # no stream of that organization
    service._resync_scope(ORG, WG)
    assert _frames(stream) == ["event: resync"]


class _Loop:
    """The part of an event loop `StreamService._call` uses: it keeps the scheduled callbacks and the reports."""

    def __init__(self) -> None:
        self.scheduled: list[Any] = []
        self.reported: list[dict[str, Any]] = []

    def is_closed(self) -> bool:
        return False

    def call_soon_threadsafe(self, callback: Any, *args: Any) -> None:
        self.scheduled.append(callback)

    def call_exception_handler(self, context: dict[str, Any]) -> None:
        self.reported.append(context)


def test_the_calls_of_a_burst_run_in_their_order_with_one_wake_up(hub: HubHarness) -> None:
    """`_call` hands every call to the loop in its order and in its caller's context, a burst with one scheduled
    `_drain`; a call that raises is reported to the loop and the next one runs; a loop that closed meanwhile drops
    the calls."""
    service = StreamService(hub.app.state.hub)
    loop = _Loop()
    service.loop = cast(asyncio.AbstractEventLoop, loop)
    ran: list[tuple[int, str]] = []
    owner = contextvars.ContextVar("owner", default="none")

    def failing() -> None:
        raise ValueError("a delivery failed")

    owner.set("first")
    service._call(lambda number: ran.append((number, owner.get())), 1)
    service._call(failing)
    owner.set("second")
    service._call(lambda number: ran.append((number, owner.get())), 2)
    assert len(loop.scheduled) == 1  # one wake-up for the whole burst
    loop.scheduled.pop()()  # the loop runs the drain
    assert ran == [(1, "first"), (2, "second")]
    assert [type(context["exception"]) for context in loop.reported] == [ValueError]
    assert "failing" in loop.reported[0]["message"]
    service._call(lambda number: ran.append((number, owner.get())), 3)  # after the drain: the next one is scheduled
    assert len(loop.scheduled) == 1
    loop.scheduled.pop()()
    assert ran[-1] == (3, "second")

    class Closing(_Loop):
        def call_soon_threadsafe(self, callback: Any, *args: Any) -> None:
            raise RuntimeError("the loop closed meanwhile")

    service.loop = cast(asyncio.AbstractEventLoop, Closing())
    service._call(lambda: ran.append((4, "")))
    assert (service._calls, service._drain_scheduled) == ([], False)

    def interrupted() -> None:
        raise KeyboardInterrupt

    service.loop = cast(asyncio.AbstractEventLoop, loop)
    service._call(interrupted)
    with pytest.raises(KeyboardInterrupt):
        loop.scheduled.pop()()
    assert ran[-1] == (3, "second")


def test_an_app_without_live_service(scene: Scene, hub: HubHarness, live: LiveHub) -> None:
    saved = live.app.state.stream
    del live.app.state.stream
    try:
        with pytest.raises(Refused) as refused:
            live.stream(browser_key(scene.reader), org=scene.org)
        assert (refused.value.status, refused.value.body) == (503, {"error": "unavailable"})
        with pytest.raises(InvalidStatus):
            live.device(hub.keys.device())
    finally:
        live.app.state.stream = saved


def test_a_failing_opening_unregisters_the_stream(scene: Scene, live: LiveHub, monkeypatch: pytest.MonkeyPatch) -> None:
    def broken(*_args: Any, **_kwargs: Any) -> Any:
        raise RuntimeError("database down")

    monkeypatch.setattr(service_module, "opening", broken)
    with pytest.raises(Refused) as refused:
        live.stream(browser_key(scene.reader), org=scene.org)
    assert refused.value.status == 503
    assert live.service.by_org == {}


def test_a_failing_heartbeat_closes_the_socket_with_1011(
    hub: HubHarness, live: LiveHub, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    def broken(*_args: Any, **_kwargs: Any) -> Any:
        raise RuntimeError("database down")

    client = live.device(hub.keys.device())
    assert client.hint()["type"] == "hello"
    monkeypatch.setattr(presence, "heartbeat", broken)
    client.heartbeat()
    assert client.close_code() == 1011
    assert wait_for(lambda: "device socket" in caplog.text)
    assert httpx.get(f"{live.base}/v1/health", timeout=5).status_code == 200


def test_the_byte_limit_keeps_a_pending_hello() -> None:
    stream = _stream()
    stream.byte_limit = 200
    stream.prime(Opening([b"event: hello\ndata: {}\n\n"], {}))
    stream.offer(Published(Audience("user", USER), "wraps", {"pad": "x" * 150}))
    stream.offer(Published(Audience("user", USER), "wraps", {"pad": "y" * 150}))
    assert _frames(stream) == ["event: hello", "event: resync", "event: wraps"]
    stream.offer(Published(Audience("user", USER), "wraps", {"pad": "x" * 150}))
    stream.offer(Published(Audience("user", USER), "wraps", {"pad": "y" * 150}))
    assert _frames(stream) == ["event: resync", "event: wraps"]  # no hello pending any more


def _notification(org: uuid.UUID, wg: object) -> Published:
    return Published(Audience("user", USER), "notification", {"org_id": str(org), "wg_id": wg})


def test_notifications_follow_the_org_and_workgroup_of_the_stream() -> None:
    stream = _stream()
    stream.prime(Opening([], {}))
    for item in (
        _notification(uuid.UUID(int=9), None),  # another org
        _notification(ORG, str(uuid.UUID(int=8))),  # an unreadable workgroup
        _notification(ORG, "not a uuid"),
        _notification(ORG, str(WG)),
        _notification(ORG, None),
    ):
        stream.offer(item)
    assert _frames(stream) == ["event: notification", "event: notification"]


def _sample(kind: str) -> dict[str, Any]:
    return {"entity_kind": kind, "entity_id": str(USER), "sample": {}}


def test_metrics_without_a_workgroup_carry_device_samples_only() -> None:
    stream = _stream(monitoring=True)
    stream.prime(Opening([], {}))
    org = Audience("org", ORG)
    stream.offer(Published(org, "metrics", {"samples": [_sample("device")]}))
    stream.offer(Published(org, "metrics", {"samples": [_sample("device"), _sample("vm")]}))
    stream.offer(Published(org, "metrics", {"samples": "nope"}))
    stream.offer(Published(org, "metrics", {"samples": [_sample("session")]}, wg_id=WG))
    stream.offer(Published(org, "session", {"session": "nope"}))
    assert _frames(stream) == ["event: metrics", "event: metrics"]


def test_resync_for_oversized_frames_of_another_hub() -> None:
    watching = _stream(monitoring=True)
    plain = _stream()
    for stream in (watching, plain):
        stream.prime(Opening([], {}))
        stream.resync_for(Published(Audience("org", ORG), "metrics", {}))
        stream.resync_for(Published(Audience("org", ORG), "task", {}, wg_id=uuid.UUID(int=8)))
        stream.resync_for(Published(Audience("org", ORG), "task", {}, wg_id=WG))
        stream.resync_for(Published(Audience("user", USER), "notification", {}))
    assert _frames(watching) == ["event: resync"] * 3
    assert _frames(plain) == ["event: resync"] * 2


def test_replay_past_the_total_byte_limit(scene: Scene, live: LiveHub, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(sse, "REPLAY_TOTAL_BYTES", 1)
    rows = scene.rows("SELECT seq FROM hub.scope_head WHERE scope_id = %s", scene.wg)
    head = int(rows[0][0]) if rows else 0
    scene.post(scene.writer, scene.wg_event(scene.writer))
    stream = live.stream(browser_key(scene.reader), org=scene.org, cursors=f"{scene.wg}:{head}")
    assert [item.event for item in stream.frames(2)] == ["hello", "resync"]


def test_a_shutdown_during_the_opening_refuses_the_stream(
    scene: Scene, live: LiveHub, monkeypatch: pytest.MonkeyPatch
) -> None:
    original = live.service._rights

    def closing_meanwhile(*args: Any, **kwargs: Any) -> Any:
        live.service.closing = True
        return original(*args, **kwargs)

    monkeypatch.setattr(live.service, "_rights", closing_meanwhile)
    with pytest.raises(Refused) as refused:
        live.stream(browser_key(scene.reader), org=scene.org)
    assert refused.value.status == 503
    assert live.service.by_org == {}


def test_a_shutdown_during_the_connect_refuses_the_socket(
    hub: HubHarness, live: LiveHub, monkeypatch: pytest.MonkeyPatch
) -> None:
    original = presence.connect

    def closing_meanwhile(*args: Any, **kwargs: Any) -> Any:
        live.service.closing = True
        return original(*args, **kwargs)

    monkeypatch.setattr(presence, "connect", closing_meanwhile)
    key = hub.keys.device()
    with pytest.raises(InvalidStatus):
        live.device(key)

    def present() -> Any:
        with hub.pool.connection() as connection:
            query = "SELECT count(*) FROM hub.device_presence WHERE device_id = %s AND disconnected_at IS NULL"
            return connection.execute(query, (key.principal.principal_id,)).fetchone()

    assert wait_for(lambda: present() == (0,))
    assert live.service.devices == {}


CAME, RENEWED, LEFT = ("device.presence", 1), ("device.renewed", None), ("device.presence", 0)
Emitted = list[tuple[str, dict[str, Any]]]


class _Upgrade:
    """The upgrade of one device: its accept runs `accepting` first; the codes it was closed with."""

    def __init__(self, accepting: Callable[[], Awaitable[object]] | None = None) -> None:
        self.accepting = accepting
        self.closed: list[int] = []

    async def accept(self) -> None:
        if self.accepting is not None:
            await self.accepting()

    async def close(self, code: int) -> None:
        self.closed.append(code)


class _Door:
    """A service without a server, whose sockets are served until `leave`."""

    def __init__(self, hub: HubHarness, emitted: Emitted, monkeypatch: pytest.MonkeyPatch) -> None:
        self.hub, self.emitted, self.leave = hub, emitted, asyncio.Event()
        self.service = StreamService(hub.app.state.hub)
        device = hub.keys.device().principal.principal_id
        assert device is not None
        self.device: uuid.UUID = device

        async def serve(*_args: object) -> None:
            await self.leave.wait()

        monkeypatch.setattr(self.service, "_serve", serve)

    def connect(self, upgrade: _Upgrade) -> asyncio.Task[None]:
        return asyncio.create_task(self.service.run_device(cast(Any, upgrade), self.device))

    def was_online(self) -> None:
        with self.hub.pool.connection() as connection, connection.transaction():
            presence.connect(connection, self.device, "other", self.hub.clock(), 30)

    def online(self) -> bool:
        with self.hub.pool.connection() as connection:
            return presence.is_online(connection, self.device, self.hub.clock(), 30)

    def told(self) -> list[tuple[str, Any]]:
        return [(name, ids.get("online")) for name, ids in self.emitted]


async def _cancelled(task: asyncio.Task[None], times: int) -> None:
    for _ in range(times):
        task.cancel()
        for _turn in range(3):  # the cancel reaches the work the task waits for
            await asyncio.sleep(0)
    with pytest.raises(asyncio.CancelledError):
        await task


@pytest.mark.parametrize("online", [False, True], ids=["new", "replaced"])
@pytest.mark.parametrize("cut", ["cancel", "cancel_twice", "shutdown", "accept"])
def test_a_stored_connection_that_is_cut_short_is_announced_and_ended(
    hub: HubHarness, emitted: Emitted, monkeypatch: pytest.MonkeyPatch, cut: str, online: bool
) -> None:
    """A cancel during the write - the worker commits it all the same -, a second one during the cleanup, a shutdown
    during the write and a failed accept: the connection is announced, ended and announced, and a shutdown waits for
    it."""

    async def body() -> None:
        door = _Door(hub, emitted, monkeypatch)
        if online:
            door.was_online()
        writing, commit, original = threading.Event(), threading.Event(), presence.connect

        def held(*args: Any, **named: Any) -> bool | None:
            found = original(*args, **named)
            writing.set()
            assert commit.wait(20)
            return found

        async def refused() -> None:
            raise ConnectionError("gone")

        monkeypatch.setattr(presence, "connect", held)
        upgrade = _Upgrade(refused if cut == "accept" else None)
        task = door.connect(upgrade)
        assert await asyncio.to_thread(writing.wait, 20)
        if cut.startswith("cancel"):
            stopping = asyncio.create_task(_cancelled(task, 2 if cut == "cancel_twice" else 1))
            await asyncio.sleep(0.05)
            commit.set()
            await stopping
        elif cut == "shutdown":
            door.service.close_all()
            commit.set()
            await task
            assert upgrade.closed == [1012]
        else:
            commit.set()
            with pytest.raises(ConnectionError):
                await task
        await door.service.end_channels()
        assert door.told() == [RENEWED if online else CAME, LEFT]
        assert not door.online()
        assert door.service.devices == {}

    asyncio.run(body())


def test_the_connections_of_a_device_are_announced_in_the_order_of_their_commits(
    hub: HubHarness, emitted: Emitted, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The first connection is held in its announcement alone and cancelled there; its end and the second one wait for
    their turn, so neither is announced before it."""

    async def body() -> None:
        door = _Door(hub, emitted, monkeypatch)
        telling, tell, original = threading.Event(), threading.Event(), presence.announce_presence

        def held(device: uuid.UUID, online: bool) -> None:
            if not telling.is_set():
                telling.set()
                assert tell.wait(20)
            original(device, online)

        monkeypatch.setattr(presence, "announce_presence", held)
        first = door.connect(_Upgrade())
        assert await asyncio.to_thread(telling.wait, 20)
        await _cancelled(first, 2)
        second = door.connect(_Upgrade())
        await asyncio.sleep(0.2)  # time enough for whoever does not wait for its turn
        assert door.told() == []
        tell.set()
        assert await asyncio.to_thread(wait_for, lambda: door.device in door.service.devices)
        assert door.told() == [CAME, LEFT, CAME]
        assert door.online()
        door.leave.set()
        await second
        assert door.told() == [CAME, LEFT, CAME, LEFT]

    asyncio.run(body())


def test_an_older_connection_that_is_accepted_late_ends_itself_and_not_the_newer_one(
    hub: HubHarness, emitted: Emitted, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def body() -> None:
        door = _Door(hub, emitted, monkeypatch)
        accepting, accepted = asyncio.Event(), asyncio.Event()

        async def late() -> None:
            accepting.set()
            await accepted.wait()

        older, newer = _Upgrade(late), _Upgrade()
        first = door.connect(older)
        await accepting.wait()
        second = door.connect(newer)
        assert await asyncio.to_thread(wait_for, lambda: door.device in door.service.devices)
        socket = door.service.devices[door.device]
        accepted.set()
        await first
        assert (older.closed, newer.closed, socket.close_code) == ([1008], [], None)
        assert door.service.devices == {door.device: socket}
        assert door.told() == [CAME, RENEWED]
        assert door.online()
        door.leave.set()
        await second
        assert door.told() == [CAME, RENEWED, LEFT]

    asyncio.run(body())


def test_a_device_retired_before_its_socket_is_registered_keeps_no_connection(
    hub: HubHarness, emitted: Emitted, monkeypatch: pytest.MonkeyPatch
) -> None:
    """ADR-5845: the presence row is committed, the socket is not registered yet, and the closing hint of the
    retirement finds none. The connection ends by itself and is never served."""

    async def body() -> None:
        door = _Door(hub, emitted, monkeypatch)

        def retire() -> None:
            with hub.pool.connection() as connection, connection.transaction():
                connection.execute("UPDATE hub.device SET state = 'removed' WHERE id = %s", (door.device,))
                assert presence.end(connection, door.device, hub.clock())

        async def retired() -> None:
            await asyncio.to_thread(retire)
            assert door.service.devices == {}
            door.service._deliver(Published(Audience("device", door.device), "decertified", {}))

        upgrade = _Upgrade(retired)
        await asyncio.wait_for(door.connect(upgrade), 20)  # a served one would stay until `door.leave`
        assert upgrade.closed == [1008]
        assert door.service.devices == {}
        assert not door.online()
        assert door.told() == [CAME]  # its end is the retirement's to announce (`platform.routes`)

    asyncio.run(body())


def test_a_device_that_became_unusable_after_the_gate_is_refused(
    hub: HubHarness, live: LiveHub, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(presence, "connect", lambda *_args, **_kwargs: None)
    with pytest.raises(InvalidStatus):
        live.device(hub.keys.device())
    assert live.service.devices == {}
