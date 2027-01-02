"""U-HUB-stream (bus across hubs): two hub apps with their own live services and bus connections on one database -
events, frames and hints published at one hub reach browsers and devices connected to the other, oversized frames
become resync/reconcile there, a lost bus connection resyncs every receiver of that hub, and a gap ends what a key that
ended meanwhile holds open."""

from __future__ import annotations

import uuid
from collections.abc import Collection
from typing import Any

import psycopg
import pytest
from psycopg_pool import PoolTimeout

from agent_hub.events.notify import CHANNEL as EVENT_CHANNEL
from agent_hub.http.context import HubContext
from agent_hub.notifications.rules import direct_message_rule, tell_rows, with_counts
from agent_hub.stream import bus as bus_module
from agent_hub.stream import service as service_module
from agent_hub.stream.bus import GAP, tell, wake_job
from agent_hub.stream.publish import Audience, Published
from agent_hub.vnc import relay
from tests.platform.hub.agents.support import stored_agent
from tests.platform.hub.conftest import HubHarness, admin_params
from tests.platform.hub.events.support import Scene
from tests.platform.hub.orgs.support import new_id
from tests.platform.hub.stream.support import LiveHub, browser_key, free_port, live_hub, wait_for

HELLO_TYPE = "hello"


def _sample(device: uuid.UUID) -> dict[str, object]:
    sample = {
        "ts": "2026-11-21T12:00:00.123Z",
        "cpu_ratio": 0.25,
        "mem_used_bytes": 1 << 30,
        "mem_limit_bytes": 1 << 34,
        "disk_used_bytes": 1 << 35,
        "disk_limit_bytes": 1 << 40,
        "net_rx_bytes": 123456789,
        "net_tx_bytes": 987654321,
        "uptime_seconds": 3600,
        "reachable": True,
        "state": "running",
        "free_mem_bytes": 1 << 33,
        "net_rx_rate": 1000.0,
        "net_tx_rate": None,
        "mem_share": 0.0625,
        "disk_share": 0.03125,
        "guest_mem_available_share": None,
        "stale_at": "2026-11-21T12:01:00.123Z",
    }
    return {"entity_kind": "device", "entity_id": str(device), "sample": sample}


def test_two_hubs_share_events_frames_and_hints(scene: Scene, hub: HubHarness, live: LiveHub) -> None:
    with live_hub(hub, free_port(15)) as other:
        here = live.stream(browser_key(scene.reader), org=scene.org, monitoring="1")
        there = other.stream(browser_key(scene.reader), org=scene.org, monitoring="1")
        assert here.frame().event == "hello"  # type: ignore[union-attr]
        assert there.frame().event == "hello"  # type: ignore[union-attr]
        device = hub.keys.device()
        device_id = device.principal.principal_id
        assert device_id is not None
        socket = other.device(device)
        assert socket.hint()["type"] == HELLO_TYPE
        # an event stored anywhere reaches both hubs through hub_events
        response = scene.post(scene.writer, scene.wg_event(scene.writer, "rules.workgroup"))
        seq = response.json()["results"][0]["scope_seq"]
        assert here.frame().data["scope_seq"] == seq  # type: ignore[union-attr]
        assert there.frame().data["scope_seq"] == seq  # type: ignore[union-attr]
        # a frame published at one hub: delivered there at once and at the other through hub_stream
        org = Audience("org", uuid.UUID(scene.org))
        live.service.publish(Published(org, "metrics", {"samples": []}))
        assert here.frame().event == "metrics"  # type: ignore[union-attr]
        assert there.frame().event == "metrics"  # type: ignore[union-attr]
        session = new_id()
        live.service.publish(Published(Audience("device", device_id), "session.start", {"session_id": session}))
        assert socket.hint() == {"type": "session.start", "session_id": session}
        # oversized: the publishing hub delivers the frame, the other one a resync / reconcile
        big = {"samples": [_sample(device_id) for _ in range(60)]}
        live.service.publish(Published(org, "metrics", big))
        assert here.frame().data == big  # type: ignore[union-attr]
        assert there.frame().data == {"reason": "buffer_overflow"}  # type: ignore[union-attr]
        live.service.publish(Published(Audience("device", device_id), "reconcile", {"pad": "x" * 9000}))
        assert socket.hint() == {"type": "reconcile"}
        live.service.publish(Published(Audience("device", uuid.UUID(new_id())), "reconcile", {"pad": "x" * 9000}))
        # the frames of events are never sent over hub_stream (they come from hub_events)
        live.service.publish(Published(org, "event", {}))
        assert here.quiet() == []
        assert there.quiet() == []


