"""ML-20 (`agent_hub.ciplace`): the hub places a CI check on any eligible device with room, never bound to its
controller's device; real PostgreSQL, the routes as a device calls them.

The scene of the capacity suites (`tests/platform/hub/capacity/test_moves.Moves`): the session of the pull request runs
on `S` (`scene.short`), whose CI controller asks; `R` (`scene.room`) and further devices of the workgroup may take the
check. Every device announced `ci.placed_check`.
"""

from __future__ import annotations

from typing import Any

import pytest

from agent_hub.ciplace import store
from tests.platform.hub.capacity.test_moves import ROOM, Moves
from tests.platform.hub.device.support import Fleet, org_device_scene
from tests.platform.hub.orgs.support import Actor, World
from tests.platform.hub.tasks.support import Desk

BASE = "/v1/device/ci-placements"
FULL = {**ROOM, "vm_slots_free": 0}
"""A device without a free VM slot: no room for a check."""
ORDER = "c2VhbGVkLW9yZGVy"
RESULT = "c2VhbGVkLXJlc3VsdA"


@pytest.fixture
def scene(world: World, fleet: Fleet) -> Moves:
    desk = Desk(org_device_scene(world))
    desk.online(desk.scene.device, ROOM)
    desk.online(desk.scene.other_device, ROOM)
    return Moves(desk, fleet)


def announce(scene: Moves) -> None:
    """Every device of the scene announced `ci.placed_check`."""
    scene.desk.execute("UPDATE hub.device SET features = array_append(features, %s)", store.FEATURE)


def linked(scene: Moves) -> str:
    """A working main session on `S` whose pull request a session registered (`hub.pr_link`)."""
    task, session = scene.task(state="working")
    scene.desk.execute(
        "INSERT INTO hub.pr_link (wg_id, epoch, tag, task_id, session_id, created_at) VALUES (%s, 1, %s, %s, %s, %s)",
        scene.desk.wg,
        "tag-" + session,
        task,
        session,
        scene.now(),
    )
    announce(scene)
    return session


def place(scene: Moves, session: str, ticket: int = 1, cpus: int = 2, caller: Actor | None = None) -> Any:
    body = {"session_id": session, "ticket": f"{ticket:032x}", "cpus": cpus, "epoch": 1, "order_sealed": ORDER}
    return scene.fleet.client(caller or scene.short).post(BASE, json=body)


def poll(scene: Moves, ident: str) -> dict[str, Any]:
    response = scene.fleet.client(scene.short).post(BASE + "/poll", json={"ids": [ident]})
    assert response.status_code == 200, response.text
    [found] = response.json()["placements"]
    return dict(found)


def report(scene: Moves, device: Actor, ident: str, state: str, sealed: str | None = None) -> Any:
    body: dict[str, Any] = {"id": ident, "state": state}
    if sealed is not None:
        body["result_sealed"] = sealed
    return scene.fleet.client(device).post(BASE + "/report", json=body)


def orders(scene: Moves, device: Actor) -> list[dict[str, Any]]:
    return list(scene.state(device).get("ci_placements") or [])


def test_a_check_without_room_on_its_controller_runs_on_a_device_with_room(scene: Moves) -> None:
    """The acceptance of ML-20 at the hub: `S` has no room, `R` has; the check is placed on `R` in the same call, `R`
    reads it in its desired state with the sealed order only, and the result reaches `S` sealed as it came."""
    session = linked(scene)
    scene.desk.online(scene.short, FULL)
    client = scene.fleet.client(scene.short)
    assert client.post(BASE + "/room", json={"session_id": session, "cpus": 2}).json() == {"room": True}
    answer = place(scene, session).json()
    assert (answer["state"], answer["target_id"], answer["result_sealed"]) == ("placed", scene.room.id, None)
    [order] = orders(scene, scene.room)
    assert order == {
        "id": answer["id"],
        "wg_id": scene.desk.wg,
        "epoch": 1,
        "ticket": f"{1:032x}",
        "cpus": 2,
        "state": "placed",
        "cancel": None,
        "order_sealed": ORDER,
    }
    assert orders(scene, scene.short) == []
    assert report(scene, scene.room, answer["id"], "running").json() == {"state": "running", "cancel": None}
    assert poll(scene, answer["id"])["state"] == "running"
    assert report(scene, scene.room, answer["id"], "ended", RESULT).json() == {"state": "ended", "cancel": None}
    assert poll(scene, answer["id"]) == {
        "id": answer["id"],
        "state": "ended",
        "reason": None,
        "target_id": scene.room.id,
        "result_sealed": RESULT,
    }
    assert orders(scene, scene.room) == []
    # E-66: the row is kept, and every change of its state is in the history
    assert scene.desk.rows("SELECT state FROM hub.ci_placement WHERE id = %s", answer["id"]) == [("ended",)]
    kept = scene.desk.rows(
        "SELECT count(*) FROM hub.row_history WHERE table_name = 'ci_placement' AND row_key ->> 'id' = %s",
        answer["id"],
    )
    assert kept == [(2,)]
    with scene.desk.hub.pool.connection() as connection:
        assert store.waited_with_room(connection, scene.now() - store.PLACED_LOST) == 0


