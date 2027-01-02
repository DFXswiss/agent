"""U-HUB-stream (bus): the `hub_stream` message format, oversized frames, own and invalid messages, the wake-up on
stop, a failing sender, the event notifications it keeps, also over the stop, the bound of its queue, and the
reconnect of a broken listening connection with its gap report (03-api.md section 5, 00-overview.md section 4)."""

from __future__ import annotations

import json
import queue
import uuid
from collections.abc import Iterator
from contextlib import contextmanager
from typing import Any

import psycopg
import pytest

from agent_core.record.connection import parse_connection_string
from agent_hub.db.pool import open_pool
from agent_hub.events.notify import CHANNEL as EVENT_CHANNEL
from agent_hub.events.notify import Appended
from agent_hub.http import timing
from agent_hub.jobs import wakes
from agent_hub.stream import bus as bus_module
from agent_hub.stream.bus import NOTIFY_ALL, NOTIFY_LIMIT, STREAM_CHANNEL, Bus, BusMessage, decode, encode
from agent_hub.stream.publish import Audience, Published
from tests.platform.hub.conftest import HubDatabase
from tests.platform.hub.stream.support import wait_for

ORG = uuid.UUID("01a20000-0000-7000-8000-000000000001")


def test_encode_and_decode() -> None:
    item = Published(Audience("org", ORG), "log", {"org_id": str(ORG)}, wg_id=ORG)
    text = encode("me", item)
    assert json.loads(text) == {"i": "me", "a": ["org", str(ORG)], "f": "log", "d": {"org_id": str(ORG)}, "w": str(ORG)}
    assert decode(text) == BusMessage("me", item)
    plain = Published(Audience("device", ORG), "reconcile", {})
    assert decode(encode("me", plain)).item == plain


def test_an_oversized_frame_travels_as_a_resync() -> None:
    item = Published(Audience("user", ORG), "notification", {"pad": "x" * NOTIFY_LIMIT})
    text = encode("me", item)
    assert json.loads(text) == {"i": "me", "a": ["user", str(ORG)], "f": "notification", "w": None, "r": True}
    assert decode(text) == BusMessage("me", Published(Audience("user", ORG), "notification", {}), oversized=True)
    scoped = Published(Audience("org", ORG), "metrics", {"samples": ["x" * NOTIFY_LIMIT]}, wg_id=ORG)
    assert decode(encode("me", scoped)) == BusMessage("me", Published(Audience("org", ORG), "metrics", {}, ORG), True)


@pytest.mark.parametrize(
    "message",
    [
        [],
        {"a": ["org", str(ORG)], "r": True},
        {"i": "x", "a": ["team", str(ORG)], "r": True},
        {"i": "x", "a": ["org"], "r": True},
        {"i": "x", "a": "org", "r": True},
        {"i": "x", "a": ["org", 7], "r": True},
        {"i": "x", "a": ["org", str(ORG).upper()], "r": True},
        {"i": "x", "a": ["org", str(ORG)], "f": "task", "w": None, "r": False},
        {"i": "x", "a": ["org", str(ORG)], "f": "hello", "w": None, "r": True},
        {"i": "x", "a": ["org", str(ORG)], "f": 3, "w": None, "r": True},
        {"i": "x", "a": ["org", str(ORG)], "f": "task", "d": [], "w": None},
        {"i": "x", "a": ["org", str(ORG)], "f": 1, "d": {}, "w": None},
        {"i": "x", "a": ["org", str(ORG)], "f": "task", "d": {}},
        {"i": "x", "a": ["org", str(ORG)], "f": "hello", "d": {}, "w": None},
        {"i": "x", "a": ["org", str(ORG)], "f": "task", "d": {}, "w": "nope"},
    ],
)
def test_decode_refuses_other_messages(message: Any) -> None:
    with pytest.raises(ValueError):  # noqa: PT011
        decode(json.dumps(message))


class Recorder:
    def __init__(self) -> None:
        self.items: queue.Queue[tuple[str, Any]] = queue.Queue()

    def event(self, appended: Appended) -> None:
        self.items.put(("event", appended))

    def message(self, message: BusMessage) -> None:
        self.items.put(("message", message))

    def gap(self) -> None:
        self.items.put(("gap", None))

    def next(self, timeout: float = 5.0) -> tuple[str, Any]:
        return self.items.get(timeout=timeout)


