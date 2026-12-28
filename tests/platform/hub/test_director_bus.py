"""The bus publisher of the web suite's device double (`scripts/hub_test_director.py`, `BusPublisher`): `publish`
returns at once, one sender thread sends every message - the browser frames of events included, a known deviation from
a hub process - in order on the hub's bus channel in batches of up to `SEND_BATCH` per connection, as the hub's own bus
sender, and a batch that cannot be sent is reported while the next one is still sent. One connection and transaction
per message held the volume gate's live load to about 5 events per second. Every test that sends uses a real
PostgreSQL."""

from __future__ import annotations

import importlib.util
import sys
import time
import uuid
from contextlib import contextmanager
from pathlib import Path
from types import ModuleType
from typing import Any

import psycopg
import pytest
from psycopg_pool import ConnectionPool

from agent_hub.events.watched import EVENT_FRAME
from agent_hub.events.watched import FRAMES as WATCHED_FRAMES
from agent_hub.stream.bus import STREAM_CHANNEL, decode, encode
from agent_hub.stream.publish import Audience, Published
from tests.platform.hub.conftest import HubDatabase

REPO_ROOT = Path(__file__).resolve().parents[3]


@pytest.fixture(scope="module")
def director() -> ModuleType:
    if "hub_test_director" in sys.modules:
        return sys.modules["hub_test_director"]
    spec = importlib.util.spec_from_file_location("hub_test_director", REPO_ROOT / "scripts" / "hub_test_director.py")
    assert spec is not None
    assert spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules["hub_test_director"] = module
    spec.loader.exec_module(module)
    return module


def hint(device: uuid.UUID, index: int) -> Published:
    return Published(audience=Audience("device", device), frame="events", data={"scope_seq": index})


def received(listener: psycopg.Connection[Any], count: int, timeout: float = 20.0) -> list[str]:
    """The payloads of `STREAM_CHANNEL` until `count` arrived (or the timeout passed)."""
    found: list[str] = []
    deadline = time.monotonic() + timeout
    while len(found) < count and time.monotonic() < deadline:
        for notification in listener.notifies(timeout=0.5, stop_after=count - len(found)):
            if notification.channel == STREAM_CHANNEL:
                found.append(notification.payload)
    return found


def test_publish_returns_at_once_and_every_message_arrives_in_order_in_batches(
    director: ModuleType, migrated_db: HubDatabase
) -> None:
    device = uuid.uuid4()
    total = director.SEND_BATCH * 2 + 50
    with (
        psycopg.connect(migrated_db.writer_url, autocommit=True) as listener,
        ConnectionPool(migrated_db.writer_url, min_size=1, max_size=2, open=True) as pool,
    ):
        listener.execute(f"LISTEN {STREAM_CHANNEL}")
        checkouts = 0
        connection = pool.connection

        @contextmanager
        def counted(*args: Any, **kwargs: Any) -> Any:
            nonlocal checkouts
            checkouts += 1
            with connection(*args, **kwargs) as found:
                yield found

        pool.connection = counted  # type: ignore[method-assign]
        publisher = director.BusPublisher(pool)
        try:
            started = time.monotonic()
            for index in range(total):
                publisher.publish(hint(device, index))
            # the caller never waits for the database: the batches below take a connection per batch, never one per
            # message; the time of the queueing is printed and judged by no test (ADR-3753)
            print(f"queueing {total} messages: {(time.monotonic() - started) * 1000:.1f} ms")
            messages = [decode(text) for text in received(listener, total)]
        finally:
            publisher.close()
    assert [message.item.data["scope_seq"] for message in messages] == list(range(total))
    assert {message.instance for message in messages} == {publisher.instance}
    assert {message.item.audience for message in messages} == {Audience("device", device)}
    # batches of up to SEND_BATCH on one connection: never one connection per message
    assert 3 <= checkouts < total // 10


def test_the_browser_frames_of_events_go_on_the_bus_too(director: ModuleType, migrated_db: HubDatabase) -> None:
    # pins a known deviation from a hub process (StreamService.publish leaves these frames to hub_events), not a
    # requirement: the double keeps putting them on the bus while the volume chat misses chat kinds without them
    # (web/e2e/volume/task-chat.spec.ts, an open finding)
    org = uuid.uuid4()
    frames = sorted({EVENT_FRAME, *WATCHED_FRAMES})
    with (
        psycopg.connect(migrated_db.writer_url, autocommit=True) as listener,
        ConnectionPool(migrated_db.writer_url, min_size=1, max_size=2, open=True) as pool,
    ):
        listener.execute(f"LISTEN {STREAM_CHANNEL}")
        publisher = director.BusPublisher(pool)
        try:
            for frame in frames:
                publisher.publish(Published(audience=Audience("org", org), frame=frame, data={"scope_seq": 1}))
            messages = [decode(text) for text in received(listener, len(frames))]
        finally:
            publisher.close()
    assert [(message.item.audience, message.item.frame) for message in messages] == [
        (Audience("org", org), frame) for frame in frames
    ]