def test_the_controller_s_own_device_is_one_candidate_like_every_other(scene: Moves) -> None:
    """No device is preferred and none left out: with room only on `S`, the check goes to `S`."""
    session = linked(scene)
    scene.desk.online(scene.room, FULL)
    answer = place(scene, session).json()
    assert answer["target_id"] == scene.short.id


def test_the_least_occupied_device_with_room_comes_first(scene: Moves) -> None:
    """ADR-1452: `S` runs the session (one unit), `R` nothing: `R` takes the check, and a second check goes to the
    device that is then least occupied."""
    session = linked(scene)
    first = place(scene, session, 1).json()
    assert first["target_id"] == scene.room.id
    second = place(scene, session, 2).json()
    assert second["target_id"] in {scene.short.id, scene.room.id}
    assert scene.desk.rows("SELECT count(*) FROM hub.ci_placement") == [(2,)]


def test_without_room_anywhere_nothing_is_written(scene: Moves) -> None:
    session = linked(scene)
    scene.desk.online(scene.short, FULL)
    scene.desk.online(scene.room, FULL)
    client = scene.fleet.client(scene.short)
    assert client.post(BASE + "/room", json={"session_id": session, "cpus": 2}).json() == {"room": False}
    assert place(scene, session).json() == {"state": "no_room"}
    assert scene.desk.rows("SELECT count(*) FROM hub.ci_placement") == [(0,)]


def test_a_device_without_the_feature_is_no_target(scene: Moves) -> None:
    session = linked(scene)
    scene.desk.online(scene.short, FULL)
    scene.desk.execute(
        "UPDATE hub.device SET features = array_remove(features, %s) WHERE id = %s", store.FEATURE, scene.room.id
    )
    assert place(scene, session).json() == {"state": "no_room"}


def test_only_a_device_of_the_workgroup_asks_for_a_linked_pull_request(scene: Moves) -> None:
    """The condition of the hub's admission of a CI VM (`starts._owner`, kind `ci`): no link, no placement."""
    _task, session = scene.task(state="working")
    announce(scene)
    assert place(scene, session).status_code == 403
    response = scene.fleet.client(scene.short).post(BASE + "/room", json={"session_id": session, "cpus": 2})
    assert response.status_code == 403


def test_a_repeated_request_answers_its_placement(scene: Moves) -> None:
    session = linked(scene)
    first = place(scene, session).json()
    assert place(scene, session).json() == first
    assert scene.desk.rows("SELECT count(*) FROM hub.ci_placement") == [(1,)]