@contextmanager
def running_bus(db: HubDatabase, recorder: Recorder, instance: str = "me", **options: Any) -> Iterator[Bus]:
    dsn = parse_connection_string(db.writer_url)
    pool = open_pool(dsn, min_size=1, max_size=2)
    bus = Bus(
        dsn.connect_kwargs(),
        pool,
        instance,
        on_event=recorder.event,
        on_message=recorder.message,
        on_gap=recorder.gap,
        **options,
    )
    bus.start()
    assert bus.wait_ready(10)
    try:
        yield bus
    finally:
        bus.stop()
        pool.close()


def _notify(db: HubDatabase, channel: str, payload: str) -> None:
    with psycopg.connect(db.writer_url, autocommit=True) as connection:
        connection.execute("SELECT pg_notify(%s, %s)", (channel, payload))


def _event(seq: int) -> str:
    """The notification of the organization's event `seq`."""
    ids = {"org_id": str(ORG), "scope": "org", "scope_id": str(ORG)}
    return json.dumps({**ids, "scope_seq": seq, "kind": "org.profile", "session": None})


def test_messages_of_other_instances_events_and_invalid_payloads(migrated_db: HubDatabase) -> None:
    recorder = Recorder()
    with running_bus(migrated_db, recorder) as bus:
        item = Published(Audience("org", ORG), "log", {"org_id": str(ORG)})
        _notify(migrated_db, STREAM_CHANNEL, "not json")
        _notify(migrated_db, STREAM_CHANNEL, encode("me", item))  # own message: skipped
        _notify(migrated_db, STREAM_CHANNEL, "")  # wake-up: ignored
        _notify(migrated_db, EVENT_CHANNEL, _event(3))
        _notify(migrated_db, EVENT_CHANNEL, "{}")
        bus.send(encode("other", item))
        assert recorder.next() == ("event", Appended(ORG, "org", ORG, 3, "org.profile"))
        assert recorder.next() == ("message", BusMessage("other", item))
        with pytest.raises(queue.Empty):
            recorder.next(0.3)


def test_a_committed_webhook_delivery_reaches_every_listener_and_survives_a_failed_batch(
    migrated_db: HubDatabase,
) -> None:
    """`hub_deliveries` (ADR-4518): the message a transaction that stored a webhook delivery left for its commit goes
    out on its own channel and calls `on_delivery` of every listening process, the sending one included; it is kept
    over a failed batch like an event notification, and one sent by a transaction itself arrives the same way."""
    recorder, woken = Recorder(), Recorder()
    with running_bus(migrated_db, recorder, on_delivery=lambda: woken.items.put(("delivery", None))) as bus:
        bus.send_events([bus_module.DELIVERY, _event(3)])  # held by one transaction: a delivery and an event
        assert woken.next() == ("delivery", None)
        assert recorder.next() == ("event", Appended(ORG, "org", ORG, 3, "org.profile"))
        pool, bus._pool = bus._pool, NoConnection()  # type: ignore[assignment]
        bus.send_events([bus_module.DELIVERY])
        with pytest.raises(queue.Empty):
            woken.next(0.5)
        bus._pool = pool
        assert woken.next() == ("delivery", None)
        _notify(migrated_db, bus_module.DELIVERY_CHANNEL, bus_module.DELIVERY)  # a process without a bus
        assert woken.next() == ("delivery", None)
        _notify(migrated_db, bus_module.DELIVERY_CHANNEL, "")  # the wake-up: ignored
        with pytest.raises(queue.Empty):
            woken.next(0.3)
        with pytest.raises(queue.Empty):
            recorder.next(0.1)  # nothing of it is an event, a frame or a gap


def test_a_failing_sender_is_logged(migrated_db: HubDatabase, caplog: pytest.LogCaptureFixture) -> None:
    recorder = Recorder()
    with running_bus(migrated_db, recorder) as bus:

        class Broken:
            def connection(self) -> Any:
                raise RuntimeError("pool closed")

        bus._pool = Broken()  # type: ignore[assignment]
        bus.send("x")
        assert wait_for(lambda: "could not be sent" in caplog.text)


class NoConnection:
    """A pool that lends no connection."""

    def connection(self) -> Any:
        raise RuntimeError("no connection")


def test_an_event_notification_outlives_a_failed_batch(migrated_db: HubDatabase) -> None:
    recorder = Recorder()
    with running_bus(migrated_db, recorder) as bus:
        pool, bus._pool = bus._pool, NoConnection()  # type: ignore[assignment]
        bus.send_events([_event(3), _event(4)])
        with pytest.raises(queue.Empty):
            recorder.next(0.5)
        bus._pool = pool
        assert [recorder.next()[1].scope_seq for _ in range(2)] == [3, 4]


