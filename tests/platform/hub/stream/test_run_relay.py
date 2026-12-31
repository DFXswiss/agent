"""The real hub sends the ends of a placed run to its relay process (`agent_hub.stream.service`, `agent_hub.relay`):
two device sockets of the hub, one relay, and the bytes pass between the devices without the hub."""

from __future__ import annotations

import asyncio
import json
import threading
import time
from collections.abc import Iterator, Mapping
from datetime import UTC, datetime, timedelta
from typing import Any, cast
from uuid import UUID

import pytest
from websockets.exceptions import InvalidStatus
from websockets.sync.client import ClientConnection
from websockets.sync.client import connect as ws_connect

from agent_hub.device.features import RUN_RELAY
from agent_hub.device.runner_version import KEPT_DISK_VERSION
from agent_hub.features import WORK_VM_ANYWHERE
from agent_hub.relay import server
from agent_hub.relay.paths import Paths
from agent_hub.runplace import store, stream
from agent_hub.stream import presence, ws
from agent_hub.stream.publish import hint
from agent_runner.sync.ws import FEATURES_HEADER, VERSION_HEADER
from tests.platform.hub.capacity.test_moves import Moves
from tests.platform.hub.orgs.support import Actor
from tests.platform.hub.stream.support import CAPACITY, LiveHub, signed_headers
from tests.platform.hub.stream.test_run_stream import _key, _next, _placement, _send, fleet, scene

__all__ = ["fleet", "scene"]


@pytest.fixture
def audit(live: LiveHub, monkeypatch: pytest.MonkeyPatch) -> list[tuple[str, dict[str, Any]]]:
    """The audit rows of the streams, each also written by the hub itself (its schema is checked there)."""
    rows: list[tuple[str, dict[str, Any]]] = []
    write = live.service._audit_run_stream

    async def record(action: str, device: UUID, placement: UUID, detail: Mapping[str, Any]) -> None:
        await write(action, device, placement, detail)
        rows.append((action, dict(detail)))

    monkeypatch.setattr(live.service, "_audit_run_stream", record)
    return rows


@pytest.fixture
def relay(live: LiveHub) -> Iterator[server.Relay]:
    """The relay on a thread of its own, and the hub that knows its address."""
    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey  # noqa: PLC0415

    signer = live.service.context.config.signer()
    found = server.Relay(key=Ed25519PublicKey.from_public_bytes(signer.public_key), origin="")
    loop = asyncio.new_event_loop()
    thread = threading.Thread(target=loop.run_forever)
    thread.start()
    running = asyncio.run_coroutine_threadsafe(server.start(found, "127.0.0.1", 0), loop).result(10)
    found.origin = f"ws://127.0.0.1:{next(iter(running.sockets)).getsockname()[1]}"
    live.service.relay = Paths(found.origin, signer.sign)
    yield found

    async def stop() -> None:
        running.close()
        await running.wait_closed()

    asyncio.run_coroutine_threadsafe(stop(), loop).result(20)
    loop.call_soon_threadsafe(loop.stop)
    thread.join(10)
    loop.close()


def _device(live: LiveHub, scene: Moves, device: Actor, *, relayed: bool = True) -> ClientConnection:
    headers = signed_headers(_key(scene, device), live.clock, "/v1/device/ws")
    headers[VERSION_HEADER] = str(KEPT_DISK_VERSION)
    headers[FEATURES_HEADER] = f"run.placed,{RUN_RELAY}" if relayed else "run.placed"
    opener = ws_connect(f"ws://127.0.0.1:{live.port}/v1/device/ws", additional_headers=headers, open_timeout=10)
    socket = opener.__enter__()
    live.opened.append(socket.close)
    assert json.loads(socket.recv(timeout=10))["type"] == "hello"
    return socket


def _follow(live: LiveHub, frame: dict[str, Any]) -> ClientConnection:
    assert frame["type"] == "run.relay"
    bearer = {"Authorization": f"Bearer {frame['ticket']}"}
    end = ws_connect(frame["url"], additional_headers=bearer, open_timeout=10).__enter__()
    live.opened.append(end.close)
    return end


