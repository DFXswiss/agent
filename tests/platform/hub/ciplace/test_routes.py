"""ML-20 (`agent_hub.ciplace`): the hub places a CI check on any eligible device with room, never bound to its
controller's device; real PostgreSQL, the routes as a device calls them and the job `ciplace.place` as the hub runs it.

The scene of the capacity suites (`tests/platform/hub/capacity/test_moves.Moves`): the session of the pull request runs
on `S` (`scene.short`), whose CI controller asks; `R` (`scene.room`) and further devices of the workgroup may take the
check. Every device announced `ci.placed_check`. A request is stored `requested`; the job's round (`decided`) places it.
"""

from __future__ import annotations

import dataclasses
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import timedelta
from typing import Any, cast
from uuid import UUID

import psycopg
import pytest
from psycopg.types.json import Jsonb

from agent_hub.audit import readwait
from agent_hub.audit.chain import AUDIT_LOCK, verify_chain
from agent_hub.ciplace import jobs, store
from agent_hub.features import CI_CHECK_ANYWHERE
from agent_hub.scheduler import load, occupancy
from agent_hub.scheduler.core import Candidate, Capacity, Load
from tests.platform.hub.capacity.test_moves import ROOM, Moves
from tests.platform.hub.ciplace.test_routes_timing import FIGURES
from tests.platform.hub.conftest import HubDatabase, switched_off
from tests.platform.hub.device.support import Fleet, org_device_scene
from tests.platform.hub.images.occupancy_switch import counts_the_occupancy
from tests.platform.hub.orgs.support import Actor, World, new_id
from tests.platform.hub.seeding import seeding
from tests.platform.hub.tasks.support import Desk

BASE = "/v1/device/ci-placements"
FULL = {**ROOM, "memory_free_mib": 1000}
"""A device whose free RAM holds no check: no room, although its former VM count says 7 free."""
FITTING = {**ROOM, "cpus": 8, "disk_container_free_mib": 200_000, "disk_container_growth_mib": 0}
"""A device with CPU, RAM and disk for a check of two cores, each figure measured."""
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


def decided(scene: Moves) -> int:
    """One round of the job `ciplace.place`; the number of rows it decided."""
    return jobs.run(scene.context)


def placed(scene: Moves, session: str, ticket: int = 1, cpus: int = 2) -> dict[str, Any]:
    """The request stored (`requested`, no target yet), one round of the job, and the placement as the source polls
    it."""
    answer = place(scene, session, ticket, cpus).json()
    assert (answer["state"], answer["target_id"], answer["result_sealed"]) == ("requested", None, None)
    decided(scene)
    return poll(scene, answer["id"])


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
    """The acceptance of ML-20 at the hub: `S` has no room, `R` has; the request is stored, the job's next round places
    it on `R`, `R` reads it in its desired state with the sealed order only, and the result reaches `S` sealed as it
    came."""
    session = linked(scene)
    scene.desk.online(scene.short, FULL)
    client = scene.fleet.client(scene.short)
    with counts_the_occupancy():
        assert client.post(BASE + "/room", json={"session_id": session, "cpus": 2}).json() == {"room": True}
    answer = placed(scene, session)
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
    # the switch is on: every device of the feature reads `ci_place` true, also one without open placements
    assert (scene.state(scene.short)["ci_place"], scene.state(scene.room)["ci_place"]) == (True, True)
    claimed = {"state": "running", "cancel": None, "claimed": True}
    assert report(scene, scene.room, answer["id"], "running").json() == claimed
    assert poll(scene, answer["id"])["state"] == "running"
    assert report(scene, scene.room, answer["id"], "running").json() == claimed  # a repeated claim: acknowledged again
    assert report(scene, scene.room, answer["id"], "ended", RESULT).json() == {
        "state": "ended",
        "cancel": None,
        "claimed": False,
    }
    assert poll(scene, answer["id"]) == {
        "id": answer["id"],
        "state": "ended",
        "reason": None,
        "target_id": scene.room.id,
        "result_sealed": RESULT,
    }
    assert orders(scene, scene.room) == []
    # E-66: the row is kept, and every change of its state is in the history (placed, running, ended)
    assert scene.desk.rows("SELECT state FROM hub.ci_placement WHERE id = %s", answer["id"]) == [("ended",)]
    kept = scene.desk.rows(
        "SELECT count(*) FROM hub.row_history WHERE table_name = 'ci_placement' AND row_key ->> 'id' = %s",
        answer["id"],
    )
    assert kept == [(3,)]
    with scene.desk.hub.pool.connection() as connection:
        assert store.waited_with_room(connection, scene.now() - store.PLACED_LOST, now=scene.now()) == 0


def test_the_controller_s_own_device_is_one_candidate_like_every_other(scene: Moves) -> None:
    """No device is preferred and none left out: with room only on `S`, the check goes to `S`."""
    session = linked(scene)
    scene.desk.online(scene.room, FULL)
    assert placed(scene, session)["target_id"] == scene.short.id


def test_the_least_occupied_device_with_room_comes_first(scene: Moves) -> None:
    """ADR-1452: `S` runs the session (one unit), `R` nothing: `R` takes the check, and a second check goes to the
    device that is then least occupied."""
    session = linked(scene)
    assert placed(scene, session, 1)["target_id"] == scene.room.id
    assert placed(scene, session, 2)["target_id"] in {scene.short.id, scene.room.id}
    assert scene.desk.rows("SELECT count(*) FROM hub.ci_placement") == [(2,)]


def test_among_equally_occupied_devices_the_free_figure_orders_while_every_one_has_it(
    scene: Moves, monkeypatch: pytest.MonkeyPatch
) -> None:
    """ML-22 (ADR-2020 D-2020-15): the placement orders like every other (`core.free_key`). With the switch
    `placement_free_figure` on - `load.candidates` then gives every device its stored figure - the freer of two devices
    of equal occupancy comes first, not the lower score; with the switch off (no figure) the lower score comes first as
    before, and so it does while one device lacks a figure."""
    announce(scene)
    room = Capacity(vm_memory_budget_mib=16384)
    busy = Load(score=80, measured_at=scene.now())
    idle = Load(score=10, measured_at=scene.now())
    freer = Candidate(device_id=scene.short.id, online=True, capacity=room, load=busy, free_milli=900)
    bound = Candidate(device_id=scene.room.id, online=True, capacity=room, load=idle, free_milli=100)
    found: list[Candidate] = []
    monkeypatch.setattr(load, "candidates", lambda db, wg, now, seconds, reserved_now: found)
    with scene.desk.hub.pool.connection() as connection:

        def order() -> list[str]:
            chosen = store.eligible(connection, scene.desk.wg, 2, scene.now(), 90, locked=False)
            return [device for device, _class in chosen]

        found[:] = [bound, freer]  # the switch on
        assert order() == [scene.short.id, scene.room.id]
        found[:] = [dataclasses.replace(bound, free_milli=None), dataclasses.replace(freer, free_milli=None)]  # off
        assert order() == [scene.room.id, scene.short.id]
        found[:] = [bound, dataclasses.replace(freer, free_milli=None)]  # one device without a figure
        assert order() == [scene.room.id, scene.short.id]
        connection.rollback()


