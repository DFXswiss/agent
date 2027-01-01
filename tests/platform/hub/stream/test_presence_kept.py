"""U-HUB-stream (presence kept): the hub keeps a device's last contact time (02-data-model.md section 2.1
`device_presence`, 03-api.md sections 6.2 and 12, migration 0095_device_presence_kept).

A disconnect, the expiry job and a newer connection end a presence row without deleting it: every device list returns
the last heartbeat as `last_seen_at` with `online` false, `null` only for a device without a stored contact, and every
reader that asks whether a device is online (scheduler, failover) treats the ended row as offline even while its last
heartbeat lies within the online window. `device.disconnect` is audited once per going offline.
"""

from __future__ import annotations

from datetime import datetime, timedelta
from typing import Any
from uuid import UUID

import pytest

from agent_hub.crypto.encoding import format_time
from agent_hub.device import pull
from agent_hub.failover import sweep, watchdog
from agent_hub.models import dfx
from agent_hub.platform import fleet
from agent_hub.scheduler import load
from agent_hub.sessions.effects import Effects
from agent_hub.stream import presence
from tests.platform.hub.conftest import HubHarness
from tests.platform.hub.events.support import Scene
from tests.platform.hub.stream.support import CAPACITY

ONE = "hub-one"
TWO = "hub-two"
MEASURED = {**CAPACITY, "cpu_use_pct": 20, "memory_use_pct": 30}
"""The capacity of the first frame of a regular heartbeat; any other frame carries no load measurement (`CAPACITY`)."""
BESIDE = {presence.FRAME, presence.BACK, presence.WHOLE, presence.UNSTEADY, presence.BEFORE}


@pytest.fixture(autouse=True)
def owned(hub: HubHarness, scene: Scene) -> None:
    """The scene's org devices belong to the scene's org (the fixture inserts them with an unrelated owner,
    `tests.platform.hub.stream.support.device_key`), so `presence.connect` accepts them."""
    with hub.pool.connection() as connection, connection.transaction():
        connection.execute(
            "UPDATE hub.device SET owner_org = %s WHERE id = ANY(%s::uuid[])",
            (scene.org, [scene.device.id, scene.other_device.id]),
        )


def _do(hub: HubHarness, work: Any, *args: Any, **kwargs: Any) -> Any:
    with hub.pool.connection() as connection, connection.transaction():
        return work(connection, *args, **kwargs)


def _window(hub: HubHarness) -> int:
    return hub.config.device_online_seconds


def _connect(hub: HubHarness, device: UUID, instance: str) -> tuple[datetime, bool | None]:
    now = hub.clock()
    return now, _do(hub, presence.connect, device, instance, now, _window(hub))


def _row(hub: HubHarness, device: UUID) -> tuple[Any, ...]:
    with hub.pool.connection() as connection:
        found = connection.execute(
            "SELECT hub_instance, last_heartbeat_at, disconnected_at FROM hub.device_presence WHERE device_id = %s",
            (device,),
        ).fetchall()
    assert len(found) == 1
    return tuple(found[0])


def _drained(hub: HubHarness, device: UUID) -> Any:
    with hub.pool.connection() as connection:
        row = connection.execute("SELECT inbox_drained FROM hub.device_presence WHERE device_id = %s", (device,))
        return row.fetchone()[0]  # type: ignore[index]


def _disconnects(hub: HubHarness, device: UUID) -> int:
    with hub.pool.connection() as connection:
        row = connection.execute(
            "SELECT count(*) FROM hub.audit WHERE device_id = %s AND action = 'device.disconnect'", (device,)
        ).fetchone()
    assert row is not None
    return int(row[0])


def _listed(scene: Scene, device: UUID) -> dict[str, tuple[bool, str | None]]:
    """`(online, last_seen_at)` of the device in every list that returns them, and `online` of the workgroup."""
    seen: dict[str, tuple[bool, str | None]] = {}
    org = scene.writer.browser.get(f"/v1/orgs/{scene.org}/devices")
    assert org.status_code == 200, org.text
    item = next(entry for entry in org.json()["devices"] if entry["device_id"] == str(device))
    seen["org"] = (item["online"], item["last_seen_at"])
    mine = scene.writer.browser.get("/v1/me/devices")
    assert mine.status_code == 200, mine.text
    item = next(entry for entry in mine.json()["devices"] if entry["device_id"] == str(device))
    seen["me"] = (item["online"], item["last_seen_at"])
    workgroup = scene.writer.browser.get(f"/v1/workgroups/{scene.wg}")
    assert workgroup.status_code == 200, workgroup.text
    item = next(entry for entry in workgroup.json()["devices"] if entry["device_id"] == str(device))
    seen["workgroup"] = (item["online"], None)
    hub = scene.world.hub
    with hub.pool.connection() as connection:
        devices, _more = fleet._devices(connection, hub.clock(), _window(hub))
    item = next(entry for entry in devices if entry["device_id"] == str(device))
    seen["fleet"] = (item["online"], item["last_seen_at"])
    return seen


def _offline_everywhere(hub: HubHarness, scene: Scene, device: UUID, last_seen: datetime) -> None:
    expected = format_time(last_seen)
    assert _listed(scene, device) == {
        "org": (False, expected),
        "me": (False, expected),
        "workgroup": (False, None),
        "fleet": (False, expected),
    }
    now, window = hub.clock(), _window(hub)
    with hub.pool.connection() as connection:
        assert not presence.is_online(connection, device, now, window)
        assert presence.online_devices(connection, [device], now, window) == set()
        candidates = load.candidates(connection, scene.wg, now, window)
        candidate = next(item for item in candidates if item.device_id == str(device))
        assert not candidate.online
        assert fleet._summary(connection, now, window)["online"] == 0