def test_a_refused_vm_goes_to_the_next_device_and_back_to_its_source_when_none_is_left(scene: Moves) -> None:
    """ADR-1774 section 1.4: the target refused the VM before it existed; the hub places it on the next device with
    room, and when none is left the check is `gone` with `refused` and its controller runs it itself."""
    third = scene.device(ROOM)
    session = linked(scene)
    scene.desk.online(scene.short, FULL)
    answer = place(scene, session).json()
    first = answer["target_id"]
    assert first in {scene.room.id, third.id}
    other = third if first == scene.room.id else scene.room
    first_actor = scene.room if first == scene.room.id else third
    assert report(scene, first_actor, answer["id"], "refused").json() == {"state": "placed", "cancel": None}
    assert poll(scene, answer["id"])["target_id"] == other.id
    assert [item["id"] for item in orders(scene, other)] == [answer["id"]]
    assert orders(scene, first_actor) == []
    # a late copy of the first refusal changes nothing
    assert report(scene, first_actor, answer["id"], "refused").json() == {"state": "placed", "cancel": None}
    assert report(scene, other, answer["id"], "refused").json() == {"state": "gone", "cancel": None}
    found = poll(scene, answer["id"])
    assert (found["state"], found["reason"]) == ("gone", "refused")


def test_a_lost_target_s_check_that_never_ran_is_placed_anew(scene: Moves) -> None:
    third = scene.device(ROOM)
    session = linked(scene)
    scene.desk.online(scene.short, FULL)
    answer = place(scene, session).json()
    lost = scene.room if answer["target_id"] == scene.room.id else third
    scene.desk.offline(lost)
    scene.desk.hub.clock.advance(int(store.PLACED_LOST.total_seconds()))
    scene.desk.online(scene.short, FULL)
    found = poll(scene, answer["id"])
    assert found["state"] == "placed"
    assert found["target_id"] not in {lost.id, scene.short.id}


def test_a_running_check_whose_target_is_lost_ends_vm_lost(scene: Moves) -> None:
    session = linked(scene)
    scene.desk.online(scene.short, FULL)
    answer = place(scene, session).json()
    assert report(scene, scene.room, answer["id"], "running").status_code == 200
    scene.desk.offline(scene.room)
    scene.desk.hub.clock.advance(int(store.RUNNING_LOST.total_seconds()))
    found = poll(scene, answer["id"])
    assert (found["state"], found["reason"]) == ("gone", "vm_lost")


def test_a_cancel_ends_a_placed_check_and_reaches_a_running_one(scene: Moves) -> None:
    session = linked(scene)
    scene.desk.online(scene.short, FULL)
    client = scene.fleet.client(scene.short)
    first = place(scene, session, 1).json()
    ended = client.post(BASE + "/cancel", json={"id": first["id"], "reason": "superseded"}).json()
    assert (ended["state"], ended["reason"]) == ("ended", "cancelled")
    second = place(scene, session, 2).json()
    target = scene.room if second["target_id"] == scene.room.id else scene.short
    report(scene, target, second["id"], "running")
    running = client.post(BASE + "/cancel", json={"id": second["id"], "reason": "closed"}).json()
    assert running["state"] == "running"
    assert [item["cancel"] for item in orders(scene, target)] == ["closed"]
    assert report(scene, target, second["id"], "running").json() == {"state": "running", "cancel": "closed"}


def test_a_device_reads_and_reports_only_its_own_placements(scene: Moves) -> None:
    session = linked(scene)
    scene.desk.online(scene.short, FULL)
    answer = place(scene, session).json()
    stranger = scene.device(ROOM)
    assert report(scene, stranger, answer["id"], "running").status_code == 404
    response = scene.fleet.client(stranger).post(BASE + "/poll", json={"ids": [answer["id"]]})
    assert response.json() == {"placements": []}
    response = scene.fleet.client(stranger).post(BASE + "/cancel", json={"id": answer["id"], "reason": "closed"})
    assert response.status_code == 404


def test_a_placed_check_counts_in_its_target_s_occupancy(scene: Moves) -> None:
    """ADR-1452: an open placement is a work unit of its target, an ended one is not."""
    from agent_hub.scheduler import occupancy  # noqa: PLC0415 - the scene's hub configures the scheduler

    session = linked(scene)
    scene.desk.online(scene.short, FULL)
    answer = place(scene, session).json()
    with scene.desk.hub.pool.connection() as connection:
        before = occupancy.counts(connection, [scene.room.id], locked=False)
    report(scene, scene.room, answer["id"], "ended", RESULT)
    with scene.desk.hub.pool.connection() as connection:
        after = occupancy.counts(connection, [scene.room.id], locked=False)
    assert before.get(scene.room.id, 0) == after.get(scene.room.id, 0) + 1