def test_a_command_wakes_a_job_of_the_hub_with_its_commit(
    hub: HubHarness, live: LiveHub, monkeypatch: pytest.MonkeyPatch
) -> None:
    """`wake_job` of another process (ADR-4753): every hub that listens - here the harness and the live hub - wakes its
    own job once in under a second, not before the commit and never after a rollback. It travels on a channel of its
    own: on the shared one, a hub process of the release before would refuse it with an error in its log."""
    assert bus_module.JOB_CHANNEL not in {bus_module.STREAM_CHANNEL, EVENT_CHANNEL}
    woken: list[str] = []
    monkeypatch.setattr(bus_module, "wake", woken.append)
    with hub.pool.connection() as connection:
        with connection.transaction(force_rollback=True):
            wake_job(connection, "ops.lost")
        with connection.transaction():
            wake_job(connection, "ops.collect")
            assert woken == []
    wait_for(lambda: len(woken) >= 2, timeout=1.0)
    assert woken == ["ops.collect", "ops.collect"]


def test_a_frame_a_transaction_sends_reaches_every_hub_with_its_commit(
    scene: Scene, hub: HubHarness, live: LiveHub
) -> None:
    """`tell`: once at each hub process, the sending one included, not before the commit and never on a rollback."""
    data = {"org_id": scene.org, "measuring": True}
    item = Published(Audience("org", uuid.UUID(scene.org)), "pulls", data)
    with live_hub(hub, free_port(15)) as other:
        streams = [each.stream(browser_key(scene.reader), org=scene.org) for each in (live, other)]
        for stream in streams:
            assert stream.frame().event == "hello"  # type: ignore[union-attr]
        with hub.pool.connection() as connection:
            with connection.transaction(force_rollback=True):
                tell(connection, item)
            with connection.transaction():
                tell(connection, item)
                assert [stream.quiet() for stream in streams] == [[], []]
        for stream in streams:
            frame = stream.frame()
            assert (frame.event, frame.data) == ("pulls", data)  # type: ignore[union-attr]
            assert stream.quiet() == []


def test_a_notice_of_a_transaction_says_the_unread_count_after_its_commit(
    scene: Scene, hub: HubHarness, live: LiveHub
) -> None:
    """`tell_rows`: two transactions that overlap count neither the row of the other nor a marking beside them, the
    browsers hear the count with both all the same, at every hub process."""
    person, org = uuid.UUID(scene.reader.id), uuid.UUID(scene.org)

    def writes(connection: psycopg.Connection[Any]) -> None:
        ids = {"sender": uuid.UUID(scene.writer.id), "message_id": uuid.UUID(new_id())}
        tell_rows(connection, direct_message_rule(connection, person, org, **ids, at=hub.clock()))

    with live_hub(hub, free_port(15)) as other:
        streams = [each.stream(browser_key(scene.reader), org=scene.org) for each in (live, other)]
        for stream in streams:
            assert stream.frame().event == "hello"  # type: ignore[union-attr]
        with hub.pool.connection() as one, hub.pool.connection() as two, one.transaction():
            writes(one)
            with two.transaction():
                writes(two)
        for stream in streams:
            told = [stream.frame().data for _each in range(2)]  # type: ignore[union-attr]
            assert told[-1]["unread"] == 2
            assert told[0]["counted_at"] < told[1]["counted_at"]
        with hub.pool.connection() as one, hub.pool.connection() as two, one.transaction():
            writes(one)
            with two.transaction():
                marks = "UPDATE hub.notification SET read_at = %s WHERE recipient_id = %s"
                two.execute(marks, (hub.clock(), person))
        for stream in streams:
            assert stream.frame().data["unread"] == 1  # type: ignore[union-attr]
            assert stream.quiet() == []


