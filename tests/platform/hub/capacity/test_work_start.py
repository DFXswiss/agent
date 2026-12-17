"""Signed requests for central work VM admission."""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from threading import Barrier
from typing import Any

import pytest

from tests.platform.hub.capacity.test_moves import ROOM, Moves
from tests.platform.hub.device.support import Fleet, org_device_scene
from tests.platform.hub.orgs.support import World
from tests.platform.hub.tasks.support import Desk

PATH = "/v1/device/work-start"


@pytest.fixture
def scene(world: World, fleet: Fleet) -> Moves:
    desk = Desk(org_device_scene(world))
    desk.online(desk.scene.device, ROOM)
    desk.online(desk.scene.other_device, ROOM)
    return Moves(desk, fleet)


def request(session: str, ticket: int = 1, action: str = "poll") -> dict[str, Any]:
    return {
        "session_id": session,
        "ticket": f"{ticket:016x}",
        "cpus": 2,
        "memory_mib": 4096,
        "kind": "work",
        "action": action,
    }


def test_grant_is_scoped_idempotent_and_released(scene: Moves) -> None:
    _, session = scene.task(state="working")
    scene.desk.offline(scene.room)
    client = scene.fleet.client(scene.short)
    assert scene.fleet.client(scene.room).post(PATH, json=request(session)).status_code == 403
    for _ in range(2):
        assert client.post(PATH, json=request(session)).json() == {"state": "grant"}
    assert client.post(PATH, json=request(session, 2)).json() == {"state": "waiting"}
    assert client.post(PATH, json=request(session, action="close")).json() == {"state": "closed"}
    assert client.post(PATH, json=request(session)).json() == {"state": "closed"}
    scene.desk.hub.clock.advance(4)
    assert client.post(PATH, json=request(session, 2)).json() == {"state": "grant"}


def test_no_capacity_keeps_ticket_unassigned_until_a_device_reports_room(scene: Moves) -> None:
    _, session = scene.task(state="working")
    scene.desk.offline(scene.room)
    scene.desk.online(scene.short, {**ROOM, "memory_free_mib": 1})
    client = scene.fleet.client(scene.short)
    assert client.post(PATH, json=request(session)).json() == {"state": "waiting"}
    assert scene.desk.rows("SELECT target FROM hub.work_start WHERE session_id=%s", session) == [(None,)]
    scene.desk.hub.clock.advance(4)
    scene.desk.online(scene.room, ROOM)
    assert client.post(PATH, json=request(session)).json() == {"state": "moving"}
    assert scene.mark(session).target == scene.room.id


def test_lowest_load_moves_even_when_local_has_capacity(scene: Moves) -> None:
    task, session = scene.task(state="working")
    scene.desk.online(scene.short, ROOM, load=(55, 30))
    scene.desk.online(scene.room, ROOM, load=(5, 10))
    client = scene.fleet.client(scene.short)
    assert client.post(PATH, json=request(session)).json() == {"state": "moving"}
    assert scene.mark(session).target == scene.room.id
    scene.answer(session, "cutting")
    scene.end(session, cut=scene.mark(session).prompt_event_id)
    assert scene.mains(task)[1][1:] == ("requested", scene.room.id, session)
    assert client.post(PATH, json=request(session)).json() == {"state": "closed"}


def test_refusal_unassigns_and_expired_grant_cannot_be_replayed(scene: Moves) -> None:
    _, session = scene.task(state="working")
    scene.desk.offline(scene.room)
    client = scene.fleet.client(scene.short)
    assert client.post(PATH, json=request(session)).json() == {"state": "grant"}
    assert client.post(PATH, json={**request(session), "cpus": 4}).is_error
    assert client.post(PATH, json=request(session, action="refuse")).json() == {"state": "waiting"}
    assert scene.desk.rows("SELECT target FROM hub.work_start WHERE session_id=%s", session) == [(None,)]
    assert client.post(PATH, json=request(session, 2)).json() == {"state": "grant"}
    scene.desk.hub.clock.advance(31)
    scene.desk.online(scene.short, ROOM)
    assert client.post(PATH, json=request(session, 2)).json() == {"state": "closed"}
    assert client.post(PATH, json=request(session, 3)).json() == {"state": "grant"}


def test_simultaneous_sessions_receive_only_one_grant_for_the_same_host(scene: Moves) -> None:
    sessions = [scene.task(state="working")[1] for _ in range(2)]
    scene.desk.offline(scene.room)
    barrier = Barrier(2)

    def poll(session: str) -> str:
        client = scene.fleet.client(scene.short)
        barrier.wait(timeout=5)
        return str(client.post(PATH, json=request(session)).json()["state"])

    with ThreadPoolExecutor(max_workers=2) as workers:
        assert sorted(workers.map(poll, sessions)) == ["grant", "waiting"]
    assert scene.desk.rows("SELECT count(*) FROM hub.work_start WHERE target IS NULL") == [(1,)]
