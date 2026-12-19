"""The stream of a placed run (rule E-92, ADR-1776; `agent_hub.runplace.routes`, `agent_hub.runplace.stream`) on a real
uvicorn server with `websockets` clients.

Each end names its role in the path (`source` or `target`); the hub admits it only for the device recorded in that
role, while the phase is open and the attempt's lease runs - the same rule for a placement on the session's own device
as on another one. The order of arrival never decides a role: reversed and concurrent arrivals pair the same way, a
second end of a role is refused, a role the device does not hold is refused, an end that left may join again.
"""

from __future__ import annotations

import threading
import time
from typing import Any
from uuid import UUID

import pytest
from websockets.exceptions import InvalidStatus
from websockets.sync.client import ClientConnection
from websockets.sync.client import connect as ws_connect

from agent_hub.runplace import store, stream
from tests.platform.hub.capacity.test_moves import Moves
from tests.platform.hub.capacity.test_run_placement import REPORT, ROOMY, busy, operation, placed, run
from tests.platform.hub.capacity.test_work_start import PATH
from tests.platform.hub.conftest import HubHarness, SigningKey
from tests.platform.hub.device.support import Fleet, org_device_scene
from tests.platform.hub.orgs.support import Actor, World
from tests.platform.hub.stream.support import LiveHub, signed_headers
from tests.platform.hub.tasks.conftest import fleet
from tests.platform.hub.tasks.support import Desk

__all__ = ["fleet"]

PAIRED = '{"type":"paired"}'
POLICY = 403


@pytest.fixture
def scene(world: World, fleet: Fleet) -> Moves:
    desk = Desk(org_device_scene(world))
    desk.online(desk.scene.device, ROOMY)
    desk.online(desk.scene.other_device, ROOMY)
    moves = Moves(desk, fleet)
    placed(moves, moves.short, moves.room)
    return moves


def _key(scene: Moves, device: Actor) -> SigningKey:
    key = scene.fleet.client(device).key
    assert key is not None
    return key


def _path(placement: str, role: str, phase: str = "workspace") -> str:
    return f"/v1/device/run-placements/{placement}/stream/{phase}/{role}"


def _connect(live: LiveHub, key: SigningKey, path: str) -> ClientConnection:
    opener = ws_connect(
        f"ws://127.0.0.1:{live.port}{path}",
        additional_headers=signed_headers(key, live.clock, path),
        open_timeout=10,
        max_size=2**21,
    )
    socket = opener.__enter__()
    live.opened.append(socket.close)
    return socket


def _refused(live: LiveHub, key: SigningKey, path: str) -> None:
    with pytest.raises(InvalidStatus) as refused:
        _connect(live, key, path)
    assert refused.value.response.status_code == POLICY


def _placement(scene: Moves, *, same_device: bool) -> tuple[str, Actor]:
    """A placed run of a working session on `A`: on `A` itself (`same_device`) or on `B`. Returns the attempt and its
    target."""
    _, session = scene.task(state="working")
    busy(scene, scene.room if same_device else scene.short, 3)
    answer: dict[str, Any] = (
        scene.fleet.client(scene.short).post(PATH, json=run(session, operation(scene, session))).json()
    )
    target = scene.short if same_device else scene.room
    assert answer["device_id"] == target.id
    return answer["placement_id"], target


def _relayed(source: ClientConnection, target: ClientConnection) -> None:
    assert source.recv(timeout=10) == PAIRED
    assert target.recv(timeout=10) == PAIRED
    source.send(b"sealed-order")
    assert target.recv(timeout=10) == b"sealed-order"
    target.send(b"sealed-ack")
    assert source.recv(timeout=10) == b"sealed-ack"


@pytest.mark.parametrize("same_device", [True, False], ids=["one-device", "two-devices"])
@pytest.mark.parametrize("source_first", [True, False], ids=["source-first", "target-first"])
def test_the_two_roles_pair_in_either_order(
    hub: HubHarness, live: LiveHub, scene: Moves, same_device: bool, source_first: bool
) -> None:
    placement, target = _placement(scene, same_device=same_device)
    source_key, target_key = _key(scene, scene.short), _key(scene, target)
    if source_first:
        source = _connect(live, source_key, _path(placement, "source"))
        target_end = _connect(live, target_key, _path(placement, "target"))
    else:
        target_end = _connect(live, target_key, _path(placement, "target"))
        source = _connect(live, source_key, _path(placement, "source"))
    _relayed(source, target_end)