@pytest.mark.parametrize("delay", [{"reports_behind": 301.0}, {"prompts_waiting": 3}], ids=["reports", "prompts"])
def test_a_device_whose_runner_is_delayed_takes_a_check_last(
    scene: Moves, monkeypatch: pytest.MonkeyPatch, delay: dict[str, Any]
) -> None:
    """A delayed device (`core.delayed`) comes after every other one whatever its occupancy and its score, and still
    takes the check when it is the only one with room."""
    announce(scene)
    room = Capacity(vm_memory_budget_mib=16384)
    idle = Load(score=10, measured_at=scene.now())
    late = Candidate(device_id=scene.short.id, online=True, capacity=room, load=idle, **delay)
    busy = Candidate(
        device_id=scene.room.id, online=True, capacity=room, load=dataclasses.replace(idle, score=80), occupancy=3
    )
    found: list[Candidate] = []
    monkeypatch.setattr(load, "candidates", lambda db, wg, now, seconds, reserved_now: found)
    with scene.desk.hub.pool.connection() as connection:

        def order() -> list[str]:
            chosen = store.eligible(connection, scene.desk.wg, 2, scene.now(), 90, locked=False)
            return [device for device, _class in chosen]

        found[:] = [late, busy]
        assert order() == [scene.room.id, scene.short.id]
        found[:] = [late, dataclasses.replace(busy, online=False)]
        assert order() == [scene.short.id]
        connection.rollback()


def test_without_room_anywhere_the_request_ends_no_room(scene: Moves) -> None:
    """The job finds no device with room: the request ends `gone` with `no_room`, and its source runs the check."""
    session = linked(scene)
    scene.desk.online(scene.short, FULL)
    scene.desk.online(scene.room, FULL)
    client = scene.fleet.client(scene.short)
    assert client.post(BASE + "/room", json={"session_id": session, "cpus": 2}).json() == {"room": False}
    found = placed(scene, session)
    assert (found["state"], found["reason"], found["target_id"]) == ("gone", "no_room", None)
    assert scene.desk.rows("SELECT count(*) FROM hub.ci_placement") == [(1,)]
    with scene.desk.hub.pool.connection() as connection:
        assert store.waited_with_room(connection, scene.now() - store.PLACED_LOST, now=scene.now()) == 0


def test_a_check_without_room_anywhere_is_kept_as_waiting(scene: Moves) -> None:
    """The measuring runs read it (`agent_hub.measuring.precedence`): one row per controller, workgroup and size, which
    every further answer without room renews and an answer with room leaves as it is."""
    session = linked(scene)
    client = scene.fleet.client(scene.short)

    def asked(cpus: int, capacity: dict[str, int]) -> list[tuple[Any, ...]]:
        scene.desk.online(scene.short, capacity)
        scene.desk.online(scene.room, capacity)
        answer = client.post(BASE + "/room", json={"session_id": session, "cpus": cpus})
        assert answer.json() == {"room": capacity is ROOM}
        return scene.desk.rows("SELECT source_id::text, wg_id::text, cpus, asked_at FROM hub.ci_wait ORDER BY cpus")

    assert asked(2, ROOM) == []
    first = scene.now()
    assert asked(2, FULL) == [(scene.short.id, scene.desk.wg, 2, first)]
    scene.desk.hub.clock.advance(5)
    second = scene.now()
    assert asked(4, FULL) == [
        (scene.short.id, scene.desk.wg, 2, first),
        (scene.short.id, scene.desk.wg, 4, second),
    ]
    assert asked(2, FULL)[0][3] == second
    scene.desk.hub.clock.advance(5)
    assert asked(2, ROOM)[0][3] == second


def test_a_device_without_the_feature_is_no_target(scene: Moves) -> None:
    session = linked(scene)
    scene.desk.online(scene.short, FULL)
    scene.desk.execute(
        "UPDATE hub.device SET features = array_remove(features, %s) WHERE id = %s", store.FEATURE, scene.room.id
    )
    found = placed(scene, session)
    assert (found["state"], found["reason"]) == ("gone", "no_room")


def test_only_a_device_of_the_workgroup_asks_for_a_linked_pull_request(scene: Moves) -> None:
    """The condition of the hub's admission of a CI VM (`starts._owner`, kind `ci`): no link, no placement."""
    _task, session = scene.task(state="working")
    announce(scene)
    assert place(scene, session).status_code == 403
    response = scene.fleet.client(scene.short).post(BASE + "/room", json={"session_id": session, "cpus": 2})
    assert response.status_code == 403
    assert scene.desk.rows("SELECT count(*) FROM hub.ci_placement") == [(0,)]


def test_a_repeated_request_answers_its_row_as_it_stands(scene: Moves) -> None:
    session = linked(scene)
    first = place(scene, session).json()
    assert place(scene, session).json() == first  # still requested
    decided(scene)
    again = place(scene, session).json()
    assert again == poll(scene, first["id"])
    assert again["state"] == "placed"
    assert scene.desk.rows("SELECT count(*) FROM hub.ci_placement") == [(1,)]


def withdraw(scene: Moves, session: str, ticket: int = 1, caller: Actor | None = None) -> Any:
    body = {"ticket": f"{ticket:032x}", "session_id": session, "cpus": 2, "reason": "stopped"}
    return scene.fleet.client(caller or scene.short).post(BASE + "/cancel", json=body)


@pytest.mark.parametrize("state", ["requested", "placed"])
def test_a_request_whose_answer_was_lost_is_settled_by_its_ticket_before_its_claim(scene: Moves, state: str) -> None:
    """Nothing ran: it ends, and a claim that comes afterwards is refused, so nothing will run either."""
    session = linked(scene)
    scene.desk.online(scene.short, FULL)
    ident = place(scene, session).json()["id"]
    if state == "placed":
        decided(scene)
        assert poll(scene, ident)["target_id"] == scene.room.id
    answer = withdraw(scene, session).json()
    assert (answer["id"], answer["state"], answer["reason"]) == (ident, "ended", "cancelled")
    assert answer["result_sealed"] is None
    assert decided(scene) == 0
    assert orders(scene, scene.room) == []
    if state == "placed":
        assert report(scene, scene.room, ident, "running").json()["claimed"] is False
    assert withdraw(scene, session).json() == answer


def test_a_claimed_check_is_never_withdrawn_by_its_ticket(scene: Moves) -> None:
    """Its target runs it: the answer names it as it stands and no cancel reaches the target, whose result stays."""
    session = linked(scene)
    scene.desk.online(scene.short, FULL)
    ident = placed(scene, session)["id"]
    assert report(scene, scene.room, ident, "running").json()["claimed"] is True
    assert withdraw(scene, session).json() == poll(scene, ident)
    [order] = orders(scene, scene.room)
    assert (order["state"], order["cancel"]) == ("running", None)
    assert report(scene, scene.room, ident, "ended", RESULT).json()["state"] == "ended"
    assert withdraw(scene, session).json() == poll(scene, ident)
    assert poll(scene, ident)["result_sealed"] == RESULT


