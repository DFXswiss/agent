"""U-HUB-stream (devices): `GET /v1/device/ws` on a real uvicorn server with a `websockets` client - the signed
upgrade, refused keys, hints (contracts/ws/device/), heartbeats → `device_presence` and `device.capacity`, the
presence signals and audit rows, the offline timeout, invalid frames, superseded sockets, overflow and shutdown
(03-api.md section 6.2, 02-data-model.md section 2.1)."""

from __future__ import annotations

import asyncio
import dataclasses
import json
import threading
import uuid
from typing import Any

import pytest
from starlette.websockets import WebSocket
from websockets.exceptions import InvalidStatus

from agent_hub.device import features
from agent_hub.stream import presence
from agent_hub.stream.bus import decode, encode
from agent_hub.stream.publish import UNCONSUMED, Audience, Published, hint, publish
from agent_hub.stream.ws import FrameInvalid, parse_heartbeat, read_heartbeat
from agent_runner.sync.ws import FEATURES_HEADER
from tests.platform.hub.conftest import HubHarness, contracts_registry
from tests.platform.hub.events.support import Scene
from tests.platform.hub.orgs.support import new_id
from tests.platform.hub.stream.support import (
    CAPACITY,
    LiveHub,
    device_key,
    free_port,
    live_hub,
    signed_headers,
    wait_for,
)

HELLO = {"type": "hello", "hub_time": "2026-11-21T12:00:00.123Z"}
Emitted = list[tuple[str, dict[str, Any]]]


def _rows(hub: HubHarness, query: str, *params: object) -> list[tuple[Any, ...]]:
    with hub.pool.connection() as connection:
        return connection.execute(query, params).fetchall()


def _presence(hub: HubHarness, device: uuid.UUID) -> list[tuple[Any, ...]]:
    """The row of the device's connection while it has not ended (an ended row stays, `test_presence_kept.py`)."""
    query = "SELECT hub_instance FROM hub.device_presence WHERE device_id = %s AND disconnected_at IS NULL"
    return _rows(hub, query, device)


def _audit(hub: HubHarness, device: uuid.UUID) -> list[tuple[str, dict[str, Any]]]:
    rows = _rows(hub, "SELECT action, detail FROM hub.audit WHERE device_id = %s ORDER BY seq", device)
    for action, detail in rows:
        contracts_registry().validate(f"audit/{action}.json", detail)
    return [(str(action), dict(detail)) for action, detail in rows]


def test_connect_heartbeat_disconnect(hub: HubHarness, live: LiveHub, emitted: Emitted) -> None:
    key = hub.keys.device()
    device = key.principal.principal_id
    assert device is not None
    client = live.device(key)
    assert client.hint() == HELLO
    assert _presence(hub, device) == [(live.service.instance,)]
    assert wait_for(lambda: ("device.presence", {"device_id": device, "online": 1}) in emitted)
    client.heartbeat(
        sessions=[{"session_id": new_id(), "state": "working"}], vms=[{"vm_id": "vm-0123abcd", "state": "running"}]
    )
    capacity = wait_for(lambda: _rows(hub, "SELECT capacity FROM hub.device WHERE id = %s", device)[0][0] == CAPACITY)
    assert capacity
    assert wait_for(lambda: ("device.capacity", {"device_id": device}) in emitted)
    client.heartbeat()
    client.heartbeat({**CAPACITY, "pool_ready": 3})
    assert wait_for(lambda: [name for name, _ in emitted].count("device.capacity") == 2)
    with hub.pool.connection() as connection:
        assert presence.is_online(connection, device, hub.clock(), hub.config.device_online_seconds)
        assert presence.online_devices(connection, [], hub.clock(), 30) == set()
    client.close()
    assert wait_for(lambda: _presence(hub, device) == [])
    assert wait_for(lambda: ("device.presence", {"device_id": device, "online": 0}) in emitted)
    assert _audit(hub, device) == [("device.connect", {"channel": "ws"}), ("device.disconnect", {"channel": "ws"})]