@pytest.mark.parametrize("same_device", [True, False], ids=["one-device", "two-devices"])
def test_the_bytes_pass_over_the_relay_and_the_hub_records_the_stream(
    live: LiveHub,
    scene: Moves,
    relay: server.Relay,
    audit: list[tuple[str, dict[str, Any]]],
    same_device: bool,
) -> None:
    placement, target = _placement(scene, same_device=same_device)
    source_socket = _device(live, scene, scene.short)
    target_socket = source_socket if same_device else _device(live, scene, target)
    _send(source_socket, "run.open", placement, "source")
    source = _follow(live, _next(source_socket))
    _send(target_socket, "run.open", placement, "target")
    taken = _next(target_socket)
    assert taken["role"] == "target"
    end = _follow(live, taken)
    assert source.recv(timeout=10) == end.recv(timeout=10) == server.PAIRED
    _send(source_socket, "run.began", placement, "source")
    source.send(b"\x00sealed")
    assert end.recv(timeout=10) == b"\x00sealed"
    assert stream.CHANNELS.transfers == {}
    _send(source_socket, "run.ended", placement, "source", reason="source_left", seconds=1, bytes=6)
    _send(source_socket, "run.open", placement, "source")  # answered after the frame before it was handled
    assert _next(source_socket)["type"] == "run.relay"
    assert audit == [
        ("run_stream.connect", {"phase": "workspace"}),
        ("run_stream.close", {"phase": "workspace", "reason": "source_left", "seconds": 1, "bytes": 6}),
    ]


@pytest.mark.parametrize("older", ["source", "target"])
@pytest.mark.parametrize("first", ["source", "target"])
def test_with_one_older_runner_both_ends_stay_on_the_device_sockets(
    live: LiveHub, scene: Moves, relay: server.Relay, older: str, first: str
) -> None:
    placement, target = _placement(scene, same_device=False)
    sockets = {
        "source": _device(live, scene, scene.short, relayed=older != "source"),
        "target": _device(live, scene, target, relayed=older != "target"),
    }
    for role in (first, stream.PEER[first]):
        _send(sockets[role], "run.open", placement, role)
    assert {_next(socket)["type"] for socket in sockets.values()} == {"run.paired"}
    assert not relay.pairs


def test_an_end_that_waits_on_the_device_socket_keeps_its_peer_there(
    live: LiveHub, scene: Moves, relay: server.Relay
) -> None:
    placement, target = _placement(scene, same_device=False)
    source_socket = _device(live, scene, scene.short)
    _send(source_socket, "run.open", placement, "source")  # the target is not connected yet
    with pytest.raises(TimeoutError):
        _next(source_socket, 0.5)
    target_socket = _device(live, scene, target)
    _send(target_socket, "run.open", placement, "target")
    assert _next(target_socket)["type"] == _next(source_socket)["type"] == "run.paired"


def test_a_renewal_is_admitted_again_and_needs_nothing_the_hub_remembers(
    live: LiveHub, scene: Moves, relay: server.Relay, audit: list[tuple[str, dict[str, Any]]]
) -> None:
    """After a restart of the hub the other device may not be back yet: the ticket comes all the same."""
    placement, _ = _placement(scene, same_device=False)
    socket = _device(live, scene, scene.short)
    _send(socket, "run.renew", placement, "source")
    fresh = _next(socket)
    assert (fresh["type"], fresh["url"]) == ("run.relay", f"{relay.origin}/v1/relay")
    _send(socket, "run.renew", placement, "target")
    assert _next(socket)["reason"] == "not_found"
    live.service.relay = None
    _send(socket, "run.renew", placement, "source")
    assert _next(socket)["reason"] == "not_found"
    assert audit == []


@pytest.mark.parametrize("revoked", ["source", "target"])
def test_a_revoked_device_loses_its_stream_because_the_other_end_is_told(
    live: LiveHub, scene: Moves, relay: server.Relay, revoked: str
) -> None:
    placement, target = _placement(scene, same_device=False)
    devices = {"source": scene.short, "target": target}
    sockets = {role: _device(live, scene, device) for role, device in devices.items()}
    for role, socket in sockets.items():
        _send(socket, "run.open", placement, role)
        assert _next(socket)["type"] == "run.relay"
    hint(UUID(devices[revoked].id), "decertified")
    told = _next(sockets[stream.PEER[revoked]])
    assert (told["type"], told["role"], told["reason"]) == ("run.closed", stream.PEER[revoked], "not_found")