def test_a_ticket_the_hub_does_not_know_is_closed_for_its_request(scene: Moves) -> None:
    """The request may still be on its way: it is answered with the end and never placed."""
    session = linked(scene)
    answer = withdraw(scene, session).json()
    assert (answer["state"], answer["reason"], answer["result_sealed"]) == ("ended", "cancelled", None)
    assert place(scene, session).json() == answer
    assert decided(scene) == 0
    assert scene.desk.rows("SELECT count(*) FROM hub.ci_placement") == [(1,)]
    with scene.desk.hub.pool.connection() as connection:
        assert store.waited_with_room(connection, scene.now() - store.PLACED_LOST, now=scene.now()) == 0


@pytest.mark.parametrize("state", ["requested", "running"])
def test_a_request_that_arrives_during_its_withdrawal_keeps_its_one_row(
    scene: Moves, monkeypatch: pytest.MonkeyPatch, state: str
) -> None:
    """The withdrawal found no row, and the request is stored before the withdrawal stores its own: the withdrawal
    settles the request's row as it stands - ended while nothing claimed it, untouched once a device did."""
    session = linked(scene)
    scene.desk.online(scene.short, FULL)
    owned = store._owned
    came: list[str] = []

    def arrives(*args: Any) -> Any:
        monkeypatch.setattr(store, "_owned", owned)  # the request itself is judged as always
        if state == "running":
            came.append(placed(scene, session)["id"])
            assert report(scene, scene.room, came[0], "running").json()["claimed"] is True
        else:
            came.append(place(scene, session).json()["id"])
        return owned(*args)

    monkeypatch.setattr(store, "_owned", arrives)
    body = {"ticket": f"{1:032x}", "session_id": session, "cpus": 2, "reason": "stopped"}
    with scene.desk.hub.pool.connection() as connection, connection.transaction():
        answer, _told = store.withdraw(connection, UUID(scene.short.id), body, scene.now())
    assert [answer["id"]] == came
    assert answer["state"] == ("running" if state == "running" else "ended")
    assert poll(scene, came[0])["state"] == answer["state"]
    assert [order["cancel"] for order in orders(scene, scene.room)] == ([None] if state == "running" else [])
    assert scene.desk.rows("SELECT count(*) FROM hub.ci_placement") == [(1,)]


def test_a_ticket_is_settled_only_for_its_source_and_session(scene: Moves) -> None:
    session = linked(scene)
    _task, unlinked = scene.task(state="working")
    ident = place(scene, session).json()["id"]
    assert withdraw(scene, unlinked).status_code == 400  # the ticket of another session's check
    assert withdraw(scene, unlinked, ticket=2).status_code == 403
    assert withdraw(scene, session, caller=scene.room).json()["id"] != ident  # a ticket counts per source
    assert poll(scene, ident)["state"] == "requested"


def test_a_cancel_names_its_check_in_exactly_one_way(scene: Moves) -> None:
    session = linked(scene)
    ident = place(scene, session).json()["id"]
    ticket = {"ticket": f"{1:032x}", "session_id": session, "cpus": 2}
    client = scene.fleet.client(scene.short)
    wrong: tuple[dict[str, Any], ...] = (
        {},
        {"id": None},
        {"id": ident, **ticket},
        {"ticket": ticket["ticket"]},
        {**ticket, "cpus": None},
    )
    for body in wrong:
        # deliberately invalid requests: the client's check against the contract is off for them (`hub/conftest.py`)
        named = {**body, "reason": "stopped"}
        refused = client.post(BASE + "/cancel", json=named, extensions={"contract": False})
        assert refused.status_code == 400, refused.text
    assert poll(scene, ident)["state"] == "requested"


def test_a_refused_vm_goes_to_the_next_device_and_back_to_its_source_when_none_is_left(scene: Moves) -> None:
    """ADR-1774 section 1.4: the target refused the VM before it existed; the row is `requested` again, the job places
    it on the next device with room, and when none is left the check is `gone` with `refused` and its controller runs
    it itself."""
    third = scene.device(ROOM)
    session = linked(scene)
    scene.desk.online(scene.short, FULL)
    answer = placed(scene, session)
    first = answer["target_id"]
    assert first in {scene.room.id, third.id}
    other = third if first == scene.room.id else scene.room
    first_actor = scene.room if first == scene.room.id else third
    back = {"state": "requested", "cancel": None, "claimed": False}
    assert report(scene, first_actor, answer["id"], "refused").json() == back
    assert orders(scene, first_actor) == []
    decided(scene)
    assert poll(scene, answer["id"])["target_id"] == other.id
    assert [item["id"] for item in orders(scene, other)] == [answer["id"]]
    # a late copy of the first refusal changes nothing, and a late claim of the first device is refused
    assert report(scene, first_actor, answer["id"], "refused").json() == {
        "state": "placed",
        "cancel": None,
        "claimed": False,
    }
    assert report(scene, first_actor, answer["id"], "running").json()["claimed"] is False
    assert poll(scene, answer["id"])["state"] == "placed"
    # the second device claimed it, then its VM was refused before it existed: nothing ran, back to the job
    assert report(scene, other, answer["id"], "running").json()["claimed"] is True
    assert report(scene, other, answer["id"], "refused").json() == back
    decided(scene)
    found = poll(scene, answer["id"])
    assert (found["state"], found["reason"]) == ("gone", "refused")


def test_a_lost_target_s_check_that_never_ran_is_placed_anew(scene: Moves) -> None:
    third = scene.device(ROOM)
    session = linked(scene)
    scene.desk.online(scene.short, FULL)
    answer = placed(scene, session)
    lost = scene.room if answer["target_id"] == scene.room.id else third
    scene.desk.offline(lost)
    scene.desk.hub.clock.advance(int(store.PLACED_LOST.total_seconds()))
    scene.desk.online(scene.short, FULL)
    scene.desk.online(third if lost is scene.room else scene.room, ROOM)  # the other device stayed online
    assert poll(scene, answer["id"])["target_id"] == lost.id  # a poll reads only
    assert decided(scene) == 1
    found = poll(scene, answer["id"])
    assert found["state"] == "placed"
    assert found["target_id"] not in {lost.id, scene.short.id}


def test_a_running_check_whose_target_is_lost_ends_vm_lost(scene: Moves) -> None:
    session = linked(scene)
    scene.desk.online(scene.short, FULL)
    answer = placed(scene, session)
    assert report(scene, scene.room, answer["id"], "running").status_code == 200
    scene.desk.offline(scene.room)
    scene.desk.hub.clock.advance(int(store.RUNNING_LOST.total_seconds()))
    decided(scene)
    found = poll(scene, answer["id"])
    assert (found["state"], found["reason"]) == ("gone", "vm_lost")