def test_reconnect_within_the_window_is_not_a_presence_change(hub: HubHarness, live: LiveHub, emitted: Emitted) -> None:
    """The device was online and is: no `device.presence`. But the new connection may name another runner or host, so
    `device.renewed` says it, and what shows the device follows at once (ADR-4753)."""
    key = hub.keys.device()
    device = key.principal.principal_id
    assert device is not None
    first = live.device(key)
    assert first.hint() == HELLO
    second = live.device(key)
    assert second.hint() == HELLO
    assert first.close_code() == 1008  # superseded
    second.heartbeat()
    assert wait_for(lambda: [name for name, _ in emitted].count("device.capacity") == 1)
    assert [ids["online"] for name, ids in emitted if name == "device.presence"] == [1]
    assert [ids for name, ids in emitted if name == "device.renewed"] == [{"device_id": device}]  # the second alone
    assert _presence(hub, device) == [(live.service.instance,)]  # the old socket's disconnect left the new row


@pytest.mark.parametrize("ends", ["shutdown", "no-accept"])
def test_a_reconnect_that_never_becomes_a_socket_is_announced(
    hub: HubHarness, live: LiveHub, emitted: Emitted, monkeypatch: pytest.MonkeyPatch, ends: str
) -> None:
    """The new connection took the place of the old one in the database, and then the hub shuts down or the upgrade
    fails: the device is offline, and everybody is told, also that it connected anew, perhaps under another name."""
    key = hub.keys.device()
    device = key.principal.principal_id
    assert device is not None
    assert live.device(key).hint() == HELLO
    assert wait_for(lambda: ("device.presence", {"device_id": device, "online": 1}) in emitted)

    async def broken(*_args: Any, **_options: Any) -> None:
        raise RuntimeError("the client went away")

    if ends == "shutdown":
        monkeypatch.setattr(live.service, "is_closing", lambda: True)
    else:
        monkeypatch.setattr(WebSocket, "accept", broken)
    with pytest.raises(InvalidStatus):
        live.device(key)
    assert wait_for(lambda: ("device.presence", {"device_id": device, "online": 0}) in emitted)
    assert [ids for name, ids in emitted if name == "device.renewed"] == [{"device_id": device}]
    assert _presence(hub, device) == []


@pytest.mark.parametrize("online", [False, True], ids=["new", "reconnect"])
def test_a_connection_cancelled_during_its_write_is_ended_and_announced(
    hub: HubHarness, live: LiveHub, emitted: Emitted, monkeypatch: pytest.MonkeyPatch, online: bool
) -> None:
    """The thread that stores the connection commits though nobody waits for it any more: the device is offline then,
    and everybody is told."""
    key = hub.keys.device()
    device = key.principal.principal_id
    assert device is not None
    if online:
        assert live.device(key).hint() == HELLO
        assert wait_for(lambda: ("device.presence", {"device_id": device, "online": 1}) in emitted)
    stored, goes_on, connect = threading.Event(), threading.Event(), presence.connect

    def slow(*args: Any, **options: Any) -> bool | None:
        found = connect(*args, **options)
        stored.set()
        assert goes_on.wait(20)
        return found

    monkeypatch.setattr(presence, "connect", slow)

    async def cancelled() -> None:
        never_used: Any = None
        serving = asyncio.create_task(live.service.run_device(never_used, device))
        assert await asyncio.to_thread(stored.wait, 20)
        serving.cancel()
        await asyncio.sleep(0.05)
        goes_on.set()
        with pytest.raises(asyncio.CancelledError):
            await serving

    asyncio.run(cancelled())
    assert _presence(hub, device) == []
    assert emitted[-1] == ("device.presence", {"device_id": device, "online": 0})
    assert [ids for name, ids in emitted if name == "device.renewed"] == [{"device_id": device}] * online


def test_hints_reach_only_the_addressed_device(scene: Scene, hub: HubHarness, live: LiveHub) -> None:
    first = live.device(device_key(hub.keys, scene.device, scene.org))
    second = live.device(device_key(hub.keys, scene.other_device, scene.org))
    assert first.hint() == HELLO
    assert second.hint() == HELLO
    session = new_id()
    hint(uuid.UUID(scene.device.id), "session.start", {"session_id": session})
    assert first.hint() == {"type": "session.start", "session_id": session}
    response = scene.post(scene.writer, scene.wg_event(scene.writer))
    seq = response.json()["results"][0]["scope_seq"]
    events = {"type": "events", "scope_id": scene.wg, "scope_seq": seq}
    assert first.hint() == events
    assert second.hint() == events
    hint(uuid.UUID(scene.other_device.id), "reconcile")
    assert second.hint() == {"type": "reconcile"}
    with pytest.raises(TimeoutError):
        first.hint(timeout=0.3)
    hint(uuid.UUID(new_id()), "reconcile")  # a device that is not connected: dropped, never queued