def _both_open(live: LiveHub, scene: Moves) -> tuple[dict[str, Actor], dict[str, ClientConnection]]:
    """Both ends of a placed run hold their ticket."""
    placement, target = _placement(scene, same_device=False)
    devices = {"source": scene.short, "target": target}
    sockets = {role: _device(live, scene, device) for role, device in devices.items()}
    for role, socket in sockets.items():
        _send(socket, "run.open", placement, role)
        assert _next(socket)["type"] == "run.relay"
    return devices, sockets


def _heard(socket: ClientConnection) -> list[str]:
    """The types of all frames, hints too, until the socket is silent for half a second."""
    kinds: list[str] = []
    while True:
        try:
            kinds.append(json.loads(socket.recv(timeout=0.5))["type"])
        except TimeoutError:
            return kinds
        assert len(kinds) < 20, kinds


def _gone(live: LiveHub, device: Actor) -> None:
    deadline = time.monotonic() + 10
    while UUID(device.id) in live.service.devices:
        assert time.monotonic() < deadline
        time.sleep(0.01)


@pytest.mark.parametrize("revoked", ["source", "target"])
def test_a_device_decertified_while_it_is_away_loses_its_stream(
    live: LiveHub, scene: Moves, relay: server.Relay, revoked: str
) -> None:
    devices, sockets = _both_open(live, scene)
    sockets[revoked].close()
    _gone(live, devices[revoked])
    hint(UUID(devices[revoked].id), "decertified")
    assert _next(sockets[stream.PEER[revoked]])["reason"] == "not_found"


def test_a_heartbeat_that_finds_the_device_unusable_ends_its_stream(
    live: LiveHub, scene: Moves, relay: server.Relay
) -> None:
    devices, sockets = _both_open(live, scene)
    scene.desk.execute("UPDATE hub.device SET state = 'removed' WHERE id = %s", devices["source"].id)
    beat = {"type": "heartbeat", "capacity": dict(CAPACITY), "sessions": [], "vms": []}
    sockets["source"].send(json.dumps(beat))
    assert _next(sockets["target"])["reason"] == "not_found"


def test_a_connection_that_finds_the_device_unusable_ends_its_stream(
    live: LiveHub, scene: Moves, relay: server.Relay, monkeypatch: pytest.MonkeyPatch
) -> None:
    devices, sockets = _both_open(live, scene)
    sockets["source"].close()
    _gone(live, devices["source"])
    monkeypatch.setattr(presence, "connect", lambda *_args, **_named: None)
    with pytest.raises(InvalidStatus):
        _device(live, scene, devices["source"])
    assert _next(sockets["target"])["reason"] == "not_found"


def test_a_device_disabled_while_it_was_away_loses_its_stream_when_the_gate_refuses_it(
    live: LiveHub, scene: Moves, relay: server.Relay
) -> None:
    devices, sockets = _both_open(live, scene)
    sockets["source"].close()
    _gone(live, devices["source"])
    scene.desk.execute("UPDATE hub.principal SET disabled_at = now() WHERE id = %s", devices["source"].id)
    with pytest.raises(InvalidStatus):
        _device(live, scene, devices["source"])  # the signature gate refuses it (`key_revoked`)
    assert _next(sockets["target"])["reason"] == "not_found"


def test_the_refused_device_itself_is_told_nothing_on_its_older_socket(
    live: LiveHub, scene: Moves, relay: server.Relay
) -> None:
    devices, sockets = _both_open(live, scene)
    scene.desk.execute("UPDATE hub.principal SET disabled_at = now() WHERE id = %s", devices["source"].id)
    with pytest.raises(InvalidStatus):
        _device(live, scene, devices["source"])
    assert _next(sockets["target"])["reason"] == "not_found"
    heard = _heard(sockets["source"])
    assert "unusable" not in heard
    assert not [kind for kind in heard if kind.startswith("run.")]