@pytest.mark.parametrize("fails", ["the count", "no free connection"])
def test_a_notice_whose_recount_fails_keeps_the_count_of_its_transaction(
    scene: Scene, hub: HubHarness, live: LiveHub, monkeypatch: pytest.MonkeyPatch, fails: str
) -> None:
    """The frame goes out all the same, without a time, so a count the browser gets later replaces it. The listener
    waits for a connection no longer than `RECOUNT_SECONDS`. Without a stream of the person nothing is counted."""
    person, org = uuid.UUID(scene.reader.id), uuid.UUID(scene.org)
    asked: list[object] = []
    lend = hub.pool.connection

    def counting(_connection: object, user: object) -> tuple[int, int]:
        asked.append(user)
        raise psycopg.OperationalError("the database went away")

    def lending(timeout: float | None = None) -> Any:
        if timeout == service_module.RECOUNT_SECONDS:
            asked.append(person)
            raise PoolTimeout("every connection is lent")
        return lend(timeout)

    def tells() -> None:
        ids = {"sender": uuid.UUID(scene.writer.id), "message_id": uuid.UUID(new_id())}
        with lend() as connection, connection.transaction():
            tell_rows(connection, direct_message_rule(connection, person, org, **ids, at=hub.clock()))

    if fails == "the count":
        monkeypatch.setattr(service_module, "counted", counting)
    else:
        monkeypatch.setattr(hub.pool, "connection", lending)
    other = live.stream(browser_key(scene.writer), org=scene.org)
    assert other.frame().event == "hello"  # type: ignore[union-attr]
    tells()
    assert (other.quiet(), asked) == ([], [])
    stream = live.stream(browser_key(scene.reader), org=scene.org)
    assert stream.frame().event == "hello"  # type: ignore[union-attr]
    tells()
    frame = stream.frame()
    assert (frame.event, frame.data["unread"]) == ("notification", 2)  # type: ignore[union-attr]
    assert "counted_at" not in frame.data  # type: ignore[union-attr]
    assert asked == [person]