def test_a_claimed_check_whose_target_is_offline_past_the_placed_bound_is_never_placed_anew(scene: Moves) -> None:
    """Review 1 pass 3, defect 1: the target claimed the check (`running`, before it obtains the VM) and then went
    offline. Past `PLACED_LOST` - and up to just before `RUNNING_LOST` - the job neither places it anew nor ends it
    `lost`: it may have started, so it stays `running` on its target; a late claim of another device is refused."""
    third = scene.device(ROOM)  # room elsewhere, so a placed check would be placed anew
    session = linked(scene)
    scene.desk.online(scene.short, FULL)
    answer = placed(scene, session)
    target = scene.room if answer["target_id"] == scene.room.id else third
    other = third if target is scene.room else scene.room
    assert report(scene, target, answer["id"], "running").json()["claimed"] is True
    scene.desk.offline(target)
    clock = scene.desk.hub.clock
    placed_lost = int(store.PLACED_LOST.total_seconds())
    for seconds in (placed_lost, int(store.RUNNING_LOST.total_seconds()) - placed_lost - 1):
        clock.advance(seconds)
        scene.desk.online(scene.short, FULL)
        scene.desk.online(other, ROOM)
        with scene.desk.hub.pool.connection() as connection:
            assert store.due(connection, clock(), scene.context.config.device_online_seconds) == []
        decided(scene)
        found = poll(scene, answer["id"])
        assert (found["state"], found["target_id"], found["reason"]) == ("running", target.id, None)
        assert orders(scene, other) == []
        assert report(scene, other, answer["id"], "running").status_code == 404  # never placed there
    clock.advance(1)  # the running bound: `vm_lost`, never a second start
    scene.desk.online(scene.short, FULL)
    decided(scene)
    found = poll(scene, answer["id"])
    assert (found["state"], found["reason"]) == ("gone", "vm_lost")


def test_offline_rows_within_their_bound_never_hold_back_one_past_it(scene: Moves) -> None:
    """Review 1 pass 3, defect 2: 21 placements on offline targets; the 20 older ones are within their bound (their
    target dropped its connection a minute ago), the newest is past it (its target has been away longer than
    `PLACED_LOST`). `due` selects only the newest, so the first round decides it."""
    third = scene.device(ROOM)
    session = linked(scene)
    scene.desk.online(scene.short, FULL)
    ids = [place(scene, session, ticket).json()["id"] for ticket in range(1, 22)]
    now = scene.now()
    for index, ident in enumerate(ids):
        newest = index == len(ids) - 1
        scene.desk.execute(
            "UPDATE hub.ci_placement SET state = 'placed', target_id = %s, memory_mib = 4096, placed_at = %s"
            " WHERE id = %s",
            third.id if newest else scene.room.id,
            now - timedelta(seconds=300 if newest else 3600 - index),
            ident,
        )
    scene.desk.execute(
        "UPDATE hub.device_presence SET disconnected_at = %s WHERE device_id = %s",
        now - timedelta(seconds=60),
        scene.room.id,
    )
    scene.desk.execute(
        "UPDATE hub.device_presence SET disconnected_at = %s WHERE device_id = %s",
        now - store.PLACED_LOST - timedelta(seconds=10),
        third.id,
    )
    with scene.desk.hub.pool.connection() as connection:
        due = store.due(connection, now, scene.context.config.device_online_seconds)
    assert due == [store.Due(ids[-1], "placed")]
    assert decided(scene) == 1
    found = poll(scene, ids[-1])
    assert (found["state"], found["reason"]) == ("gone", "lost")  # no other device has room: back to its source
    assert {poll(scene, ident)["state"] for ident in ids[:-1]} == {"placed"}


def test_a_short_disconnect_of_an_old_placement_neither_places_it_anew_nor_ends_it(scene: Moves) -> None:
    """Defect 4 of Review 1: the bounds count from the time the target went offline (`disconnected_at`), never from the
    placement's age. A check placed ten minutes ago (or running for twenty) whose target dropped its connection ten
    seconds ago stays where it is; only once the target stays away for the bound does the job act."""
    session = linked(scene)
    scene.desk.online(scene.short, FULL)
    answer = placed(scene, session)
    assert answer["target_id"] == scene.room.id
    clock = scene.desk.hub.clock

    def away_briefly() -> None:
        scene.desk.online(scene.short, FULL)
        scene.desk.online(scene.room, ROOM)
        scene.desk.offline(scene.room)
        clock.advance(10)

    clock.advance(600)
    away_briefly()
    decided(scene)
    found = poll(scene, answer["id"])
    assert (found["state"], found["target_id"]) == ("placed", scene.room.id)
    assert report(scene, scene.room, answer["id"], "running").json()["state"] == "running"
    clock.advance(1200)
    away_briefly()
    decided(scene)
    found = poll(scene, answer["id"])
    assert (found["state"], found["target_id"]) == ("running", scene.room.id)
    # away for the bound, counted from the disconnect: the running check ends `vm_lost`
    clock.advance(int(store.RUNNING_LOST.total_seconds()) - 10)
    scene.desk.online(scene.short, FULL)
    decided(scene)
    found = poll(scene, answer["id"])
    assert (found["state"], found["reason"]) == ("gone", "vm_lost")


def test_a_stale_heartbeat_counts_from_the_last_heartbeat(scene: Moves) -> None:
    """A target whose connection stayed open but whose heartbeat stopped is offline since its last heartbeat."""
    session = linked(scene)
    scene.desk.online(scene.short, FULL)
    answer = placed(scene, session)
    clock = scene.desk.hub.clock
    clock.advance(int(store.PLACED_LOST.total_seconds()) - 5)  # the target's heartbeat is that old now
    scene.desk.online(scene.short, FULL)
    with scene.desk.hub.pool.connection() as connection:
        since = store.offline_since(connection, [scene.room.id, scene.short.id], clock(), 30)
    assert since[scene.short.id] is None
    room_since = since[scene.room.id]
    assert room_since is not None
    assert clock() - room_since >= store.PLACED_LOST - timedelta(seconds=5)
    decided(scene)
    assert poll(scene, answer["id"])["target_id"] == scene.room.id  # not yet the bound
    clock.advance(5)
    scene.desk.online(scene.short, FULL)
    decided(scene)
    found = poll(scene, answer["id"])
    assert (found["state"], found["reason"]) == ("gone", "lost")  # no other device has room: back to its source


@pytest.mark.parametrize(
    ("state", "reported", "left"),
    [("placed", "running", "running"), ("running", "ended", "ended"), ("running", "refused", "requested")],
)
def test_a_report_that_comes_before_the_job_s_step_is_never_overwritten(
    scene: Moves, monkeypatch: pytest.MonkeyPatch, state: str, reported: str, left: str
) -> None:
    """Defect 5 of Review 1, in the job: the round read the placement of a lost target as due; before its step locks
    the row, the target's report commits (`running` for a placed check, `ended` for a running one). The step reads the
    row again under its lock and the report wins: the running check is not placed anew, the ended one not `vm_lost`.
    One the target refuses then is `requested` again and left to the next round, which places it elsewhere."""
    third = scene.device(ROOM)  # room elsewhere, so a placed check could be placed anew
    session = linked(scene)
    scene.desk.online(scene.short, FULL)
    answer = placed(scene, session)
    target = scene.room if answer["target_id"] == scene.room.id else third
    if state == "running":
        assert report(scene, target, answer["id"], "running").status_code == 200
    scene.desk.offline(target)
    lost = store.PLACED_LOST if state == "placed" else store.RUNNING_LOST
    scene.desk.hub.clock.advance(int(lost.total_seconds()))
    scene.desk.online(scene.short, FULL)
    for device in (scene.room, third):
        if device is not target:
            scene.desk.online(device, ROOM)
    real = store.due

    def racing(db: Any, now: Any, online_seconds: int) -> list[store.Due]:
        found = real(db, now, online_seconds)
        assert [item.id for item in found] == [answer["id"]]
        body = {"id": answer["id"], "state": reported, "result_sealed": RESULT}
        with scene.desk.hub.pool.connection() as other:  # another request of the target, committed meanwhile
            store.report(other, UUID(target.id), body, now)
        return found

    with monkeypatch.context() as patched:
        patched.setattr(store, "due", racing)
        decided(scene)
    found = poll(scene, answer["id"])
    assert (found["state"], found["target_id"]) == (left, None if left == "requested" else target.id)
    assert found["reason"] is None
    if left == "requested":
        decided(scene)
        found = poll(scene, answer["id"])
        assert found["state"] == "placed"
        assert found["target_id"] not in {target.id, scene.short.id}