@pytest.mark.parametrize("renewing", ["source", "target"])
def test_after_a_restart_a_decertified_device_loses_its_stream_before_it_renewed(
    live: LiveHub, scene: Moves, relay: server.Relay, renewing: str
) -> None:
    devices, sockets = _both_open(live, scene)
    assert live.service.relay is not None
    [(placement, _)] = live.service.relay.choices
    live.service.relay.choices.clear()  # a hub that restarted remembers none
    _send(sockets[renewing], "run.renew", str(placement), renewing)
    assert _next(sockets[renewing])["type"] == "run.relay"
    hint(UUID(devices[stream.PEER[renewing]].id), "decertified")
    assert _next(sockets[renewing])["reason"] == "not_found"


@pytest.mark.parametrize("opening", ["source", "target"])
def test_after_a_restart_an_end_that_opens_again_names_the_device_that_waits_at_the_relay(
    live: LiveHub, scene: Moves, relay: server.Relay, opening: str
) -> None:
    devices, sockets = _both_open(live, scene)
    assert live.service.relay is not None
    [(placement, phase)] = live.service.relay.choices
    live.service.relay.choices.clear()  # a hub that restarted remembers none
    _send(sockets[opening], "run.open", str(placement), opening, phase=phase)
    assert _next(sockets[opening])["type"] == "run.relay"
    hint(UUID(devices[stream.PEER[opening]].id), "decertified")
    assert _next(sockets[opening])["reason"] == "not_found"


def test_a_device_that_only_connects_again_keeps_its_stream(live: LiveHub, scene: Moves, relay: server.Relay) -> None:
    devices, sockets = _both_open(live, scene)
    _device(live, scene, devices["source"])
    with pytest.raises(TimeoutError):
        _next(sockets["target"], 0.5)


def test_an_end_that_cannot_be_told_holds_up_nothing(
    live: LiveHub, scene: Moves, relay: server.Relay, monkeypatch: pytest.MonkeyPatch
) -> None:
    devices, _ = _both_open(live, scene)
    asked: list[str] = []

    def full(*given: Any) -> None:
        asked.append(given[-1])
        raise stream.FrameInvalid("refusals")

    monkeypatch.setattr(stream.CHANNELS, "refuse", full)
    live.service._end_relayed(UUID(devices["source"].id))
    assert asked == ["not_found"]


def test_a_device_whose_socket_only_ends_keeps_its_stream(live: LiveHub, scene: Moves, relay: server.Relay) -> None:
    placement, target = _placement(scene, same_device=False)
    sockets = {"source": _device(live, scene, scene.short), "target": _device(live, scene, target)}
    for role, socket in sockets.items():
        _send(socket, "run.open", placement, role)
        assert _next(socket)["type"] == "run.relay"
    sockets["source"].close()
    with pytest.raises(TimeoutError):
        _next(sockets["target"], 0.5)


def test_with_the_switch_off_a_renewal_of_calls_is_refused_and_the_socket_stays(
    live: LiveHub, scene: Moves, relay: server.Relay, monkeypatch: pytest.MonkeyPatch
) -> None:
    placement, _ = _placement(scene, same_device=False)
    socket = _device(live, scene, scene.short)
    features = live.service.context.config.features
    enabled = type(features).enabled
    monkeypatch.setattr(type(features), "enabled", lambda self, name: name != WORK_VM_ANYWHERE and enabled(self, name))
    for _ in range(2):
        _send(socket, "run.renew", placement, "source", phase="calls")
        assert _next(socket)["reason"] == "not_found"