def test_the_last_heartbeat_survives_a_disconnect(hub: HubHarness, scene: Scene) -> None:
    device = UUID(scene.device.id)
    connected, was_online = _connect(hub, device, ONE)
    assert was_online is False
    hub.clock.advance(5)
    beat = hub.clock()
    beaten = _do(hub, presence.heartbeat, device, instance=ONE, connected_at=connected, now=beat, capacity=CAPACITY)
    assert beaten.current
    _do(hub, pull.record_drained, device, [scene.wg])  # drained while connected: void once the connection ended
    ended = hub.clock.advance(3)  # within the online window of the last heartbeat
    assert _do(hub, presence.disconnect, device, ONE, connected, ended) is True
    assert _row(hub, device) == (ONE, beat, ended)
    _do(hub, pull.record_drained, device, [])  # a pull while away records nothing
    assert _drained(hub, device) == [UUID(scene.wg)]
    _offline_everywhere(hub, scene, device, beat)
    # the connection ended once: a second disconnect and the expiry job audit nothing more
    assert _do(hub, presence.disconnect, device, ONE, connected, hub.clock()) is False
    hub.clock.advance(_window(hub) + 1)
    assert _do(hub, presence.expire, hub.clock(), _window(hub)) == []
    assert _disconnects(hub, device) == 1
    assert _row(hub, device) == (ONE, beat, ended)
    with hub.pool.connection() as connection:
        offline_since = connection.execute("SELECT offline_since FROM hub.device WHERE id = %s", (device,)).fetchone()
    assert offline_since == (ended,)


def test_the_newest_heartbeat_names_the_states_of_the_sessions(hub: HubHarness, scene: Scene) -> None:
    """ADR-371, addenda of 2026-12-31: the row keeps the session states the heartbeats name for the watchdog, each until
    a later frame names the session again or a complete heartbeat left it out; a heartbeat writes no history row for
    them, and a connect keeps them as words from before it. Beside them stand the times of the newest frame, of the
    newest heartbeat, of the newest complete one and since when none was."""
    device, session = UUID(scene.device.id), UUID("01a20000-0000-7000-8000-000000000004")
    other = UUID("01a20000-0000-7000-8000-000000000005")

    def named() -> Any:
        with hub.pool.connection() as connection:
            row = connection.execute("SELECT reported_states FROM hub.device_presence WHERE device_id = %s", (device,))
            return row.fetchone()[0]  # type: ignore[index]

    def kept() -> int:
        with hub.pool.connection() as connection:
            row = connection.execute("SELECT count(*) FROM hub.row_history WHERE table_name = 'device_presence'")
            return int(row.fetchone()[0])  # type: ignore[index]

    connected, _ = _connect(hub, device, ONE)

    def beside(*times: datetime | None, before: dict[str, Any] | None = None) -> dict[str, Any]:
        names = (presence.FRAME, presence.BACK, presence.WHOLE, presence.UNSTEADY)
        stamps = [None if time is None else time.timestamp() for time in times]
        return dict(zip(names, stamps, strict=True)) | {presence.BEFORE: before or {}}

    assert named() == beside(None, None, None, connected)
    first = connected + timedelta(seconds=1)
    before = kept()
    beat = {"instance": ONE, "connected_at": connected, "capacity": MEASURED}
    part = beat | {"capacity": CAPACITY}
    for state, frame in (("agent_starting", beat), ("working", part)):
        now = hub.clock.advance(1)
        assert _do(hub, presence.heartbeat, device, now=now, states={str(session): state}, **frame).current
        assert named() == beside(now, first, None, connected) | {str(session): [state, now.timestamp()]}
        with hub.pool.connection() as connection:
            assert watchdog.heard(connection, device, session, now).named == state
    held = {str(session): ["working", now.timestamp()]}
    for seconds in (1, 20):  # further frames, which name VMs only; however late, they prove nothing
        assert _do(hub, presence.heartbeat, device, now=hub.clock.advance(seconds), states={}, **part).current
        assert named() == beside(hub.clock(), first, None, connected) | held
    second = hub.clock.advance(23)  # the next heartbeat proves the first one complete, however late it is
    assert _do(hub, presence.heartbeat, device, now=second, states={str(other): "idle"}, **beat).current
    words = {str(other): ["idle", second.timestamp()]}
    assert named() == beside(second, second, first, second) | held | words
    third = hub.clock.advance(15)
    assert _do(hub, presence.heartbeat, device, now=third, **beat).current
    assert named() == beside(third, third, second, third) | words  # the device has the first one no more
    assert kept() == before
    assert _do(hub, presence.disconnect, device, ONE, connected, hub.clock.advance(1)) is True
    with hub.pool.connection() as connection:
        # of an ended connection nothing counts
        assert watchdog.heard(connection, device, other, hub.clock()) == watchdog.Heard()
    connected, _ = _connect(hub, device, TWO)
    assert named() == beside(third, None, second, third, before=words)
    assert _do(hub, presence.disconnect, device, TWO, connected, hub.clock.advance(1)) is True
    hub.clock.advance(_window(hub))
    connected, _ = _connect(hub, device, ONE)
    assert named() == beside(third, None, second, third, before=words)  # a further connect changes nothing
    beat |= {"connected_at": connected}
    fourth = hub.clock.advance(1)
    assert _do(hub, presence.heartbeat, device, now=fourth, **beat).current
    assert named() == beside(fourth, fourth, second, third, before=words)  # it proves nothing of another connection
    fifth = hub.clock.advance(15)
    assert _do(hub, presence.heartbeat, device, now=fifth, **beat).current
    assert named() == beside(fifth, fifth, fourth, fifth)


def test_the_states_a_hub_from_before_the_times_wrote_say_nothing_and_go(hub: HubHarness, scene: Scene) -> None:
    """A hub of `develop` from before the times kept the state of a session alone; no release did. Nothing says how old
    it is, so the watchdog does not count it, and the next frame drops it."""
    device, session = UUID(scene.device.id), UUID("01a20000-0000-7000-8000-000000000004")
    connected, _ = _connect(hub, device, ONE)
    states = (
        "UPDATE hub.device_presence SET reported_states = jsonb_build_object(%s::text, 'idle') WHERE device_id = %s"
    )
    assert _old_code(hub, states, session, device) == 1
    with hub.pool.connection() as connection:
        assert watchdog.heard(connection, device, session, hub.clock()).named is None
    beat = {"instance": ONE, "connected_at": connected, "capacity": MEASURED}
    assert _do(hub, presence.heartbeat, device, now=hub.clock.advance(1), states={}, **beat).current
    with hub.pool.connection() as connection:
        row = connection.execute("SELECT reported_states FROM hub.device_presence WHERE device_id = %s", (device,))
        assert set(row.fetchone()[0]) == BESIDE  # type: ignore[index]