def test_the_hint_of_an_unconsumed_kind_reaches_only_runners_without_self_pull(hub: HubHarness, live: LiveHub) -> None:
    """ADR-1191: the `events` hint marked with the internal field `UNCONSUMED` (an event of a kind no device consumes)
    goes to a runner that did not announce `wait.self_pull` - one with other features or with no `Agent-Features`
    header at all - which still waits for any pull to settle a remote subagent, as the same frame as before, without
    the field; it goes to no runner that announced it. The feature is the one the socket holds, so no statement reads
    it. The hint of a consumed kind reaches every runner. On the bus the marked hint stays an `events` frame, which a
    hub process of an earlier release decodes and delivers like any other."""
    path = "/v1/device/ws"
    announced = {
        "self_pull": f"log.admit,{features.SELF_PULL}",
        "other": "log.admit",
        "none": None,
    }
    clients: dict[str, Any] = {}
    ids: dict[str, uuid.UUID] = {}
    for name, value in announced.items():
        key = hub.keys.device()
        headers = signed_headers(key, live.clock, path)
        clients[name] = live.device(key, headers=headers if value is None else headers | {FEATURES_HEADER: value})
        assert clients[name].hint() == HELLO
        device = key.principal.principal_id
        assert device is not None
        ids[name] = device
    assert [live.service.devices[ids[name]].self_pull for name in announced] == [True, False, False]
    scope = new_id()
    for seq, marked in ((1, True), (2, False)):
        data: dict[str, object] = {"scope_id": scope, "scope_seq": seq} | ({UNCONSUMED: True} if marked else {})
        for name in announced:
            publish(Audience("device", ids[name]), "events", data)
    for name in ("other", "none"):
        assert clients[name].hint() == {"type": "events", "scope_id": scope, "scope_seq": 1}  # without the field
        assert clients[name].hint() == {"type": "events", "scope_id": scope, "scope_seq": 2}
    assert clients["self_pull"].hint() == {"type": "events", "scope_id": scope, "scope_seq": 2}  # seq 1 left out
    with pytest.raises(TimeoutError):
        clients["self_pull"].hint(timeout=0.3)
    # over the bus to another process: an `events` frame like any other, which `decode` (and its `check`) of a process
    # of an earlier release, which knows no `UNCONSUMED`, accepts as well
    sent = Published(Audience("device", ids["none"]), "events", {"scope_id": scope, "scope_seq": 1, UNCONSUMED: True})
    message = decode(encode("other-instance", sent))
    assert (message.item.frame, dict(message.item.data), message.oversized) == ("events", dict(sent.data), False)


def test_refused_keys_and_devices(hub: HubHarness, live: LiveHub) -> None:
    refused = [
        hub.keys.device(state="pending_certification"),
        hub.keys.device(state="decertified"),
        hub.keys.device(state="removed"),
        hub.keys.session(),
    ]
    for key in refused:
        with pytest.raises(InvalidStatus) as error:
            live.device(key)
        assert error.value.response.status_code == 403
    good = hub.keys.device()
    headers = signed_headers(good, live.clock, "/v1/device/ws")
    with pytest.raises(InvalidStatus):
        live.device(good, headers={**headers, "Agent-Signature": headers["Agent-Signature"][::-1]})
    with pytest.raises(InvalidStatus):
        live.device(good, headers={})
    with pytest.raises(InvalidStatus):
        live.device(good, headers=headers | {"Agent-Key": "device." + "0" * 32})


def test_decertified_hint_closes_the_socket(hub: HubHarness, live: LiveHub) -> None:
    key = hub.keys.device()
    client = live.device(key)
    assert client.hint() == HELLO
    hint(key.principal.principal_id, "decertified")  # type: ignore[arg-type]
    assert client.hint() == {"type": "decertified"}
    assert client.close_code() == 1008