def test_a_batch_that_cannot_be_sent_is_reported_and_the_next_one_is_sent(
    director: ModuleType, migrated_db: HubDatabase, capsys: pytest.CaptureFixture[str]
) -> None:
    device = uuid.uuid4()
    with (
        psycopg.connect(migrated_db.writer_url, autocommit=True) as listener,
        ConnectionPool(migrated_db.writer_url, min_size=1, max_size=2, open=True) as pool,
    ):
        listener.execute(f"LISTEN {STREAM_CHANNEL}")
        connection = pool.connection
        failures = [True]

        @contextmanager
        def failing_once(*args: Any, **kwargs: Any) -> Any:
            if failures and failures.pop():
                raise psycopg.OperationalError("connection lost")
            with connection(*args, **kwargs) as found:
                yield found

        pool.connection = failing_once  # type: ignore[method-assign]
        publisher = director.BusPublisher(pool)
        try:
            publisher.publish(hint(device, 0))
            deadline = time.monotonic() + 10
            while "could not be sent" not in capsys.readouterr().out and time.monotonic() < deadline:
                time.sleep(0.05)
            publisher.publish(hint(device, 1))
            messages = [decode(text) for text in received(listener, 1)]
        finally:
            publisher.close()
    assert [message.item.data["scope_seq"] for message in messages] == [1]


def test_close_sends_what_is_queued_and_ends_the_sender(director: ModuleType, migrated_db: HubDatabase) -> None:
    device = uuid.uuid4()
    with (
        psycopg.connect(migrated_db.writer_url, autocommit=True) as listener,
        ConnectionPool(migrated_db.writer_url, min_size=1, max_size=2, open=True) as pool,
    ):
        listener.execute(f"LISTEN {STREAM_CHANNEL}")
        publisher = director.BusPublisher(pool)
        for index in range(director.SEND_BATCH + 10):
            publisher.publish(hint(device, index))
        publisher.close()
        assert not publisher._sender.is_alive()
        messages = [decode(text) for text in received(listener, director.SEND_BATCH + 10)]
    assert [message.item.data["scope_seq"] for message in messages] == list(range(director.SEND_BATCH + 10))


def unsent(director: ModuleType, pool: ConnectionPool[psycopg.Connection[Any]]) -> Any:
    """A publisher whose sender thread does not run, so the test calls `send` itself on a queue it fills."""
    publisher = director.BusPublisher.__new__(director.BusPublisher)
    publisher.pool = pool
    publisher.instance = "web-test-director-test"
    publisher._queue = director.queue.SimpleQueue()
    return publisher


def test_the_end_of_the_queue_stays_queued_for_the_sender(director: ModuleType, migrated_db: HubDatabase) -> None:
    device = uuid.uuid4()
    with (
        psycopg.connect(migrated_db.writer_url, autocommit=True) as listener,
        ConnectionPool(migrated_db.writer_url, min_size=1, max_size=1, open=True) as pool,
    ):
        listener.execute(f"LISTEN {STREAM_CHANNEL}")
        publisher = unsent(director, pool)
        first, second, after = (encode(publisher.instance, hint(device, index)) for index in range(3))
        for item in (second, None, after):
            publisher._queue.put(item)
        publisher.send(first)
        # the batch ends at the end of the queue, which is put back behind what was still queued
        messages = [decode(text) for text in received(listener, 3, timeout=2.0)]
    assert [message.item.data["scope_seq"] for message in messages] == [0, 1]
    assert [publisher._queue.get_nowait(), publisher._queue.get_nowait()] == [after, None]
    assert publisher._queue.empty()


def test_the_sender_reports_a_lost_batch_with_its_size(
    director: ModuleType, migrated_db: HubDatabase, capsys: pytest.CaptureFixture[str]
) -> None:
    # a pool whose database does not exist: no connection can be had within its timeout
    missing = migrated_db.url(
        migrated_db.writer_role, migrated_db.writer_password, database=f"{migrated_db.name}_missing"
    )
    with ConnectionPool(missing, min_size=1, max_size=1, timeout=1.0, open=True) as pool:
        publisher = unsent(director, pool)
        device = uuid.uuid4()
        publisher._queue.put(encode(publisher.instance, hint(device, 1)))
        publisher.send(encode(publisher.instance, hint(device, 0)))
    assert "director: 2 bus message(s) could not be sent: " in capsys.readouterr().out
    assert publisher._queue.empty()