def test_one_round_decides_at_most_due_max_rows(scene: Moves, monkeypatch: pytest.MonkeyPatch) -> None:
    """Defect 8 of Review 1 (ADR-1191), in the job: each step takes the placement lock and reads the candidates, so a
    round decides at most `DUE_MAX` rows; the next round takes the rest."""
    monkeypatch.setattr(store, "DUE_MAX", 1)
    session = linked(scene)
    scene.desk.online(scene.short, FULL)
    first, second = place(scene, session, 1).json(), place(scene, session, 2).json()
    assert decided(scene) == 1
    states = sorted(poll(scene, ident)["state"] for ident in (first["id"], second["id"]))
    assert states == ["placed", "requested"]
    assert decided(scene) == 1
    assert {poll(scene, ident)["state"] for ident in (first["id"], second["id"])} == {"placed"}


class _Explained:
    """A connection that keeps the plan of each statement it runs."""

    def __init__(self, connection: Any) -> None:
        self.connection = connection
        self.plans: list[str] = []

    def execute(self, query: str, params: Any = None) -> Any:
        plan = self.connection.execute("EXPLAIN " + query, params).fetchall()
        self.plans.append("\n".join(str(line) for (line,) in plan))
        return self.connection.execute(query, params)


MANY = """
INSERT INTO hub.ci_placement (id, source_id, ticket, session_id, wg_id, epoch, cpus, memory_mib, order_sealed,
  target_id, state, result_sealed, created_at, placed_at, started_at, ended_at)
SELECT gen_random_uuid(), %(source)s, 'f' || lpad(to_hex(i), 31, '0'), %(session)s, %(wg)s, 1, 2, 4096, 'o',
  CASE WHEN i %% 2 = 0 THEN %(target)s::uuid ELSE %(other)s::uuid END, 'ended', 'r', %(at)s, %(at)s, %(at)s, %(at)s
FROM generate_series(1, 5000) i;
INSERT INTO hub.ci_placement (id, source_id, ticket, session_id, wg_id, epoch, cpus, memory_mib, order_sealed,
  target_id, state, created_at, placed_at, started_at)
SELECT gen_random_uuid(), %(source)s, 'e' || lpad(to_hex(i), 31, '0'), %(session)s, %(wg)s, 1, 2, 4096, 'o', %(other)s,
  'running', %(at)s, %(at)s, %(at)s FROM generate_series(1, 1000) i;
INSERT INTO hub.ci_placement (id, source_id, ticket, session_id, wg_id, epoch, cpus, memory_mib, order_sealed,
  target_id, state, created_at, placed_at, started_at)
SELECT o.id, %(source)s, lpad(to_hex(o.i), 32, '0'), %(session)s, %(wg)s, 1, 2, 4096, 'o', %(target)s,
  CASE WHEN o.i %% 2 = 0 THEN 'placed' ELSE 'running' END, %(at)s, %(at)s, CASE WHEN o.i %% 2 = 1 THEN %(at)s END
FROM unnest(%(ids)s::uuid[]) WITH ORDINALITY o(id, i)
"""
"""5,000 ended placements of two targets, which the hub keeps (E-66), 1,000 running ones of the `other` target, and the
open ones `ids` of the first, half of them running."""