def test_a_device_that_is_no_longer_active_is_closed_at_its_heartbeat(hub: HubHarness, live: LiveHub) -> None:
    key = hub.keys.device()
    client = live.device(key)
    assert client.hint() == HELLO
    with hub.pool.connection() as connection:
        connection.execute("UPDATE hub.device SET state = 'removed' WHERE id = %s", (key.principal.principal_id,))
    client.heartbeat()
    assert client.close_code() == 1008


def test_a_presence_row_taken_over_closes_the_socket(hub: HubHarness, live: LiveHub) -> None:
    key = hub.keys.device()
    device = key.principal.principal_id
    assert device is not None
    client = live.device(key)
    assert client.hint() == HELLO
    with hub.pool.connection() as connection:
        connection.execute("UPDATE hub.device_presence SET hub_instance = 'other' WHERE device_id = %s", (device,))
    client.heartbeat()
    assert client.close_code() == 1008
    assert wait_for(lambda: device not in live.service.devices)
    assert [action for action, _ in _audit(hub, device)] == ["device.connect"]  # the row was not this socket's
    assert _presence(hub, device) == [("other",)]


@pytest.mark.parametrize(
    ("frame", "code"),
    [
        (b"\x00binary", 1003),
        ("{", 1008),
        (json.dumps({"type": "status"}), 1008),
        ("x" * (64 * 1024 + 1), 1009),
    ],
)
def test_invalid_frames_close_the_socket(hub: HubHarness, live: LiveHub, frame: str | bytes, code: int) -> None:
    client = live.device(hub.keys.device())
    assert client.hint() == HELLO
    client.send_raw(frame)
    assert client.close_code() == code


def test_missing_heartbeats_close_the_socket(hub: HubHarness, emitted: Emitted) -> None:
    config = dataclasses.replace(hub.config, device_online_seconds=1)
    with live_hub(hub, free_port(16), config=config) as served:
        key = hub.keys.device()
        device = key.principal.principal_id
        client = served.device(key)
        assert client.hint() == HELLO
        assert client.close_code(timeout=5) == 1008
        assert wait_for(lambda: _presence(hub, device) == [])  # type: ignore[arg-type]
        assert wait_for(lambda: ("device.presence", {"device_id": device, "online": 0}) in emitted)


def test_a_heartbeat_stores_the_states_it_names(hub: HubHarness, live: LiveHub) -> None:
    """ADR-371, addendum of 2026-12-31: the session list of the frame reaches the presence row, for the watchdog."""
    key, session = hub.keys.device(), new_id()
    client = live.device(key)
    assert client.hint() == HELLO

    def named() -> Any:
        """The state of each session; the entries beside them (`presence.FRAME` to `UNSTEADY`) are bare times."""
        with hub.pool.connection() as connection:
            row = connection.execute(
                "SELECT reported_states FROM hub.device_presence WHERE device_id = %s", (key.principal.principal_id,)
            ).fetchone()
        return {name: value[0] for name, value in row[0].items() if isinstance(value, list)} if row else None

    client.heartbeat(sessions=[{"session_id": session, "state": "working"}])
    assert wait_for(lambda: named() == {session: "working"})
    client.heartbeat(sessions=[{"session_id": session, "state": "idle"}])
    assert wait_for(lambda: named() == {session: "idle"})
    # a device that could not read its sessions says so; the hub takes the frame and keeps the word it has
    device, changed = key.principal.principal_id, {**CAPACITY, "pool_ready": 7}
    client.heartbeat(changed, sessions=None)
    assert wait_for(lambda: _rows(hub, "SELECT capacity FROM hub.device WHERE id = %s", device)[0][0] == changed)
    assert named() == {session: "idle"}


def test_hint_overflow_leaves_one_reconcile(hub: HubHarness, live: LiveHub) -> None:
    live.service.hint_buffer = 2
    key = hub.keys.device()
    client = live.device(key)
    assert client.hint() == HELLO
    device = key.principal.principal_id
    sessions = [new_id() for _ in range(5)]

    def burst() -> None:
        socket = live.service.devices[device]  # type: ignore[index]
        for session in sessions:
            socket.offer("session.start", {"session_id": session})

    live.service.loop.call_soon_threadsafe(burst)  # type: ignore[union-attr]
    assert client.hint() == {"type": "reconcile"}
    assert client.hint() == {"type": "session.start", "session_id": sessions[-1]}