def test_a_watchdog_of_the_release_before_reads_no_word_from_before_a_connect(hub: HubHarness, scene: Scene) -> None:
    """Review 2 of #4663: during a rollout it took the state a session had before the connect for one of the present
    connection, judged it at once and could end a session at work. Without a word it waits 45 s from the connect."""
    device, session = UUID(scene.device.id), UUID("01a20000-0000-7000-8000-00000000000e")

    def read() -> Any:
        with hub.pool.connection() as connection:
            row = connection.execute(
                "SELECT p.reported_states -> %s::text FROM hub.device_presence p WHERE p.device_id = %s",
                (str(session), device),
            )
            return row.fetchone()[0]  # type: ignore[index]

    connected, _ = _connect(hub, device, ONE)
    beat = {"instance": ONE, "connected_at": connected, "capacity": MEASURED}
    named = hub.clock()
    assert _do(hub, presence.heartbeat, device, now=named, states={str(session): "idle"}, **beat).current
    assert read() == ["idle", named.timestamp()]
    hub.clock.advance(5)
    connected, _ = _connect(hub, device, TWO)
    beat |= {"instance": TWO, "connected_at": connected}
    assert read() is None
    assert _do(hub, presence.heartbeat, device, now=hub.clock.advance(1), **beat).current  # names a part only
    assert read() is None
    with hub.pool.connection() as connection:  # the present one knows the word and that it is from before
        heard = watchdog.heard(connection, device, session, hub.clock())
    assert (heard.named, heard.before) == ("idle", True)


def test_a_connection_to_a_hub_of_the_release_before_protects_as_there(hub: HubHarness, scene: Scene) -> None:
    """Review 2 of #4663: that release writes no first frame after a silence, so after its first, partial frame the
    session at work the second one names was judged. Its connect protects for 45 s, as its own watchdog has it."""
    device = UUID(scene.device.id)
    session, other = (UUID(f"01a20000-0000-7000-8000-00000000001{n}") for n in "ab")
    _connect(hub, device, ONE)
    connected = hub.clock.advance(60)
    connect = (
        "UPDATE hub.device_presence SET hub_instance = %s, connected_at = %s, last_heartbeat_at = %s,"
        " reported_states = NULL WHERE device_id = %s"
    )
    assert _old_code(hub, connect, TWO, connected, connected, device) == 1
    assert _works(hub, device, session)
    frame = (
        "UPDATE hub.device_presence SET last_heartbeat_at = %s,"
        " reported_states = jsonb_build_object(%s::text, jsonb_build_array('idle', %s::float8)) WHERE device_id = %s"
    )
    now = hub.clock.advance(1)
    assert _old_code(hub, frame, now, str(other), now.timestamp(), device) == 1
    assert _works(hub, device, session)
    assert not _works(hub, device, other)
    now = hub.clock.advance(watchdog.HEARD_SECONDS - 2)
    assert _old_code(hub, frame, now, str(other), now.timestamp(), device) == 1
    assert _works(hub, device, session)
    assert not _works(hub, device, session, 1)


def test_the_hub_keeps_when_a_heartbeat_last_named_a_session_at_work(hub: HubHarness, scene: Scene) -> None:
    """ADR-371, second addendum of 2026-12-31: the time stays when a later frame names the session in another state or
    not at all and over a reconnect, every frame adds its share, and an old entry goes."""
    device = UUID(scene.device.id)
    first, second = (UUID(f"01a20000-0000-7000-8000-00000000000{n}") for n in (4, 5))

    def worked(session: UUID) -> datetime | None:
        with hub.pool.connection() as connection:
            return watchdog.heard(connection, device, session, hub.clock()).worked

    connected, _ = _connect(hub, device, ONE)
    assert worked(first) is None
    beat = {"instance": ONE, "connected_at": connected, "capacity": MEASURED}
    at = hub.clock.advance(1)
    assert _do(hub, presence.heartbeat, device, now=at, states={str(first): "working"}, **beat).current
    assert worked(first) == at
    later = hub.clock.advance(15)
    states = {str(first): "idle", str(second): "working"}
    assert _do(hub, presence.heartbeat, device, now=later, states=states, **beat).current
    assert (worked(first), worked(second)) == (at, later)
    assert _do(hub, presence.heartbeat, device, now=hub.clock.advance(1), **beat).current  # names no session at all
    assert (worked(first), worked(second)) == (at, later)
    connected, _ = _connect(hub, device, TWO)
    assert worked(first) == at
    beat |= {"instance": TWO, "connected_at": connected}
    hub.clock.advance(presence.WORKED_KEPT_SECONDS + 1 - (hub.clock() - at).total_seconds())
    assert _do(hub, presence.heartbeat, device, now=hub.clock(), states={}, **beat).current
    assert (worked(first), worked(second)) == (None, later)
    assert presence.WORKED_KEPT_SECONDS > watchdog.HELD_SECONDS + watchdog.PROMPT_SECONDS