def test_many_placements_of_one_target_are_polled_ordered_and_ended_within_their_bounds(
    scene: Moves, migrated_db: HubDatabase, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A poll of `POLL_MAX` placements answers every one of them, and one more is refused. The target's orders are found
    by its key in the index of the open placements, whatever number has ended or is open on another target. Of a lost
    target's open placements a round of the job ends `DUE_MAX`."""
    # another transaction of the hub may hold the audit lock for a while: these limits only stop a hang
    monkeypatch.setattr(jobs, "STEP_RETRY_SECONDS", 60.0)
    monkeypatch.setattr(jobs, "ROUND_RETRY_SECONDS", 60.0)
    session = linked(scene)
    scene.desk.online(scene.short, FULL)
    other = scene.device(FULL)  # online and without room: its placements stay, and it takes none of the lost target
    ids = sorted(new_id() for _index in range(store.POLL_MAX))
    values = {"source": scene.short.id, "target": scene.room.id, "other": other.id, "session": session}
    values["wg"] = scene.desk.wg
    with seeding(scene.desk.hub.pool) as connection:
        for statement in MANY.split(";"):
            connection.execute(statement, {**values, "ids": ids, "at": scene.now() - timedelta(hours=2)})
    with migrated_db.admin() as admin:  # PostgreSQL skips the `ANALYZE` of a role that does not own the table
        admin.execute("ANALYZE hub.ci_placement")
    with scene.desk.hub.pool.connection() as connection:
        explained = _Explained(connection)
        found = store.device_orders(cast(Any, explained), UUID(scene.room.id))
    assert {item["id"] for item in found} == set(ids)
    [plan] = explained.plans
    assert "ci_placement_target" in plan, plan
    assert f"Index Cond: (target_id = '{scene.room.id}'::uuid)" in plan, plan
    client = scene.fleet.client(scene.short)

    def states() -> list[str]:
        response = client.post(BASE + "/poll", json={"ids": ids})
        assert response.status_code == 200, response.text
        placements = response.json()["placements"]
        assert [item["id"] for item in placements] == ids
        return [item["state"] for item in placements]

    assert sorted(states()) == ["placed"] * 25 + ["running"] * 25
    many = client.post(BASE + "/poll", json={"ids": [*ids, new_id()]}, extensions={"contract": False})
    assert many.status_code == 400, many.text
    scene.desk.execute(
        "UPDATE hub.device_presence SET disconnected_at = %s WHERE device_id = %s",
        scene.now() - timedelta(hours=1),
        scene.room.id,
    )
    assert decided(scene) == store.DUE_MAX
    assert states().count("gone") == store.DUE_MAX


def test_a_round_places_while_another_transaction_holds_the_audit_lock(scene: Moves, migrated_db: HubDatabase) -> None:
    """ADR-2964: a placement appends no audit row and takes the audit lock nowhere."""
    session = linked(scene)
    scene.desk.online(scene.short, FULL)
    answer = place(scene, session).json()
    with _audit_lock_held(migrated_db):
        assert decided(scene) == 1
        assert poll(scene, answer["id"])["target_id"] == scene.room.id


def test_a_round_skips_what_another_placement_holds_up(
    scene: Moves, migrated_db: HubDatabase, monkeypatch: pytest.MonkeyPatch
) -> None:
    """While another transaction holds the placement lock, the job's step waits for it only briefly: it is rolled back
    and skipped within the round's bound, the request stays `requested`, and the next round after the holder let go
    places it."""
    monkeypatch.setattr(jobs, "STEP_RETRY_SECONDS", 0.05)
    session = linked(scene)
    scene.desk.online(scene.short, FULL)
    answer = place(scene, session).json()
    skipped = jobs.SKIPPED
    with psycopg.connect(migrated_db.writer_url, autocommit=True) as holder, holder.transaction():
        holder.execute("SELECT pg_catalog.pg_advisory_xact_lock(%s)", (occupancy.LOCK,))
        assert decided(scene) == 0
        assert poll(scene, answer["id"])["state"] == "requested"  # the routes answer while the lock is held
    assert skipped + 1 == jobs.SKIPPED
    assert decided(scene) == 1
    assert poll(scene, answer["id"])["target_id"] == scene.room.id


def test_a_cancel_ends_a_requested_or_placed_check_and_reaches_a_running_one(scene: Moves) -> None:
    session = linked(scene)
    scene.desk.online(scene.short, FULL)
    client = scene.fleet.client(scene.short)
    requested = place(scene, session, 3).json()
    ended = client.post(BASE + "/cancel", json={"id": requested["id"], "reason": "closed"}).json()
    assert (ended["state"], ended["reason"], ended["target_id"]) == ("ended", "cancelled", None)
    decided(scene)
    assert poll(scene, requested["id"])["state"] == "ended"  # the job leaves an ended request alone
    first = placed(scene, session, 1)
    ended = client.post(BASE + "/cancel", json={"id": first["id"], "reason": "superseded"}).json()
    assert (ended["state"], ended["reason"]) == ("ended", "cancelled")
    second = placed(scene, session, 2)
    target = scene.room if second["target_id"] == scene.room.id else scene.short
    report(scene, target, second["id"], "running")
    running = client.post(BASE + "/cancel", json={"id": second["id"], "reason": "closed"}).json()
    assert running["state"] == "running"
    assert [item["cancel"] for item in orders(scene, target)] == ["closed"]
    assert report(scene, target, second["id"], "running").json() == {
        "state": "running",
        "cancel": "closed",
        "claimed": True,
    }


def test_a_check_cancelled_after_its_claim_and_then_refused_ends_cancelled(scene: Moves) -> None:
    """Review 1 pass 4, defect 2: the target claimed the check, the controller cancelled it, and then the target's VM
    was refused before it existed. Nothing ran and nothing is to run: the check ends `ended` with `cancelled` and is
    never requested or placed again."""
    third = scene.device(ROOM)  # room elsewhere, so a requested check would be placed anew
    session = linked(scene)
    scene.desk.online(scene.short, FULL)
    client = scene.fleet.client(scene.short)
    answer = placed(scene, session)
    target = scene.room if answer["target_id"] == scene.room.id else third
    other = third if target is scene.room else scene.room
    assert report(scene, target, answer["id"], "running").json()["claimed"] is True
    assert client.post(BASE + "/cancel", json={"id": answer["id"], "reason": "superseded"}).json()["state"] == "running"
    assert report(scene, target, answer["id"], "refused").json() == {
        "state": "ended",
        "cancel": "superseded",
        "claimed": False,
    }
    assert decided(scene) == 0
    found = poll(scene, answer["id"])
    assert (found["state"], found["reason"], found["target_id"]) == ("ended", "cancelled", target.id)
    assert orders(scene, target) == []
    assert orders(scene, other) == []
    # a late copy of the refusal or of the claim changes nothing
    assert report(scene, target, answer["id"], "refused").json()["state"] == "ended"
    assert report(scene, target, answer["id"], "running").json()["claimed"] is False
    assert poll(scene, answer["id"])["state"] == "ended"


def test_the_job_never_places_a_request_that_carries_a_cancel(scene: Moves) -> None:
    """Review 1 pass 4, defect 2, in the job: a `requested` row that carries the controller's cancel (as a cancelled and
    then refused check of an older hub left it) is ended `ended` with `cancelled` at once, never placed."""
    session = linked(scene)
    scene.desk.online(scene.short, FULL)
    answer = place(scene, session).json()
    scene.desk.execute("UPDATE hub.ci_placement SET cancel = 'closed' WHERE id = %s", answer["id"])
    assert decided(scene) == 1
    found = poll(scene, answer["id"])
    assert (found["state"], found["reason"], found["target_id"]) == ("ended", "cancelled", None)
    assert orders(scene, scene.room) == []
    assert decided(scene) == 0


def test_a_claimed_check_keeps_its_room_until_the_capacity_sample_shows_its_vm(scene: Moves) -> None:
    """Review 1 pass 4, defect 1: the target claims a check (`running`) before its VM exists, so the capacity sample
    the hub holds still shows the RAM free. Until a sample taken after the claim comes, the claimed check keeps its
    room: no second check is placed into the same RAM, and the room route says no."""
    session = linked(scene)
    scene.desk.online(scene.short, FULL)
    one_check = {**ROOM, "memory_free_mib": 6000}  # the RAM of one check of two cores (4096 MiB), not of two
    scene.desk.online(scene.room, one_check)
    client = scene.fleet.client(scene.short)

    def room() -> bool:
        response = client.post(BASE + "/room", json={"session_id": session, "cpus": 2})
        assert response.status_code == 200, response.text
        return bool(response.json()["room"])

    def sampled(at: Any, capacity: dict[str, int]) -> None:
        scene.desk.execute(
            "UPDATE hub.device SET capacity = %s, updated_at = %s WHERE id = %s",
            Jsonb(capacity),
            at,
            scene.room.id,
        )

    clock = scene.desk.hub.clock
    sampled(scene.now() - timedelta(seconds=10), one_check)
    assert room() is True
    answer = placed(scene, session, 1)
    assert answer["target_id"] == scene.room.id
    assert room() is False  # placed: its RAM is taken
    clock.advance(5)
    scene.desk.online(scene.short, FULL)
    scene.desk.online(scene.room, one_check)  # its heartbeat stays fresh; the stored sample's time is `sampled`'s
    assert report(scene, scene.room, answer["id"], "running").json()["claimed"] is True
    assert room() is False  # claimed, no VM yet, the sample older than the claim: it keeps its room
    second = placed(scene, session, 2)
    assert (second["state"], second["reason"]) == ("gone", "no_room")
    # the device's next report after the claim shows the check's VM: the sample decides alone
    clock.advance(5)
    scene.desk.online(scene.short, FULL)
    scene.desk.online(scene.room, one_check)  # its heartbeat stays fresh; the stored sample's time is `sampled`'s
    sampled(scene.now(), {**one_check, "memory_free_mib": 1900})
    assert room() is False
    sampled(scene.now(), one_check)  # RAM came free beside the check's VM
    assert room() is True


@pytest.mark.parametrize(
    ("change", "cpu", "fits"),
    [
        ({}, 10, True),
        ({}, 90, False),  # 0.8 of 8 cores free
        ({"memory_free_mib": 4000}, 10, False),  # below the 4096 MiB of two cores
        ({"disk_container_free_mib": 100}, 10, False),
    ],
    ids=["room", "full by CPU", "full by RAM", "full by disk"],
)
def test_a_check_is_placed_by_cpu_ram_and_disk_and_never_by_a_number_of_vms(
    scene: Moves, change: dict[str, int], cpu: int, fits: bool
) -> None:
    """ADR-2928: a device takes a check of two cores exactly when its own CPU, RAM and disk hold it."""
    session = linked(scene)
    scene.desk.online(scene.short, FULL)
    scene.desk.online(scene.room, {**FITTING, **change}, load=(cpu, 10))
    found = placed(scene, session)
    assert (found["state"], found["target_id"]) == (("placed", scene.room.id) if fits else ("gone", None))


def test_a_request_the_job_cannot_place_ends_unplaced_after_the_hub_s_bound(
    scene: Moves, migrated_db: HubDatabase, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Review 2 defect 1 (E-76): the bound of a request is the hub's. While another transaction holds the placement
    lock for every try, a request within `store.UNPLACED_AFTER` stays `requested`; past it, the job's step that places
    nothing ends it `gone` `unplaced` without the lock, and its source runs it. The source cannot withdraw it: the
    cancel reason `withdrawn` is gone."""
    monkeypatch.setattr(jobs, "STEP_RETRY_SECONDS", 0.05)
    session = linked(scene)
    scene.desk.online(scene.short, FULL)
    answer = place(scene, session).json()
    with psycopg.connect(migrated_db.writer_url, autocommit=True) as holder, holder.transaction():
        holder.execute("SELECT pg_catalog.pg_advisory_xact_lock(%s)", (occupancy.LOCK,))
        assert decided(scene) == 0
        assert poll(scene, answer["id"])["state"] == "requested"  # within the bound
        scene.desk.hub.clock.advance(int(store.UNPLACED_AFTER.total_seconds()))
        scene.desk.online(scene.short, FULL)
        scene.desk.online(scene.room, ROOM)
        assert decided(scene) == 1
        found = poll(scene, answer["id"])
        assert (found["state"], found["reason"], found["target_id"]) == ("gone", store.UNPLACED, None)
    assert decided(scene) == 0  # a gone request is never placed afterwards
    assert orders(scene, scene.room) == []
    client = scene.fleet.client(scene.short)
    # a deliberately invalid request: the client's check against the contract is off for it (`hub/conftest.py`)
    refused = client.post(
        BASE + "/cancel", json={"id": answer["id"], "reason": "withdrawn"}, extensions={"contract": False}
    )
    assert refused.status_code == 400, refused.text


def _switched(scene: Moves, monkeypatch: pytest.MonkeyPatch, on: bool) -> None:
    """The switch `ci_check_anywhere` of the scene's hub for the job and the device state (the routes the app was
    built with stay)."""
    context = scene.context
    switches = context.config.features
    names = switches.on | {CI_CHECK_ANYWHERE} if on else switches.on - {CI_CHECK_ANYWHERE}
    config = dataclasses.replace(context.config, features=dataclasses.replace(switches, on=frozenset(names)))
    monkeypatch.setattr(scene.desk.hub.app.state, "hub", dataclasses.replace(context, config=config))


def test_switching_off_ends_the_requests_unplaced_and_lets_the_open_placements_finish(
    scene: Moves, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Review 2 defect 3: the switch gates only new placements. Switched off with one placement `placed`, one
    `running` and one `requested`: the job ends the request `gone` `unplaced` at once (its source runs it) and places
    nothing; the target still reads its two orders, claims the placed one, both end and are reported, the source reads
    the results, and the target's occupancy drops to nothing."""
    session = linked(scene)
    scene.desk.online(scene.short, FULL)
    waiting_placed = placed(scene, session, 1)
    running = placed(scene, session, 2)
    assert {waiting_placed["target_id"], running["target_id"]} == {scene.room.id}
    assert report(scene, scene.room, running["id"], "running").json()["claimed"] is True
    requested = place(scene, session, 3).json()
    with scene.desk.hub.pool.connection() as connection:
        before = occupancy.counts(connection, [scene.room.id], locked=False).get(scene.room.id, 0)
    _switched(scene, monkeypatch, on=False)
    assert decided(scene) == 1
    found = poll(scene, requested["id"])
    assert (found["state"], found["reason"], found["target_id"]) == ("gone", store.UNPLACED, None)
    assert {item["id"]: item["state"] for item in orders(scene, scene.room)} == {
        waiting_placed["id"]: "placed",
        running["id"]: "running",
    }
    assert orders(scene, scene.short) == []  # a device without open placements reads no field while the switch is off
    assert "ci_placements" not in scene.state(scene.short)
    assert "ci_place" not in scene.state(scene.short)
    # Review 1 pass 10, defect 2: the target still reads its open orders, but `ci_place` false - its own controller
    # hands no check to the hub (`agent_runner.ci.area.Area._anywhere`)
    assert scene.state(scene.room)["ci_place"] is False
    claimed = report(scene, scene.room, waiting_placed["id"], "running").json()
    assert claimed == {"state": "running", "cancel": None, "claimed": True}
    for ident in (waiting_placed["id"], running["id"]):
        assert report(scene, scene.room, ident, "ended", RESULT).json()["state"] == "ended"
        assert (poll(scene, ident)["state"], poll(scene, ident)["result_sealed"]) == ("ended", RESULT)
    assert "ci_placements" not in scene.state(scene.room)  # nothing open on it any more
    with scene.desk.hub.pool.connection() as connection:
        after = occupancy.counts(connection, [scene.room.id], locked=False).get(scene.room.id, 0)
    assert before - after == 2
    assert decided(scene) == 0


@switched_off
def test_with_the_switch_off_only_the_routes_of_a_new_placement_are_gone(scene: Moves) -> None:
    """Review 2 defect 3, a hub built with every feature off: `room` and `place` do not exist, while `poll`,
    `cancel` and `report` answer for a placement made before (inserted here as the switched-on hub stored it), and the
    target lists it in its device state until it ended."""
    session = linked(scene)
    client = scene.fleet.client(scene.short)
    assert client.post(BASE + "/room", json={"session_id": session, "cpus": 2}).status_code == 404
    assert place(scene, session).status_code == 404
    ident = "0193000c-0000-7000-8000-00000000c1a0"
    scene.desk.execute(
        "INSERT INTO hub.ci_placement (id, source_id, ticket, session_id, wg_id, epoch, cpus, memory_mib, order_sealed,"
        " target_id, state, created_at, placed_at) VALUES (%s, %s, %s, %s, %s, 1, 2, 4096, %s, %s, 'placed', %s, %s)",
        ident,
        scene.short.id,
        f"{1:032x}",
        session,
        scene.desk.wg,
        ORDER,
        scene.room.id,
        scene.now(),
        scene.now(),
    )
    assert [item["id"] for item in orders(scene, scene.room)] == [ident]
    assert scene.state(scene.room)["ci_place"] is False  # open rows exist, but no new placement (Review 1 pass 10)
    assert report(scene, scene.room, ident, "running").json()["claimed"] is True
    assert report(scene, scene.room, ident, "ended", RESULT).json()["state"] == "ended"
    assert poll(scene, ident)["result_sealed"] == RESULT
    assert client.post(BASE + "/cancel", json={"id": ident, "reason": "closed"}).json()["state"] == "ended"
    assert "ci_placements" not in scene.state(scene.room)
    # a source that lost an answer still learns what became of its check, and that a request never came
    assert withdraw(scene, session).json()["result_sealed"] == RESULT
    assert withdraw(scene, session, ticket=2).json()["reason"] == "cancelled"


@contextmanager
def _audit_lock_held(database: HubDatabase) -> Iterator[None]:
    """Another transaction holds the global audit lock until the block ends; what waits for the lock in it never
    returns."""
    with psycopg.connect(database.writer_url, autocommit=True) as holder, holder.transaction():
        holder.execute("SELECT pg_catalog.pg_advisory_xact_lock(%s)", (AUDIT_LOCK,))
        yield


def _ok(response: Any) -> dict[str, Any]:
    assert response.status_code == 200, response.text
    return dict(response.json())


@pytest.mark.parametrize("free", ["off", "on"])
def test_every_route_answers_while_another_transaction_holds_the_audit_lock(
    scene: Moves, migrated_db: HubDatabase, monkeypatch: pytest.MonkeyPatch, free: str
) -> None:
    """ADR-1191: each request of the five routes is sent while the audit lock is held, and the job places between two
    holds. The routes' write log rows wait for their place instead; the read log's pass appends them all
    afterwards, and the chain verifies. `free`: the switch `placement_free_figure` (ML-22), whose figure `room` and the
    job's placing read while it is on."""
    monkeypatch.setitem(load._bound, "placement_free_figure", free == "on")
    extra = scene.device(ROOM)
    session = linked(scene)
    scene.desk.online(scene.short, FULL)
    scene.desk.execute(FIGURES)
    devices = {scene.room.id: scene.room, extra.id: extra}
    client = scene.fleet.client(scene.short)
    with _audit_lock_held(migrated_db):
        assert _ok(client.post(BASE + "/room", json={"session_id": session, "cpus": 2})) == {"room": True}
        stored = [_ok(place(scene, session, ticket)) for ticket in (1, 2, 3)]
        assert [item["state"] for item in stored] == ["requested"] * 3
        assert _ok(place(scene, session, 1))["id"] == stored[0]["id"]  # the same ticket again: its row
    ended, unsealed, refused = (item["id"] for item in stored)
    assert decided(scene) == 3
    with _audit_lock_held(migrated_db):
        targets = {ident: devices[poll(scene, ident)["target_id"]] for ident in (ended, unsealed, refused)}
        for ident in (ended, unsealed):
            claimed = _ok(report(scene, targets[ident], ident, "running"))
            assert claimed == {"state": "running", "cancel": None, "claimed": True}
        assert _ok(report(scene, targets[ended], ended, "ended", RESULT))["state"] == "ended"
        gone = _ok(report(scene, targets[unsealed], unsealed, "gone"))
        assert gone == {"state": "gone", "cancel": None, "claimed": False}
        again = _ok(report(scene, targets[refused], refused, "refused"))
        assert again == {"state": "requested", "cancel": None, "claimed": False}
    assert decided(scene) == 1
    with _audit_lock_held(migrated_db):
        moved = poll(scene, refused)
        assert (moved["state"], moved["target_id"] in devices) == ("placed", True)
        assert moved["target_id"] != targets[refused].id
        requested = _ok(place(scene, session, 4))["id"]
        assert _ok(client.post(BASE + "/cancel", json={"id": refused, "reason": "superseded"}))["state"] == "ended"
        cancelled = _ok(client.post(BASE + "/cancel", json={"id": requested, "reason": "closed"}))
        assert (cancelled["state"], cancelled["reason"]) == ("ended", "cancelled")
        assert (poll(scene, requested)["state"], poll(scene, requested)["reason"]) == ("ended", "cancelled")
        last = _ok(place(scene, session, 5))["id"]
        _switched(scene, monkeypatch, on=False)
        assert decided(scene) == 1  # the job ends a request without the lock too
        assert (poll(scene, last)["state"], poll(scene, last)["reason"]) == ("gone", store.UNPLACED)
        # the hub's sweeper may have chained some of them between two holds; the table keeps every row
        waited = scene.desk.rows(
            "SELECT DISTINCT detail->>'route' FROM hub.audit_read_wait WHERE action = 'request.write'"
        )
    assert {route for (route,) in waited} == {route for _method, route in readwait.CI_PLACEMENT_ROUTES}
    scene.desk.hub.flush_read_log()  # after a pass of the sweeper that may run now, which holds the audit lock
    with scene.desk.hub.pool.connection() as connection:
        assert readwait.status(connection)["waiting"] == 0
        assert verify_chain(connection).ok


def test_a_claimed_check_whose_result_its_target_cannot_seal_ends_gone_unsealed(scene: Moves) -> None:
    """Review 2 pass 2, defect 1: the target claimed the check and holds the workgroup key of the order's epoch no
    longer, so it reports `gone` without a result. The row ends `gone` `unsealed` (never placed anew: it may have run),
    leaves its target's list and occupancy, and its source reads the end; `gone` with a result is refused."""
    session = linked(scene)
    scene.desk.online(scene.short, FULL)
    answer = placed(scene, session)
    assert answer["target_id"] == scene.room.id  # the one device with room
    target = scene.room
    assert report(scene, target, answer["id"], "gone", RESULT).status_code == 400
    assert report(scene, target, answer["id"], "running").json()["claimed"] is True
    ended = report(scene, target, answer["id"], "gone")
    assert ended.status_code == 200, ended.text
    assert ended.json() == {"state": "gone", "cancel": None, "claimed": False}
    found = poll(scene, answer["id"])
    assert (found["state"], found["reason"], found["result_sealed"]) == ("gone", store.UNSEALED, None)
    assert answer["id"] not in [item["id"] for item in orders(scene, target)]
    again = report(scene, target, answer["id"], "gone")  # a repeated report changes nothing
    assert again.json()["state"] == "gone"
    assert decided(scene) == 0  # the job never places it anew


def test_a_device_reads_and_reports_only_its_own_placements(scene: Moves) -> None:
    session = linked(scene)
    scene.desk.online(scene.short, FULL)
    answer = placed(scene, session)
    stranger = scene.device(ROOM)
    assert report(scene, stranger, answer["id"], "running").status_code == 404
    response = scene.fleet.client(stranger).post(BASE + "/poll", json={"ids": [answer["id"]]})
    assert response.json() == {"placements": []}
    response = scene.fleet.client(stranger).post(BASE + "/cancel", json={"id": answer["id"], "reason": "closed"})
    assert response.status_code == 404


def test_a_placed_check_counts_in_its_target_s_occupancy(scene: Moves) -> None:
    """ADR-1452: an open placement is a work unit of its target, an ended one is not."""
    session = linked(scene)
    scene.desk.online(scene.short, FULL)
    answer = placed(scene, session)
    with scene.desk.hub.pool.connection() as connection:
        before = occupancy.counts(connection, [scene.room.id], locked=False)
    report(scene, scene.room, answer["id"], "ended", RESULT)
    with scene.desk.hub.pool.connection() as connection:
        after = occupancy.counts(connection, [scene.room.id], locked=False)
    assert before.get(scene.room.id, 0) == after.get(scene.room.id, 0) + 1