def test_shutdown_closes_sockets_and_refuses_new_ones(hub: HubHarness, live: LiveHub) -> None:
    key = hub.keys.device()
    client = live.device(key)
    assert client.hint() == HELLO
    live.service.loop.call_soon_threadsafe(live.service.close_all)  # type: ignore[union-attr]
    assert client.close_code() == 1012
    with pytest.raises(InvalidStatus):
        live.device(key)


def test_heartbeat_parser_refuses_everything_else() -> None:
    good = {"type": "heartbeat", "capacity": dict(CAPACITY), "sessions": [], "vms": []}
    assert parse_heartbeat(json.dumps(good)) == CAPACITY
    # ADR-075 section 2: optional counters and settings
    more = {**CAPACITY, "cpus": 18, "sessions_active": 16}
    assert parse_heartbeat(json.dumps({**good, "capacity": more})) == more
    session = {"session_id": new_id(), "state": "idle"}
    assert read_heartbeat(json.dumps({**good, "sessions": [session]})) == (CAPACITY, {session["session_id"]: "idle"})
    assert read_heartbeat(json.dumps({**good, "sessions": None})) == (CAPACITY, None)  # unknown, not "none"
    invalid: list[Any] = [
        {**good, "vms": None},
        [],
        {**good, "type": "status"},
        {**good, "extra": 1},
        {**good, "capacity": []},
        {**good, "capacity": {**CAPACITY, "more": 1}},
        {**good, "capacity": {**CAPACITY, "pool_ready": -1}},
        {**good, "capacity": {**CAPACITY, "pool_ready": True}},
        {**good, "capacity": {**CAPACITY, "pool_ready": 2**53}},
        {**good, "sessions": {}},
        {**good, "sessions": [session] * 1001},
        {**good, "sessions": ["x"]},
        {**good, "sessions": [{**session, "more": 1}]},
        {**good, "sessions": [{**session, "session_id": "nope"}]},
        {**good, "sessions": [{**session, "session_id": 7}]},
        {**good, "sessions": [{**session, "state": "gone"}]},
        {**good, "vms": [{"vm_id": "vm-xyz", "state": "running"}]},
    ]
    invalid += [
        {**good, "capacity": {**CAPACITY, "features": ["vm.choice"]}},
        {**good, "capacity": {**CAPACITY, "vms_max": -1}},  # a counter of an older runner is checked, then dropped
    ]
    for frame in invalid:
        with pytest.raises(FrameInvalid):
            parse_heartbeat(json.dumps(frame))
    with pytest.raises(FrameInvalid):
        parse_heartbeat("not json")


def test_an_org_device_removed_from_its_org_is_closed_at_its_heartbeat(
    scene: Scene, hub: HubHarness, live: LiveHub
) -> None:
    client = live.device(device_key(hub.keys, scene.device, scene.org))
    assert client.hint() == HELLO
    device = uuid.UUID(scene.device.id)
    with hub.pool.connection() as connection:
        connection.execute(
            "UPDATE hub.org_member SET removed_seq = 999 WHERE org_id = %s AND principal_id = %s", (scene.org, device)
        )
    client.heartbeat()
    assert client.close_code() == 1008
    presence = "SELECT action, org_id::text FROM hub.audit WHERE device_id = %s AND action LIKE 'device.%%connect'"
    assert wait_for(lambda: len(_rows(hub, presence, device)) == 2)
    orgs = _rows(hub, presence + " ORDER BY seq", device)
    assert orgs == [("device.connect", scene.org), ("device.disconnect", scene.org)]


def _features(hub: HubHarness, device: uuid.UUID) -> list[str]:
    return list(_rows(hub, "SELECT features FROM hub.device WHERE id = %s", device)[0][0])


