"""The real hub sends the ends of a placed run to its relay process (`agent_hub.stream.service`, `agent_hub.relay`):
two device sockets of the hub, one relay, and the bytes pass between the devices without the hub."""

from __future__ import annotations

import asyncio
import json
import threading
from collections.abc import Iterator, Mapping
from typing import Any
from uuid import UUID

import pytest
from websockets.sync.client import ClientConnection
from websockets.sync.client import connect as ws_connect

from agent_hub.device.features import RUN_RELAY
from agent_hub.device.runner_version import KEPT_DISK_VERSION
from agent_hub.relay import server
from agent_hub.relay.paths import Paths
from agent_hub.runplace import stream
from agent_runner.sync.ws import FEATURES_HEADER, VERSION_HEADER
from tests.platform.hub.capacity.test_moves import Moves
from tests.platform.hub.orgs.support import Actor
from tests.platform.hub.stream.support import LiveHub, signed_headers
from tests.platform.hub.stream import test_work_call_stream as calls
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


@pytest.mark.parametrize("newer", [True, False], ids=["relay", "device-sockets"])
def test_the_target_of_a_stream_of_calls_is_hinted_once(
    live: LiveHub, scene: Moves, relay: server.Relay, newer: bool
) -> None:
    """A second hint would make the target join once more after the stream, where nobody waits for it."""
    placement = calls._running(scene)
    source_socket = _device(live, scene, scene.short)
    target_socket = _device(live, scene, scene.room, relayed=newer)
    _send(source_socket, "run.open", placement, "source", phase=calls.PHASE)
    seen = calls._types_within(target_socket, 1.0)
    assert seen.count(calls.workstream.HINT) == 1
    _send(target_socket, "run.open", placement, "target", phase=calls.PHASE)
    assert _next(target_socket)["type"] == ("run.relay" if newer else "run.paired")
    _send(source_socket, "run.renew", placement, "source", phase=calls.PHASE)
    assert calls.workstream.HINT not in calls._types_within(target_socket, 0.5)