@pytest.mark.parametrize(
    ("ago", "kinds"),
    [
        (store.RESULT_KEEP - timedelta(minutes=5), {"run.open", "run.renew"}),
        (store.RESULT_KEEP + timedelta(minutes=5), {"run.renew"}),
        (store.RESULT_KEEP + timedelta(seconds=stream.STREAM_SECONDS, minutes=5), set()),
    ],
    ids=["kept", "only-renewed", "over"],
)
def test_a_result_that_goes_on_is_renewed_an_hour_longer_than_one_opens(
    live: LiveHub, scene: Moves, relay: server.Relay, ago: timedelta, kinds: set[str]
) -> None:
    placement, target = _placement(scene, same_device=False)
    sockets = {"source": _device(live, scene, scene.short), "target": _device(live, scene, target)}
    ended = live.service.context.clock() - ago
    scene.desk.execute(
        "UPDATE hub.run_placement SET state = 'ended', started_at = %s, ended_at = %s WHERE id = %s",
        ended - timedelta(minutes=5),
        ended,
        placement,
    )
    for role, socket in sockets.items():
        for kind in ("run.open", "run.renew"):
            _send(socket, kind, placement, role, phase="result")
            answer = _next(socket)
            assert (answer["type"], answer.get("reason")) == (
                ("run.relay", None) if kind in kinds else ("run.closed", "not_found")
            )


def _settled(live: LiveHub, socket: ClientConnection, placement: str) -> None:
    """Return once the hub handled every frame the socket sent before."""
    _send(socket, "run.renew", placement, "target")  # not this device's role
    assert _next(socket)["reason"] == "not_found"


def test_a_stream_that_never_paired_is_not_recorded(
    live: LiveHub, scene: Moves, relay: server.Relay, audit: list[tuple[str, dict[str, Any]]]
) -> None:
    """Both ends hold their ticket, and none reaches the relay."""
    _, sockets = _both_open(live, scene)
    assert live.service.relay is not None
    [(placement, _)] = live.service.relay.choices
    _settled(live, sockets["source"], str(placement))
    assert audit == []


def test_a_beginning_the_hub_did_not_hear_of_is_recorded_with_the_end(
    live: LiveHub, scene: Moves, relay: server.Relay, audit: list[tuple[str, dict[str, Any]]]
) -> None:
    _, sockets = _both_open(live, scene)
    assert live.service.relay is not None
    [(placement, _)] = live.service.relay.choices
    for _ in range(2):  # the second one means no stream any more
        _send(sockets["source"], "run.ended", str(placement), "source", reason="broken", seconds=2, bytes=3)
    _send(sockets["source"], "run.began", str(placement), "source")
    _settled(live, sockets["source"], str(placement))
    assert audit == [
        ("run_stream.connect", {"phase": "workspace"}),
        ("run_stream.close", {"phase": "workspace", "reason": "broken", "seconds": 2, "bytes": 3}),
    ]


@pytest.mark.parametrize("closing", [True, False])
def test_an_end_whose_socket_takes_no_ticket_opened_nothing(live: LiveHub, relay: server.Relay, closing: bool) -> None:
    way = live.service.relay
    assert way is not None
    device, placement = UUID(int=1), UUID(int=2)
    socket = ws.DeviceSocket(device, cast(Any, None), datetime.now(UTC))
    if closing:
        socket.close(ws.POLICY)
        assert not live.service._send_ticket(way, socket, (placement, "calls", "source"))
    else:
        for _ in range(ws.REFUSAL_BUFFER):
            assert socket.offer_data("{}")
        with pytest.raises(stream.FrameInvalid, match="refusals"):
            live.service._send_ticket(way, socket, (placement, "calls", "source"))
    assert way.choices == {}


def test_a_device_gets_no_ticket_for_a_role_it_does_not_hold(live: LiveHub, scene: Moves, relay: server.Relay) -> None:
    placement, target = _placement(scene, same_device=False)
    socket = _device(live, scene, target)
    _send(socket, "run.open", placement, "source")
    assert _next(socket) == {
        "type": "run.closed",
        "placement": placement,
        "phase": "workspace",
        "role": "source",
        "reason": "not_found",
    }


def test_without_a_relay_nothing_changes(live: LiveHub, scene: Moves) -> None:
    placement, target = _placement(scene, same_device=False)
    assert live.service.relay is None
    source_socket, target_socket = _device(live, scene, scene.short), _device(live, scene, target)
    _send(source_socket, "run.open", placement, "source")
    _send(target_socket, "run.open", placement, "target")
    assert _next(source_socket)["type"] == _next(target_socket)["type"] == "run.paired"