def test_announced_features_are_recorded_and_replaced_on_every_connection(hub: HubHarness, live: LiveHub) -> None:
    key = hub.keys.device()
    device = key.principal.principal_id
    assert device is not None
    headers = signed_headers(key, live.clock, "/v1/device/ws")
    first = live.device(key, headers=headers | {"Agent-Features": "log.admit, Bad Token,,x" + "y" * 40 + ",beta-2"})
    assert first.hint() == HELLO
    assert _features(hub, device) == ["beta-2", "log.admit"]
    first.close()
    assert wait_for(lambda: _presence(hub, device) == [])
    again = live.device(key, headers=signed_headers(key, live.clock, "/v1/device/ws"))  # downgraded: no header
    assert again.hint() == HELLO
    assert _features(hub, device) == []


def test_an_older_reader_of_the_repository_overview_gets_no_hint(hub: HubHarness, live: LiveHub) -> None:
    """The device reader of ADR-1035 is removed (ADR-1137 section 9): a runner that still announces its feature gets
    only `hello` on its connection."""
    key = hub.keys.device()
    reader = live.device(
        key, headers=signed_headers(key, live.clock, "/v1/device/ws") | {"Agent-Features": "central.repo_overview"}
    )
    assert reader.hint() == HELLO
    with pytest.raises(TimeoutError):
        reader.hint(timeout=0.3)
    reader.close()


def _name_hint(hub: HubHarness, device: uuid.UUID) -> str | None:
    found: str | None = _rows(hub, "SELECT name_hint FROM hub.device WHERE id = %s", device)[0][0]
    return found


def test_the_proposed_hardware_name_is_kept_until_a_new_one_comes(hub: HubHarness, live: LiveHub) -> None:
    key = hub.keys.device()
    device = key.principal.principal_id
    assert device is not None
    # the test device was inserted as a Mac mini M6 that had reported its hardware (`HubHarness.keys`, ADR-1085 D15)
    assert _name_hint(hub, device) == "Mac mini M6"
    for header, expected in (
        ("Mac%20Studio%20M5%20Ultra", "Mac Studio M5 Ultra"),
        (None, "Mac Studio M5 Ultra"),  # no header: the stored proposal stays
        ("%FF%FE", "Mac Studio M5 Ultra"),  # malformed: ignored
        ("MacBook%20Pro%20M4%20Max", "MacBook Pro M4 Max"),
    ):
        headers = signed_headers(key, live.clock, "/v1/device/ws")
        client = live.device(key, headers=headers if header is None else headers | {"Agent-Device-Name": header})
        assert client.hint() == HELLO
        assert _name_hint(hub, device) == expected
        client.close()
        assert wait_for(lambda: _presence(hub, device) == [])


def _host_name(hub: HubHarness, device: uuid.UUID) -> str | None:
    found: str | None = _rows(hub, "SELECT host_name FROM hub.device WHERE id = %s", device)[0][0]
    return found


@pytest.mark.parametrize("kind", ["platform", "org"])
def test_the_host_name_is_kept_for_a_platform_device_only(hub: HubHarness, live: LiveHub, kind: str) -> None:
    """ADR-3033: the header `Agent-Host-Name` of the upgrade; a platform device keeps its newest well-formed value, a
    missing or malformed header keeps it, and an organization's own device never stores one."""
    key = hub.keys.device(kind=kind)
    device = key.principal.principal_id
    assert device is not None
    if kind == "org":  # an organization's own device connects only while it is a member of its organization
        with hub.pool.connection() as connection:
            connection.execute(
                "INSERT INTO hub.org_member (org_id, principal_id, kind, role, joined_seq)"
                " SELECT owner_org, id, 'device', 'device', 1 FROM hub.device WHERE id = %s",
                (device,),
            )
    kept = "runner-07" if kind == "platform" else None
    for header, expected in (
        ("runner-07", kept),
        (None, kept),  # no header: the stored name stays
        ("runner-07.example.org", kept),  # not one label: ignored
        ("localhost", kept),
        ("runner-08", "runner-08" if kind == "platform" else None),
    ):
        headers = signed_headers(key, live.clock, "/v1/device/ws") | {"Agent-Device-Name": "Mac%20mini%20M6"}
        client = live.device(key, headers=headers if header is None else headers | {"Agent-Host-Name": header})
        assert client.hint() == HELLO
        assert _host_name(hub, device) == expected
        assert _name_hint(hub, device) == "Mac mini M6"  # the hardware name keeps its meaning
        client.close()
        assert wait_for(lambda: _presence(hub, device) == [])