def test_notices_counted_by_their_sender_wait_for_no_connection_of_the_hub_that_delivers_them(
    scene: Scene, hub: HubHarness, live: LiveHub, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The rows were committed before, so the sender counts them rightly. Two people are connected and the pool lends
    nothing for a count: both frames go out as they were sent, and so does the event behind them. Red on the old state:
    the one listener asked the pool once per person, and every later message waited. A frame without the time of its
    count is still counted again."""
    org, asked, lend = uuid.UUID(scene.org), list[float](), hub.pool.connection
    people = [(actor, uuid.UUID(actor.id)) for actor in (scene.reader, scene.writer)]
    streams = [live.stream(browser_key(actor), org=scene.org) for actor, _person in people]
    for stream in streams:
        assert stream.frame().event == "hello"  # type: ignore[union-attr]

    def lending(timeout: float | None = None) -> Any:
        if timeout == service_module.RECOUNT_SECONDS:
            asked.append(timeout)
            raise PoolTimeout("every connection is lent")
        return lend(timeout)

    monkeypatch.setattr(hub.pool, "connection", lending)
    with lend() as connection:
        with connection.transaction():
            rows = [
                row
                for _actor, person in people
                for row in direct_message_rule(
                    connection, person, org, sender=person, message_id=uuid.UUID(new_id()), at=hub.clock()
                )
            ]
        with connection.transaction():
            counted = with_counts(connection, rows)
            tell_rows(connection, counted)
            tell(connection, Published(Audience("org", org), "pulls", {"org_id": scene.org}))
        for stream, row in zip(streams, counted, strict=True):
            notice, event = stream.frames(2)
            assert (notice.event, notice.data["notification_id"]) == ("notification", str(row.id))
            assert (notice.data["unread"], notice.data["counted_at"]) == (row.unread, row.counted_at)
            assert event.event == "pulls"
        assert asked == []
        with connection.transaction():
            tell_rows(connection, rows[:1])
        assert "counted_at" not in streams[0].frame().data  # type: ignore[union-attr]
        assert len(asked) == 1


def test_a_gap_ends_the_streams_and_screens_of_ended_keys(
    scene: Scene, hub: HubHarness, live: LiveHub, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    """The `close_keys` frame of a revocation may be among the messages a gap stands for: the process looks up the keys
    of what it holds open, again when the lookup fails, and ends what belongs to an ended session or a revoked agent;
    the rest goes on after its resync."""
    agent = stored_agent(hub, uuid.UUID(scene.writer.id))
    ending, revoked, staying = browser_key(scene.reader), agent.signing_key(), browser_key(scene.writer)
    streams = [live.stream(key, org=scene.org) for key in (ending, revoked, staying)]
    for stream in streams:
        assert stream.frame().event == "hello"  # type: ignore[union-attr]
    screens = [relay.Pair(uuid.uuid4(), key=key.key_id) for key in (ending, revoked, staying)]
    monkeypatch.setattr(relay.TUNNELS, "pairs", {pair.request_id: pair for pair in screens})
    monkeypatch.setattr(relay.TUNNELS, "gap_at", None)
    with hub.pool.connection() as connection:
        connection.execute(
            "UPDATE hub.browser_session SET ended_at = %s WHERE key_id = %s", (hub.clock(), ending.key_id)
        )
        connection.execute(
            "UPDATE hub.agent SET state = 'revoked', revoked_at = %s, bundle_ct = NULL WHERE id = %s",
            (hub.clock(), agent.agent_id),
        )
    failures = [RuntimeError("no connection")]
    look_up = service_module.ended_keys

    def failing_once(context: HubContext, keys: Collection[str]) -> set[str]:
        if failures:
            raise failures.pop()
        return look_up(context, keys)

    monkeypatch.setattr(service_module, "KEYS_RETRY_SECONDS", 0.05)
    monkeypatch.setattr(service_module, "ended_keys", failing_once)
    live.service.bus.send_events([GAP])
    assert [stream.ended() for stream in streams[:2]] == [True, True]
    assert streams[2].frame().data == {"reason": "buffer_overflow"}  # type: ignore[union-attr]
    assert not streams[2].ended(0.3)
    assert [pair.reason for pair in screens] == ["key_ended", "key_ended", None]
    assert "could not be checked" in caplog.text
    # a stream opened soon after the gap may have passed the gate before it: it asks for one more check
    checks: list[Collection[str]] = []

    def noted(_context: HubContext, keys: Collection[str]) -> set[str]:
        checks.append(keys)
        return set()

    monkeypatch.setattr(service_module, "ended_keys", noted)
    assert live.stream(staying, org=scene.org).frame().event == "hello"  # type: ignore[union-attr]
    assert wait_for(lambda: checks)
    assert staying.key_id in checks[0]


def test_a_lost_bus_connection_resyncs_every_receiver(scene: Scene, hub: HubHarness, live: LiveHub) -> None:
    stream = live.stream(browser_key(scene.reader), org=scene.org)
    assert stream.frame().event == "hello"  # type: ignore[union-attr]
    device = live.device(hub.keys.device())
    assert device.hint()["type"] == HELLO_TYPE
    first = live.service.bus.listener_pid
    with psycopg.connect(**admin_params(), autocommit=True) as admin:
        admin.execute("SELECT pg_terminate_backend(%s)", (first,))
    assert stream.frame(10).data == {"reason": "buffer_overflow"}  # type: ignore[union-attr]
    assert device.hint(10) == {"type": "reconcile"}
    assert wait_for(lambda: live.service.bus.listener_pid not in (None, first))