@pytest.mark.parametrize("same_device", [True, False], ids=["one-device", "two-devices"])
def test_concurrent_arrivals_take_the_roles_they_name(
    hub: HubHarness, live: LiveHub, scene: Moves, same_device: bool
) -> None:
    placement, target = _placement(scene, same_device=same_device)
    ends: dict[str, ClientConnection] = {}
    barrier = threading.Barrier(2)

    def join(role: str, device: Actor) -> None:
        barrier.wait()
        ends[role] = _connect(live, _key(scene, device), _path(placement, role))

    threads = [
        threading.Thread(target=join, args=("source", scene.short)),
        threading.Thread(target=join, args=("target", target)),
    ]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=20)
    _relayed(ends["source"], ends["target"])


@pytest.mark.parametrize("same_device", [True, False], ids=["one-device", "two-devices"])
def test_a_second_end_of_a_role_is_refused_and_a_left_end_may_join_again(
    hub: HubHarness, live: LiveHub, scene: Moves, same_device: bool
) -> None:
    placement, target = _placement(scene, same_device=same_device)
    source_key = _key(scene, scene.short)
    first = _connect(live, source_key, _path(placement, "source"))
    _refused(live, source_key, _path(placement, "source"))  # a source retry never pairs with the waiting source
    first.close()
    again = _connect(live, source_key, _path(placement, "source"))
    target_end = _connect(live, _key(scene, target), _path(placement, "target"))
    _relayed(again, target_end)


def test_a_role_the_device_does_not_hold_is_refused(hub: HubHarness, live: LiveHub, scene: Moves) -> None:
    """Two devices: the target cannot join as source, the source cannot join as target, a third device as neither; an
    unknown role or phase is refused."""
    placement, target = _placement(scene, same_device=False)
    third = scene.device(ROOMY)
    _refused(live, _key(scene, target), _path(placement, "source"))
    _refused(live, _key(scene, scene.short), _path(placement, "target"))
    _refused(live, _key(scene, third), _path(placement, "source"))
    _refused(live, _key(scene, third), _path(placement, "target"))
    _refused(live, _key(scene, scene.short), _path(placement, "both"))
    _refused(live, _key(scene, scene.short), _path(placement, "source", "other"))


@pytest.mark.parametrize("same_device", [True, False], ids=["one-device", "two-devices"])
def test_a_phase_that_is_not_open_and_a_lapsed_lease_are_refused(
    hub: HubHarness, live: LiveHub, scene: Moves, same_device: bool
) -> None:
    placement, target = _placement(scene, same_device=same_device)
    _refused(live, _key(scene, target), _path(placement, "target", "result"))  # nothing runs yet
    hub.clock.advance(int(store.ATTEMPT_LEASE.total_seconds()) + 1)
    _refused(live, _key(scene, scene.short), _path(placement, "source"))
    _refused(live, _key(scene, target), _path(placement, "target"))


@pytest.mark.parametrize("same_device", [True, False], ids=["one-device", "two-devices"])
def test_the_workspace_closes_with_the_start_and_the_result_closes_after_its_keep(
    hub: HubHarness, live: LiveHub, scene: Moves, same_device: bool
) -> None:
    """Once the run started its workspace can no longer be sent; its result is open while it runs and for
    `store.RESULT_KEEP` after it ended, and then refused (the target's kept copy lasts as long)."""
    placement, target = _placement(scene, same_device=same_device)
    client = scene.fleet.client(target)
    client.post(REPORT, json={"placement_id": placement, "event": "accepted"})
    client.post(REPORT, json={"placement_id": placement, "event": "started", "token": "a" * 32})
    _refused(live, _key(scene, scene.short), _path(placement, "source"))
    for ended in (False, True):  # while it runs, then after its end
        if ended:
            client.post(REPORT, json={"placement_id": placement, "event": "ended", "outcome": "passed"})
        source = _joined(live, _key(scene, scene.short), _path(placement, "source", "result"))
        target_end = _joined(live, _key(scene, target), _path(placement, "target", "result"))
        _relayed(source, target_end)
        source.close()
        target_end.close()
    hub.clock.advance(int(store.RESULT_KEEP.total_seconds()) + 1)
    _refused(live, _key(scene, target), _path(placement, "target", "result"))


def _joined(live: LiveHub, key: SigningKey, path: str) -> ClientConnection:
    """A stream end once the hub let the ends of the stream before go (it tears a tunnel down after both left)."""
    for _ in range(50):
        try:
            return _connect(live, key, path)
        except InvalidStatus:
            time.sleep(0.05)
    return _connect(live, key, path)


def test_a_tunnel_key_names_a_known_phase() -> None:
    with pytest.raises(ValueError, match="phase_invalid"):
        stream.pair_id(UUID(int=1), "other")