def test_the_times_of_sessions_at_work_are_bounded(
    hub: HubHarness, scene: Scene, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Review 1 of #4613: a device that names ever new sessions does not make the column grow; the newest stay."""
    monkeypatch.setattr(presence, "KEPT_SESSIONS", 3)
    device = UUID(scene.device.id)
    connected, _ = _connect(hub, device, ONE)
    beat = {"instance": ONE, "connected_at": connected, "capacity": MEASURED}
    sessions = [f"01a20000-0000-7000-8000-00000000001{n}" for n in range(5)]
    for session in sessions:
        now = hub.clock.advance(1)
        assert _do(hub, presence.heartbeat, device, now=now, states={session: "working"}, **beat).current
    with hub.pool.connection() as connection:
        row = connection.execute(
            "SELECT worked_at, reported_states FROM hub.device_presence WHERE device_id = %s", (device,)
        ).fetchone()
    assert row is not None
    assert set(row[0]) == set(row[1]) - BESIDE == set(sessions[-3:])


def test_a_session_works_over_a_split_heartbeat_and_a_reconnect(hub: HubHarness, scene: Scene) -> None:
    """Review 2 of #4603: the runner names the sessions before the VMs, so the last frame of a split heartbeat may name
    no session, and a new connection has said nothing before its first heartbeat. In both cases a session the device
    named `working` still counts as working (`watchdog.Heard.works`), until complete heartbeats left it out."""
    device, session = UUID(scene.device.id), UUID("01a20000-0000-7000-8000-000000000006")

    def works(after: float = 0) -> bool:
        return _works(hub, device, session, after)

    connected, _ = _connect(hub, device, ONE)
    beat = {"instance": ONE, "connected_at": connected, "capacity": MEASURED}
    assert works()  # nothing said yet: not judged
    # the two frames of one heartbeat, the second names VMs only
    for states, frame in (({str(session): "working"}, beat), ({}, beat | {"capacity": CAPACITY})):
        assert _do(hub, presence.heartbeat, device, now=hub.clock(), states=states, **frame).current
        assert works()
    # the frames of three heartbeats named it no more: the last of them drops what the first one said
    seen = []
    for _ in range(3):
        assert _do(hub, presence.heartbeat, device, now=hub.clock.advance(15), **beat).current
        seen.append(works())
    assert seen == [True, True, False]
    assert _do(hub, presence.heartbeat, device, now=hub.clock(), states={str(session): "idle"}, **beat).current
    assert not works()  # the newest frame names it: its word counts
    hub.clock.advance(watchdog.HEARD_SECONDS)
    connected, _ = _connect(hub, device, TWO)
    assert works()
    beat |= {"instance": TWO, "connected_at": connected}
    assert _do(hub, presence.heartbeat, device, now=hub.clock.advance(1), states={}, **beat).current
    assert works()  # Review 2 of #4613: the first frame names only a part, the one with this session may still come
    assert _do(hub, presence.heartbeat, device, now=hub.clock.advance(15), states={}, **beat).current
    assert not works()  # the next heartbeat over the same connection proves that the first one was complete


@pytest.mark.parametrize("last", ["idle", "working"])
def test_connections_without_a_heartbeat_are_no_word_of_the_device(hub: HubHarness, scene: Scene, last: str) -> None:
    """Review 1 of #4663: every connect counted as contact, so connections that ended before their first heartbeat hid
    the silence, and a session at work was judged 45 s after the frame that named it."""
    device, session = UUID(scene.device.id), UUID("01a20000-0000-7000-8000-00000000000a")
    connected, _ = _connect(hub, device, ONE)
    beat = {"instance": ONE, "connected_at": connected, "capacity": MEASURED}
    assert _do(hub, presence.heartbeat, device, now=hub.clock(), states={str(session): last}, **beat).current
    for seconds in (20, 13, 14, 25):
        hub.clock.advance(seconds)
        connected, _ = _connect(hub, device, ONE)
        assert _works(hub, device, session)
        assert _works(hub, device, session, 12)
    beat |= {"connected_at": connected}
    seen = []
    for _ in range(3):  # the first frame may name a part of the sessions only; the next one proves it complete
        assert _do(hub, presence.heartbeat, device, now=hub.clock.advance(15), **beat).current
        seen.append(_works(hub, device, session))
    assert seen == [True, False, False]


def test_a_device_that_only_connects_holds_a_session_back_up_to_the_bound(hub: HubHarness, scene: Scene) -> None:
    """A device that never gets a heartbeat through is unsteady from its first connect on, `HELD_SECONDS` at most, and
    no further connect renews that time; a complete heartbeat begins it anew."""
    device, session = UUID(scene.device.id), UUID("01a20000-0000-7000-8000-00000000000b")
    seen = []
    for _ in range(16):
        connected, _ = _connect(hub, device, ONE)
        seen.append(_works(hub, device, session, watchdog.HELD_SECONDS / 15 - 1))
        hub.clock.advance(watchdog.HELD_SECONDS / 15)
    assert seen == [True] * 15 + [False]
    beat = {"instance": ONE, "connected_at": connected, "capacity": MEASURED}
    states = {str(session): "working"}
    for _ in range(2):
        assert _do(hub, presence.heartbeat, device, now=hub.clock.advance(15), states=states, **beat).current
    _connect(hub, device, ONE)
    assert _works(hub, device, session, watchdog.HELD_SECONDS - 1)
    assert not _works(hub, device, session, watchdog.HELD_SECONDS)


def test_a_device_that_was_away_for_long_is_not_judged_before_it_speaks(hub: HubHarness, scene: Scene) -> None:
    """Review 1 of #4663: the bound of an unsteady device began with a connect before the device went away and was over
    when it came back, so a session at work was ended before the first heartbeat could name it."""
    device, session = UUID(scene.device.id), UUID("01a20000-0000-7000-8000-00000000000c")
    connected, _ = _connect(hub, device, ONE)
    beat = {"instance": ONE, "connected_at": connected, "capacity": MEASURED}
    assert _do(hub, presence.heartbeat, device, now=hub.clock(), states={str(session): "working"}, **beat).current
    hub.clock.advance(5)
    connected, _ = _connect(hub, device, ONE)  # it ends without a heartbeat
    assert _do(hub, presence.disconnect, device, ONE, connected, hub.clock.advance(5)) is True
    hub.clock.advance(watchdog.HELD_SECONDS + 300)
    connected, _ = _connect(hub, device, ONE)
    assert _works(hub, device, session)
    assert _works(hub, device, session, _window(hub))
    beat |= {"connected_at": connected}
    seen = []
    for _ in range(3):
        assert _do(hub, presence.heartbeat, device, now=hub.clock.advance(15), **beat).current
        seen.append(_works(hub, device, session))
    assert seen == [True, False, False]


@pytest.mark.parametrize("lost", [True, False])
def test_a_device_with_one_heartbeat_per_connection_hides_a_lost_session_up_to_the_bound(
    hub: HubHarness, scene: Scene, lost: bool
) -> None:
    """Review 1 of #4663: every frame after a silence protected for 45 s again, and connections that end after one frame
    come over 30 s apart, so a lost session was never judged. A session these frames go on naming always is safe."""
    device, session = UUID(scene.device.id), UUID("01a20000-0000-7000-8000-00000000000d")
    began, seen = hub.clock(), []
    for turn in range(80):
        connected, _ = _connect(hub, device, ONE)
        beat = {"instance": ONE, "connected_at": connected, "capacity": MEASURED}
        states = {str(session): "working"} if turn == 0 or not lost else {}
        seen.append((hub.clock(), _works(hub, device, session)))
        now = hub.clock.advance(1)
        assert _do(hub, presence.heartbeat, device, now=now, states=states, **beat).current
        seen += [(now + timedelta(seconds=after), _works(hub, device, session, after)) for after in (0, 48)]
        hub.clock.advance(49)
    bound = began + timedelta(seconds=watchdog.HELD_SECONDS)
    assert seen[-1][0] > bound
    assert [works for _, works in seen] == [not lost or at < bound for at, _ in seen]


def _works(hub: HubHarness, device: UUID, session: UUID, after: float = 0) -> bool:
    now = hub.clock() + timedelta(seconds=after)
    with hub.pool.connection() as connection:
        return watchdog.heard(connection, device, session, now).works


@pytest.mark.parametrize("last", ["idle", "working", None])
def test_a_device_that_reconnects_again_and_again_holds_back_a_lost_session_only_once(
    hub: HubHarness, scene: Scene, last: str | None
) -> None:
    """Review 2 of #4645: every connect began 45 s in which a session the device names no more was not judged, so one
    that connected every 30 s kept a lost session for good, although its complete heartbeats left the session out."""
    device, session = UUID(scene.device.id), UUID("01a20000-0000-7000-8000-000000000007")
    seen = []
    connected, _ = _connect(hub, device, ONE)
    states = {} if last is None else {str(session): last}
    for turn in range(4):
        beat = {"instance": ONE, "connected_at": connected, "capacity": MEASURED}
        assert _do(hub, presence.heartbeat, device, now=hub.clock(), states=states, **beat).current
        states = {}
        hub.clock.advance(15)
        assert _do(hub, presence.heartbeat, device, now=hub.clock(), **beat).current
        hub.clock.advance(14)
        if turn % 2:  # the hub saw the connection end, or the next one took its place
            assert _do(hub, presence.disconnect, device, ONE, connected, hub.clock()) is True
        hub.clock.advance(1)
        connected, _ = _connect(hub, device, ONE)
        seen.append(_works(hub, device, session))
    # its complete heartbeats leave the session out; one never named is judged as of the newest of them at once
    assert seen == [last is not None, False, False, False]


def test_a_heartbeat_that_breaks_off_before_a_reconnect_ends_no_session(hub: HubHarness, scene: Scene) -> None:
    """Review 2 of #4663: a frame that named a part of the sessions, 21 s after the one that named this one at work,
    made the device look heard. Its connection ended, and 46 s after its word the session was judged before the new
    connection had named it."""
    device = UUID(scene.device.id)
    session, other = (UUID(f"01a20000-0000-7000-8000-00000000002{n}") for n in "ab")
    connected, _ = _connect(hub, device, ONE)
    beat = {"instance": ONE, "connected_at": connected, "capacity": MEASURED}
    part = {str(other): "working"}
    states = part | {str(session): "working"}
    assert _do(hub, presence.heartbeat, device, now=hub.clock(), states=states, **beat).current
    assert _do(hub, presence.heartbeat, device, now=hub.clock.advance(21), states=part, **beat).current
    hub.clock.advance(24)
    for _ in range(4):  # as often as a connection ends after a part of a heartbeat, up to the bound of an unsteady one
        connected, _ = _connect(hub, device, TWO)
        assert _works(hub, device, session, 1)
        beat |= {"instance": TWO, "connected_at": connected}
        assert _do(hub, presence.heartbeat, device, now=hub.clock.advance(2), states=part, **beat).current
        assert _works(hub, device, session)
        hub.clock.advance(40)
    assert _do(hub, presence.heartbeat, device, now=hub.clock(), states=part, **beat).current
    assert not _works(hub, device, session)  # the heartbeat before was complete, and it left the session out


def test_no_pattern_of_connections_hides_a_lost_session(hub: HubHarness, scene: Scene) -> None:
    """Review 2 of #4663: in cycles of 90 s with frames for 45 s every pass of the watchdog fell into a time that
    protected, and each cycle began the bound anew. What a complete heartbeat said stays said: from the second cycle on
    every pass judges the session, as of a heartbeat a minute old at most."""
    device, session = UUID(scene.device.id), UUID("01a20000-0000-7000-8000-00000000002c")
    began = hub.clock()
    connected, _ = _connect(hub, device, ONE)
    states, seen = {str(session): "working"}, []
    for cycle in range(5):
        beat = {"instance": ONE, "connected_at": connected, "capacity": MEASURED}
        for second in range(90):
            hub.clock.advance((began + timedelta(seconds=90 * cycle + second) - hub.clock()).total_seconds())
            if second in (0, 15, 30, 45):
                assert _do(hub, presence.heartbeat, device, now=hub.clock(), states=states, **beat).current
                states = {}
            elif second == 46:
                assert _do(hub, presence.disconnect, device, ONE, connected, hub.clock()) is True
            elif second == 63:
                connected, _ = _connect(hub, device, ONE)
            elif second in (19, 79):  # at 49 s the device is away, and the watchdog reads none of its sessions
                with hub.pool.connection() as connection:
                    seen.append(watchdog.heard(connection, device, session, hub.clock()))
    assert [heard.works for heard in seen] == [True] + [False] * 9
    assert all(heard.late is not None and heard.late <= timedelta(seconds=60) for heard in seen)


def test_a_reconnect_does_not_judge_a_session_by_a_word_from_before_it(hub: HubHarness, scene: Scene) -> None:
    """Review 2 of #4603: a session named idle right before a reconnect may work on its prompt since. It is judged once
    the new connection names it, or once two complete heartbeats of it left the session out."""
    device, session = UUID(scene.device.id), UUID("01a20000-0000-7000-8000-000000000008")
    connected, _ = _connect(hub, device, ONE)
    beat = {"instance": ONE, "connected_at": connected, "capacity": MEASURED}
    for _ in range(4):
        assert _do(hub, presence.heartbeat, device, now=hub.clock(), states={str(session): "idle"}, **beat).current
        assert not _works(hub, device, session)
        hub.clock.advance(15)
    connected, _ = _connect(hub, device, TWO)
    assert _works(hub, device, session)
    beat |= {"instance": TWO, "connected_at": connected}
    for seconds in (1, 15):  # the frames of the connection do not name it
        assert _do(hub, presence.heartbeat, device, now=hub.clock.advance(seconds), **beat).current
        assert _works(hub, device, session)
    assert _works(hub, device, session, 300)  # no time alone ends its word
    assert _do(hub, presence.heartbeat, device, now=hub.clock.advance(15), **beat).current
    assert not _works(hub, device, session)
    now = hub.clock.advance(1)
    assert _do(hub, presence.heartbeat, device, now=now, states={str(session): "idle"}, **beat).current
    assert not _works(hub, device, session)


def test_a_word_of_the_connection_before_is_known_by_its_key_and_not_by_its_time(hub: HubHarness, scene: Scene) -> None:
    """Review 1 of #4663: a connect takes its time before the row's lock, so a frame of the connection before it may be
    stored with a later time. Its `idle` counted as a word of the present connection and ended a session at work."""
    device, session = UUID(scene.device.id), UUID("01a20000-0000-7000-8000-00000000000f")
    connected, _ = _connect(hub, device, ONE)
    beat = {"instance": ONE, "connected_at": connected, "capacity": MEASURED}
    later = hub.clock() + timedelta(seconds=2)
    assert _do(hub, presence.heartbeat, device, now=later, states={str(session): "idle"}, **beat).current
    connected, _ = _connect(hub, device, TWO)
    assert connected < later
    assert _works(hub, device, session, 3)


def test_an_early_heartbeat_counts_with_the_one_before_it(hub: HubHarness, scene: Scene) -> None:
    """A device sends one more heartbeat right after a change of its VMs, without a load measurement, like a later frame
    of a split heartbeat. It proves nothing; the next one of the 15 s period does."""
    device, session = UUID(scene.device.id), UUID("01a20000-0000-7000-8000-000000000009")
    connected, _ = _connect(hub, device, ONE)
    beat = {"instance": ONE, "connected_at": connected, "capacity": MEASURED}
    began, seen = hub.clock(), []
    for after in (0, 9, 15, 24, 30, 39, 45):
        states = {} if after else {str(session): "working"}
        now = began + timedelta(seconds=after)
        frame = beat if after % 15 == 0 else beat | {"capacity": CAPACITY}
        assert _do(hub, presence.heartbeat, device, now=now, states=states, **frame).current
        with hub.pool.connection() as connection:
            seen.append(watchdog.heard(connection, device, session, now).works)
    assert seen == [True] * 6 + [False]


def test_the_frames_of_one_heartbeat_may_come_far_apart(hub: HubHarness, scene: Scene) -> None:
    """Review 2 of #4764: a frame 10 s after the first one counted as the next heartbeat, so between the late frames of
    one heartbeat a session at work was judged that only its last frame names."""
    device, session = UUID(scene.device.id), UUID("01a20000-0000-7000-8000-00000000002d")
    connected, _ = _connect(hub, device, ONE)
    beat = {"instance": ONE, "connected_at": connected, "capacity": MEASURED}
    states = {str(session): "working"}
    assert _do(hub, presence.heartbeat, device, now=hub.clock(), states=states, **beat).current
    hub.clock.advance(34)
    connected, _ = _connect(hub, device, TWO)
    beat |= {"instance": TWO, "connected_at": connected}
    part = beat | {"capacity": CAPACITY}
    for seconds, frame, named in ((1, beat, {}), (11, part, {}), (40, part, {}), (1, part, states)):
        assert _do(hub, presence.heartbeat, device, now=hub.clock.advance(seconds), states=named, **frame).current
        assert _works(hub, device, session)
    for still in (True, True, False):  # its next heartbeats leave the session out
        assert _do(hub, presence.heartbeat, device, now=hub.clock.advance(15), **beat).current
        assert _works(hub, device, session) is still


def test_a_device_without_a_load_measurement_hides_a_lost_session_up_to_the_bound(
    hub: HubHarness, scene: Scene
) -> None:
    """Without a measurement no frame proves a heartbeat complete: the bound of an unsteady contact ends the wait, and a
    session the frames go on naming stays safe."""
    device = UUID(scene.device.id)
    lost, kept = (UUID(f"01a20000-0000-7000-8000-00000000003{n}") for n in "ab")
    connected, _ = _connect(hub, device, ONE)
    beat = {"instance": ONE, "connected_at": connected, "capacity": CAPACITY}
    states = {str(lost): "working", str(kept): "working"}
    seen = []
    for _ in range(watchdog.HELD_SECONDS // 15 + 2):
        assert _do(hub, presence.heartbeat, device, now=hub.clock(), states=states, **beat).current
        seen.append((_works(hub, device, lost), _works(hub, device, kept)))
        states = {str(kept): "working"}
        hub.clock.advance(15)
    assert seen == [(True, True)] * (watchdog.HELD_SECONDS // 15) + [(False, True)] * 2


def test_a_device_that_cannot_read_its_sessions_takes_no_protection_away(hub: HubHarness, scene: Scene) -> None:
    """Review 2 of #4764: a failed read of the sessions reached the hub as an empty list, and after 45 s of them a
    session at work was judged. Unknown (`states` None) says nothing of a session, up to the bound of an unsteady
    contact; once the device reads its sessions again, two heartbeats without a session prove that it is lost."""
    device = UUID(scene.device.id)
    session, other = (UUID(f"01a20000-0000-7000-8000-00000000004{n}") for n in "ab")
    connected, _ = _connect(hub, device, ONE)
    beat = {"instance": ONE, "connected_at": connected, "capacity": MEASURED}
    states = {str(session): "working"}

    def times() -> tuple[Any, ...]:
        with hub.pool.connection() as connection:
            row = connection.execute("SELECT reported_states FROM hub.device_presence WHERE device_id = %s", (device,))
            found = row.fetchone()[0]  # type: ignore[index]
        return tuple(found[name] for name in (presence.FRAME, presence.BACK, presence.WHOLE, presence.UNSTEADY))

    named = hub.clock()
    assert _do(hub, presence.heartbeat, device, now=named, states=states, **beat).current
    early = beat | {"capacity": CAPACITY}
    assert _do(hub, presence.heartbeat, device, now=hub.clock.advance(1), states=None, **early).current
    assert times() == (named.timestamp(), named.timestamp(), None, connected.timestamp())  # it says nothing at all
    proof = hub.clock.advance(14)
    for turn in range(watchdog.HELD_SECONDS // 15 - 1):
        assert _do(hub, presence.heartbeat, device, now=hub.clock(), states=None, **beat).current
        # the first one proves the heartbeat before it complete, and none of them is complete itself
        assert times() == (named.timestamp(), None, named.timestamp(), proof.timestamp())
        assert _works(hub, device, session), turn
        hub.clock.advance(15)
    seen = []
    for _ in range(3):  # the device reads its sessions again
        assert _do(hub, presence.heartbeat, device, now=hub.clock(), states={str(other): "idle"}, **beat).current
        seen.append(_works(hub, device, session))
        hub.clock.advance(15)
    assert seen == [True, False, False]


def test_unknown_sessions_hide_a_lost_session_up_to_the_bound(hub: HubHarness, scene: Scene) -> None:
    device, session = UUID(scene.device.id), UUID("01a20000-0000-7000-8000-00000000004c")
    connected, _ = _connect(hub, device, ONE)
    beat = {"instance": ONE, "connected_at": connected, "capacity": MEASURED}
    seen = []
    for _ in range(watchdog.HELD_SECONDS // 15 + 2):
        assert _do(hub, presence.heartbeat, device, now=hub.clock(), states=None, **beat).current
        seen.append(_works(hub, device, session))
        hub.clock.advance(15)
    assert seen == [True] * (watchdog.HELD_SECONDS // 15) + [False] * 2


def test_a_changed_capacity_is_kept(hub: HubHarness, scene: Scene) -> None:
    """Rule E-66: a heartbeat with another capacity overwrites `device.capacity` (`presence.heartbeat`); the old
    capacity stays in `hub.row_history` (scope: the device) and the device list serves the new one."""
    device = UUID(scene.device.id)
    connected, _ = _connect(hub, device, ONE)
    beat = {"now": hub.clock.advance(1), "instance": ONE, "connected_at": connected}
    with hub.pool.connection() as connection:
        [(before,)] = connection.execute("SELECT capacity FROM hub.device WHERE id = %s", (device,)).fetchall()
    changed = {**before, **{key: value + 1 for key, value in CAPACITY.items() if isinstance(value, int)}}
    assert changed != before
    assert _do(hub, presence.heartbeat, device, capacity=changed, **beat).capacity_changed
    listed = scene.writer.browser.get(f"/v1/orgs/{scene.org}/devices").json()["devices"]
    item = next(entry for entry in listed if entry["device_id"] == str(device))
    assert {key: item["capacity"][key] for key in CAPACITY if key in item["capacity"]} == {
        key: changed[key] for key in CAPACITY if key in item["capacity"]
    }
    with hub.pool.connection() as connection:
        kept = connection.execute(
            "SELECT old_values -> 'capacity', sel_kind, sel_id FROM hub.row_history"
            " WHERE table_name = 'device' AND row_key ->> 'id' = %s AND old_values ? 'capacity'",
            (str(device),),
        ).fetchall()
    assert kept == [(before, "device", device)]


def test_the_last_heartbeat_survives_the_expiry(hub: HubHarness, scene: Scene) -> None:
    device = UUID(scene.device.id)
    connected, _ = _connect(hub, device, ONE)
    expired = hub.clock.advance(_window(hub))
    assert _do(hub, presence.expire, expired, _window(hub)) == [device]
    assert _row(hub, device) == (ONE, connected, expired)
    _offline_everywhere(hub, scene, device, connected)
    # a late heartbeat of the expired connection neither revives the row nor moves its time; it ends the socket
    late = hub.clock.advance(1)
    result = _do(hub, presence.heartbeat, device, instance=ONE, connected_at=connected, now=late, capacity=CAPACITY)
    assert not result.current
    assert _row(hub, device) == (ONE, connected, expired)
    # the socket's own disconnect afterwards and the next expiry run do not audit the going offline again
    assert _do(hub, presence.disconnect, device, ONE, connected, late) is False
    assert _do(hub, presence.expire, hub.clock.advance(_window(hub)), _window(hub)) == []
    assert _disconnects(hub, device) == 1


def test_a_newer_connection_takes_the_row_over_and_its_end_keeps_the_time(hub: HubHarness, scene: Scene) -> None:
    device = UUID(scene.device.id)
    first, _ = _connect(hub, device, ONE)
    hub.clock.advance(2)
    second, was_online = _connect(hub, device, TWO)
    assert was_online is True  # the first connection was online: no change of the online state
    hub.clock.advance(1)
    assert _do(hub, presence.disconnect, device, ONE, first, hub.clock()) is False  # the row is not the first one's
    assert _row(hub, device) == (TWO, second, None)
    assert _disconnects(hub, device) == 0
    ended = hub.clock.advance(1)
    assert _do(hub, presence.disconnect, device, TWO, second, ended) is True
    assert _row(hub, device) == (TWO, second, ended)
    assert _disconnects(hub, device) == 1
    _offline_everywhere(hub, scene, device, second)


def test_a_connect_after_an_ended_connection_announces_the_device_online(hub: HubHarness, scene: Scene) -> None:
    device = UUID(scene.device.id)
    first, _ = _connect(hub, device, ONE)
    assert _do(hub, presence.disconnect, device, ONE, first, hub.clock.advance(1)) is True
    hub.clock.advance(1)
    # the ended row's heartbeat is still within the window, yet the device was offline: the connect is a change
    again, was_online = _connect(hub, device, TWO)
    assert was_online is False
    assert _row(hub, device) == (TWO, again, None)
    with hub.pool.connection() as connection:
        assert presence.is_online(connection, device, hub.clock(), _window(hub))
    assert _listed(scene, device)["org"] == (True, format_time(again))


def _old_code(hub: HubHarness, statement: str, *params: object) -> int:
    """A write of the previous hub code (before 0095_device_presence_kept); the number of rows it changed."""
    with hub.pool.connection() as connection, connection.transaction():
        return connection.execute(statement, params).rowcount


def test_the_previous_hub_code_keeps_the_rule(hub: HubHarness, scene: Scene) -> None:
    """During a rollout the previous hub code writes the rows without naming `disconnected_at` (migration
    0095_device_presence_kept, trigger `device_presence_kept`): its connect counts as online, its heartbeat of an ended
    connection finds no row, and its disconnect and expiry never delete the row of an ended connection."""
    device = UUID(scene.device.id)
    first, _ = _connect(hub, device, ONE)
    assert _do(hub, presence.disconnect, device, ONE, first, hub.clock.advance(1)) is True
    again = hub.clock.advance(1)
    with hub.pool.connection() as connection, connection.transaction():
        connection.execute(  # the connect of the previous release (before 0095_device_presence_kept)
            "INSERT INTO hub.device_presence (device_id, hub_instance, connected_at, last_heartbeat_at)"
            " VALUES (%s, %s, %s, %s) ON CONFLICT (device_id) DO UPDATE SET hub_instance = EXCLUDED.hub_instance,"
            " connected_at = EXCLUDED.connected_at, last_heartbeat_at = EXCLUDED.last_heartbeat_at,"
            " inbox_drained = NULL",
            (device, TWO, again, again),
        )
    assert _row(hub, device) == (TWO, again, None)
    with hub.pool.connection() as connection:
        assert presence.is_online(connection, device, hub.clock(), _window(hub))
    ended = hub.clock.advance(1)
    assert _do(hub, presence.disconnect, device, TWO, again, ended) is True
    # its heartbeat of the ended connection finds no row (the socket closes) and changes nothing
    heartbeat = (
        "UPDATE hub.device_presence SET last_heartbeat_at = %s"
        " WHERE device_id = %s AND hub_instance = %s AND connected_at = %s RETURNING 1"
    )
    assert _old_code(hub, heartbeat, hub.clock.advance(1), device, TWO, again) == 0
    # its disconnect and its expiry leave the row of the ended connection with its last contact time
    disconnect = "DELETE FROM hub.device_presence WHERE device_id = %s AND hub_instance = %s AND connected_at = %s"
    assert _old_code(hub, disconnect, device, TWO, again) == 0
    expiry = "DELETE FROM hub.device_presence WHERE last_heartbeat_at <= %s"
    assert _old_code(hub, expiry, hub.clock.advance(_window(hub) + 1)) == 0
    assert _row(hub, device) == (TWO, again, ended)
    # its delete of a connection that has not ended reports the row (it audits the going offline once) and the row
    # comes back as ended with its last contact time
    live, _ = _connect(hub, device, ONE)
    gone = "DELETE FROM hub.device_presence WHERE device_id = %s RETURNING device_id"
    assert _old_code(hub, gone, device) == 1
    kept = _row(hub, device)
    assert kept[:2] == (ONE, live)
    assert kept[2] is not None
    assert _old_code(hub, gone, device) == 0  # now ended: its next delete finds nothing


def test_a_device_that_never_connected_has_no_last_contact(scene: Scene) -> None:
    device = UUID(scene.other_device.id)
    assert _listed(scene, device) == {
        "org": (False, None),
        "me": (False, None),
        "workgroup": (False, None),
        "fleet": (False, None),
    }


def test_the_failover_counts_an_ended_connection_as_offline(hub: HubHarness, scene: Scene) -> None:
    device = UUID(scene.device.id)
    connected, _ = _connect(hub, device, ONE)
    ended = hub.clock.advance(1)
    assert _do(hub, presence.disconnect, device, ONE, connected, ended) is True
    failover = hub.config.device_failover_seconds
    with hub.pool.connection() as connection, connection.transaction():
        # the deadline has passed (moved back here), while the last heartbeat is still within the online window
        connection.execute(
            "UPDATE hub.device SET offline_since = offline_since - make_interval(secs => %s) WHERE id = %s",
            (failover, device),
        )
    with hub.pool.connection() as connection:
        assert str(device) in sweep.failed_devices(connection, hub.clock(), failover, _window(hub))


def _interrupted(hub: HubHarness, scene: Scene) -> tuple[UUID, UUID]:
    task, session = scene.start_session()
    with hub.pool.connection() as connection, connection.transaction():
        connection.execute("UPDATE hub.session SET interrupted_at = %s WHERE id = %s", (hub.clock(), session))
    return UUID(task), UUID(session)


def _interruption_ended(hub: HubHarness, session: UUID) -> Any:
    with hub.pool.connection() as connection:
        row = connection.execute("SELECT interruption_ended_at FROM hub.session WHERE id = %s", (session,)).fetchone()
    assert row is not None
    return row[0]


def test_an_ended_connection_does_not_end_an_interruption(hub: HubHarness, scene: Scene) -> None:
    device = UUID(scene.device.id)
    task, session = _interrupted(hub, scene)
    connected, _ = _connect(hub, device, ONE)
    ended = hub.clock.advance(1)
    assert _do(hub, presence.disconnect, device, ONE, connected, ended) is True
    _do(hub, sweep.resume, task, hub.clock(), _window(hub), Effects())
    assert _interruption_ended(hub, session) is None
    # the same device connected again is back in time
    _connect(hub, device, TWO)
    _do(hub, sweep.resume, task, hub.clock(), _window(hub), Effects())
    assert _interruption_ended(hub, session) == hub.clock()


def _watched(hub: HubHarness) -> list[UUID]:
    now = hub.clock()
    with hub.pool.connection() as connection:
        rows = connection.execute(
            watchdog._WATCHED,
            (
                list(watchdog.MAX_SECONDS),
                list(watchdog.WAITING),
                list(watchdog.HOLDING_REASONS),
                now - timedelta(seconds=watchdog.PROMPT_SECONDS),
                load.online_after(now, _window(hub)),
            ),
        ).fetchall()
    return [UUID(str(row[0])) for row in rows]


def test_the_watchdog_leaves_the_sessions_of_an_ended_connection_alone(hub: HubHarness, scene: Scene) -> None:
    device = UUID(scene.device.id)
    _task, session = scene.start_session()
    with hub.pool.connection() as connection, connection.transaction():
        connection.execute("UPDATE hub.session SET state = 'stopping' WHERE id = %s", (session,))
    connected, _ = _connect(hub, device, ONE)
    assert UUID(session) in _watched(hub)
    assert _do(hub, presence.disconnect, device, ONE, connected, hub.clock.advance(1)) is True
    assert UUID(session) not in _watched(hub)


def test_the_dfx_issuer_must_hold_a_connection_that_has_not_ended(hub: HubHarness, scene: Scene) -> None:
    issuer = scene.world.device("platform")
    device = UUID(issuer.id)
    with hub.pool.connection() as connection, connection.transaction():
        connection.execute(
            "INSERT INTO hub.dfx_issuer (device_id, announced_at) VALUES (%s, %s)", (device, hub.clock())
        )
    connected, _ = _connect(hub, device, ONE)
    with hub.pool.connection() as connection:
        assert dfx.issuer(connection, hub.clock(), _window(hub)) == device
    assert _do(hub, presence.disconnect, device, ONE, connected, hub.clock.advance(1)) is True
    with hub.pool.connection() as connection:
        assert dfx.issuer(connection, hub.clock(), _window(hub)) is None