def test_an_overfull_queue_gives_way_to_one_gap(
    migrated_db: HubDatabase, caplog: pytest.LogCaptureFixture, monkeypatch: pytest.MonkeyPatch
) -> None:
    """While nothing can be sent, the queue stays within its bound and no caller waits, whatever is queued, frames that
    end the streams of a revoked key included. Afterwards the process that gave up messages and every other one learn
    of the gap, and the bus works as before."""
    monkeypatch.setattr(bus_module, "QUEUE_MAX", 150)
    mine, others = Recorder(), Recorder()
    keys = Published(Audience("user", ORG), "close_keys", {"key_ids": ["a key"]})
    with running_bus(migrated_db, others, "other"), running_bus(migrated_db, mine) as bus:
        pool, bus._pool = bus._pool, NoConnection()  # type: ignore[assignment]
        bus.send_events([_event(seq) for seq in range(1, 101)])
        assert wait_for(lambda: "100 message(s) could not be sent" in caplog.text)  # from here on it takes nothing more
        for seq in range(101, 1101):
            bus.send_events([_event(seq)])
            bus.send(encode("me", keys))
            assert bus._queue.qsize() <= 150
        assert "unsent message(s) given up" in caplog.text
        bus._pool = pool

        def until_the_gap(recorder: Recorder) -> list[tuple[str, Any]]:
            return list(iter(lambda: recorder.next(10), ("gap", None)))

        assert [item.scope_seq for _, item in until_the_gap(mine)] == list(range(1, 101))
        assert [item.scope_seq for _, item in until_the_gap(others)] == list(range(1, 101))
        bus.send_events([_event(1101)])
        for recorder in (mine, others):
            while getattr(recorder.next()[1], "scope_seq", None) != 1101:
                pass  # what was still queued behind the gap


def test_the_stop_sends_what_is_unsent_and_what_comes_after_it(
    migrated_db: HubDatabase, caplog: pytest.LogCaptureFixture, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Both go out on a connection of their own, whose statements the hub's timing counts like those of the pool
    (ADR-1191 section 7): the sender's under its thread, a late job's under the job."""
    figures = timing.Timings()
    monkeypatch.setattr(timing, "TIMINGS", figures)
    notify_all = timing.shape_of(NOTIFY_ALL)

    def sends() -> dict[str, int]:
        return {found.owner: found.count for found in figures.snapshot().statements if found.shape == notify_all}

    with psycopg.connect(migrated_db.writer_url, autocommit=True) as listener:
        listener.execute(f"LISTEN {EVENT_CHANNEL}")
        with running_bus(migrated_db, Recorder()) as bus:
            bus._pool = NoConnection()  # type: ignore[assignment]
            bus.send_events([_event(3)])
            bus.stop()
            assert sends() == {"thread live_bus.send": 1}
            with timing.attributed("test.late"):  # a job that outlived the stop
                bus.send_events([_event(4)])
            assert sends() == {"thread live_bus.send": 1, "job test.late": 1}
            found = [notification.payload for notification in listener.notifies(timeout=5, stop_after=2)]
            assert found == [_event(3), _event(4)]
            assert "lost at the stop" not in caplog.text

            def refused(**_kwargs: Any) -> Any:
                raise psycopg.OperationalError("refused")

            bus._connect = refused
            bus.send_events([_event(5)])  # never an error of the caller, whose event is committed
            assert "1 message(s) are lost at the stop" in caplog.text


def test_a_broken_listener_reconnects_and_reports_the_gap(
    migrated_db: HubDatabase, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(bus_module, "RECONNECT_MIN_SECONDS", 0.05)
    recorder = Recorder()
    failures = {"left": 1}

    def connect(**kwargs: Any) -> psycopg.Connection[Any]:
        if failures["left"]:
            failures["left"] -= 1
            raise psycopg.OperationalError("refused")
        return psycopg.connect(**kwargs)

    with running_bus(migrated_db, recorder, connect=connect) as bus:
        jobs = (bus_module.TOTALS_JOB, bus_module.ORGANIZATIONS_JOB, bus_module.CLAIMS_JOB)
        first, woken = bus.listener_pid, [wakes(job) for job in jobs]
        with migrated_db.admin() as admin:
            admin.execute("SELECT pg_terminate_backend(%s)", (first,))
        assert recorder.next() == ("gap", None)
        # the jobs the database wakes look again: the wake of a commit may be among what was lost
        assert wait_for(lambda: [wakes(job) for job in jobs] == [count + 1 for count in woken])
        assert wait_for(lambda: bus.listener_pid not in (None, first))
        item = Published(Audience("org", ORG), "log", {})
        bus.send(encode("other", item))
        assert recorder.next() == ("message", BusMessage("other", item))
