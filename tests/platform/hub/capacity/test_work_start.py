"""Signed requests for central work VM admission."""

from __future__ import annotations

from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from threading import Barrier
from typing import Any

import pytest

from agent_hub.capacity import later, starts
from agent_hub.scheduler import load
from tests.platform.hub.capacity.test_moves import ROOM, Moves
from tests.platform.hub.device.support import Fleet, org_device_scene
from tests.platform.hub.images.occupancy_switch import counts_the_occupancy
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
        "kind": "work",
        "action": action,
    }


def waits(answer: dict[str, Any]) -> tuple[Any, Any]:
    """The state of a work start's answer and the reason its `held_back` names (ML-16,
    contracts/changes/ML-16-WORK-START-HELD-BACK.md): a judged `waiting` of the kinds `work` and `ci` names why it
    waits; every other answer, a poll before the ticket's retry time included, names none (None)."""
    found = answer.get("held_back")
    return answer.get("state"), found.get("reason") if isinstance(found, dict) else None


def judged(ask: Callable[[], dict[str, Any]]) -> dict[str, Any]:
    """The answer of a start once it was judged, as its runner gets it: a request that met the held placement lock
    names `poll_after_ms`, the hub judges the ticket right after that answer (`agent_hub.capacity.later`), and the
    runner asks again."""
    for _ in range(20):
        answer = ask()
        if later.POLL_AFTER not in answer:
            return answer
        later.wait()
    pytest.fail(f"never judged: {answer}")


def test_grant_is_scoped_idempotent_and_released(scene: Moves) -> None:
    _, session = scene.task(state="working")
    scene.desk.offline(scene.room)
    client = scene.fleet.client(scene.short)
    assert scene.fleet.client(scene.room).post(PATH, json=request(session)).status_code == 403
    for _ in range(2):
        assert client.post(PATH, json=request(session)).json() == {"state": "grant"}
    assert waits(client.post(PATH, json=request(session, 2)).json()) == ("waiting", "busy")
    assert client.post(PATH, json=request(session, action="close")).json() == {"state": "closed"}
    assert client.post(PATH, json=request(session)).json() == {"state": "closed"}
    scene.desk.hub.clock.advance(4)
    assert client.post(PATH, json=request(session, 2)).json() == {"state": "grant"}


def test_a_refused_start_waits_unassigned_until_a_device_reports_room(scene: Moves) -> None:
    """Without a better device the caller's own device gets the grant, whatever it reports (its runner frees room at
    the start); its physical refusal leaves the ticket without a target until another device has room."""
    _, session = scene.task(state="working")
    scene.desk.offline(scene.room)
    scene.desk.online(scene.short, {**ROOM, "memory_free_mib": 1})
    client = scene.fleet.client(scene.short)
    assert client.post(PATH, json=request(session)).json() == {"state": "grant"}
    assert waits(client.post(PATH, json=request(session, action="refuse")).json()) == ("waiting", "refused")
    assert scene.desk.rows("SELECT target FROM hub.work_start WHERE session_id=%s", session) == [(None,)]
    scene.desk.hub.clock.advance(4)
    scene.desk.online(scene.room, ROOM)
    assert client.post(PATH, json=request(session)).json() == {"state": "moving"}
    assert scene.mark(session).target == scene.room.id


def test_a_full_device_without_a_better_one_grants_its_own_start(scene: Moves) -> None:
    """No free slot and no ready pool VM, but no other device: the start is granted there and never waits for the
    queue's time-out (the runner stops an idle VM for it, ADR-364)."""
    _, session = scene.task(state="working")
    scene.desk.offline(scene.room)
    scene.desk.online(scene.short, {**ROOM, "pool_ready": 0})
    client = scene.fleet.client(scene.short)
    assert client.post(PATH, json=request(session)).json() == {"state": "grant"}


def test_occupancy_orders_before_the_load_score(scene: Moves) -> None:
    """ADR-1452: the smallest occupancy first, the load score only between equal devices; a device with more work does
    not take the start for its lower score."""
    _, session = scene.task(state="working")
    scene.desk.offline(scene.short)
    for _ in range(2):
        _other, busy = scene.desk.started()
        scene.desk.walk(busy, "vm_assigning", "prompt_delivering", "working", device=scene.room)
    scene.desk.online(scene.short, ROOM, load=(55, 30))
    scene.desk.online(scene.room, ROOM, load=(5, 10))
    client = scene.fleet.client(scene.short)
    with counts_the_occupancy():
        assert client.post(PATH, json=request(session)).json() == {"state": "grant"}


def test_tickets_waiting_on_another_device_never_hold_back_a_start_on_an_idle_device(scene: Moves) -> None:
    """The yield to an older ticket looks only at tickets of the same device: starts that wait on a full device do not
    starve a later start on an idle one (Review 2 of pull request 1515, finding 2)."""
    blocked = [scene.task(state="working")[1] for _ in range(6)]
    scene.desk.offline(scene.room)
    short = scene.fleet.client(scene.short)
    answers = [short.post(PATH, json=request(session)).json()["state"] for session in blocked]
    assert answers == ["grant"] + ["waiting"] * 5
    scene.desk.hub.clock.advance(3)  # the waiting tickets of the full device are due again now
    scene.desk.online(scene.room, ROOM)
    _task, later = scene.desk.started()
    scene.desk.walk(later, "vm_assigning", "prompt_delivering", "working", device=scene.room)
    room = scene.fleet.client(scene.room)
    assert room.post(PATH, json=request(later, 7)).json() == {"state": "grant"}


def test_older_due_tickets_of_the_device_never_hold_back_a_move(scene: Moves) -> None:
    """Older tickets of the same device that are due take its local grant first, but a younger start is still judged
    for a move: two older CI tickets that cannot move do not starve it (Review 2 of #1536, finding 1)."""
    checks = [scene.task(state="working")[1] for _ in range(3)]
    _, work = scene.task(state="working")
    scene.desk.online(scene.short, ROOM, load=(55, 30))
    scene.desk.online(scene.room, ROOM, load=(5, 10))
    short = scene.fleet.client(scene.short)
    answers = []
    for session in checks:
        answers.append(short.post(PATH, json={**request(session), "kind": "ci"}).json()["state"])
        scene.desk.hub.clock.advance(1)
    assert answers == ["grant", "waiting", "waiting"]
    scene.desk.hub.clock.advance(2)  # both waiting checks are due now and have not polled since
    assert short.post(PATH, json=request(work, 9)).json() == {"state": "moving"}
    assert scene.mark(work).target == scene.room.id


def test_an_older_due_ticket_takes_the_local_grant_first(scene: Moves) -> None:
    """While an older ticket of the device is due, a younger one does not take the device's local grant: the older
    one gets it at its next poll (the device's order, Review 1 of #1559)."""
    first, older, younger = (scene.task(state="working")[1] for _ in range(3))
    scene.desk.offline(scene.room)
    short = scene.fleet.client(scene.short)
    assert short.post(PATH, json=request(first)).json() == {"state": "grant"}
    assert waits(short.post(PATH, json=request(older, 2)).json()) == ("waiting", "busy")
    assert short.post(PATH, json=request(first, action="close")).json() == {"state": "closed"}
    scene.desk.hub.clock.advance(3)  # the older ticket is due and has not polled since
    assert waits(short.post(PATH, json=request(younger, 3)).json()) == ("waiting", "turn")
    assert short.post(PATH, json=request(older, 2)).json() == {"state": "grant"}


def test_a_target_without_room_before_its_bookings_is_not_weighed(scene: Moves) -> None:
    """Targets that have no room for the task and its VM by their reported RAM are passed without reading their
    bookings: four of them ahead of a fifth with room do not use up `starts.WEIGHED` (Review 2 of #1536, finding 2)."""
    tight = [scene.device() for _ in range(starts.WEIGHED)]
    roomy = scene.device()
    _, session = scene.task(state="working", away=(*tight, roomy))
    scene.desk.offline(scene.room)
    scene.desk.online(scene.short, ROOM, load=(70, 50))
    for device in tight:
        scene.desk.online(device, {**ROOM, "memory_free_mib": 6000}, load=(1, 2))
    scene.desk.online(roomy, ROOM, load=(20, 30))
    client = scene.fleet.client(scene.short)
    assert client.post(PATH, json=request(session)).json() == {"state": "moving"}
    assert scene.mark(session).target == roomy.id


def test_a_lease_renews_while_its_grant_is_polled(scene: Moves) -> None:
    _, session = scene.task(state="working")
    scene.desk.offline(scene.room)
    client = scene.fleet.client(scene.short)
    assert client.post(PATH, json=request(session)).json() == {"state": "grant"}
    for _ in range(3):
        scene.desk.hub.clock.advance(20)
        assert client.post(PATH, json=request(session)).json() == {"state": "grant"}
    assert waits(client.post(PATH, json=request(session, 2)).json()) == ("waiting", "busy")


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


def test_an_admission_reads_the_workgroups_candidates_once(scene: Moves, monkeypatch: pytest.MonkeyPatch) -> None:
    """ADR-1191: an admission judged in full reads the candidate devices of the workgroup once - the plan of a move
    takes the rows the admission read (`room.plan` with `read`) - whether it asks a move or grants the start on the
    caller's device. Each read is a statement over every device of the workgroup; read twice, it took about 40 % of
    the admission at production volume (`test_work_start_timing.py`)."""
    _, moving = scene.task(state="working")
    _, staying = scene.task(state="working")
    scene.desk.online(scene.short, ROOM, load=(55, 30))
    scene.desk.online(scene.room, ROOM, load=(5, 10))
    client = scene.fleet.client(scene.short)
    reads: list[str] = []
    original = load.candidates

    def counted(*args: Any, **kwargs: Any) -> Any:
        reads.append(str(args[1]))
        return original(*args, **kwargs)

    monkeypatch.setattr(load, "candidates", counted)  # after the scene: its placements read them as well
    assert client.post(PATH, json=request(moving)).json() == {"state": "moving"}
    assert len(reads) == 1, reads
    scene.desk.offline(scene.room)
    assert client.post(PATH, json=request(staying, 2)).json() == {"state": "grant"}
    assert len(reads) == 2, reads


def test_refusal_unassigns_and_a_lapsed_grant_is_never_replayed(scene: Moves) -> None:
    """A lapsed lease that nobody closed is taken up again by its next poll, but its grant is void: another start
    that took the device meanwhile keeps it, and the old ticket waits."""
    _, session = scene.task(state="working")
    scene.desk.offline(scene.room)
    client = scene.fleet.client(scene.short)
    assert client.post(PATH, json=request(session)).json() == {"state": "grant"}
    assert client.post(PATH, json={**request(session), "cpus": 4}).is_error
    assert waits(client.post(PATH, json=request(session, action="refuse")).json()) == ("waiting", "refused")
    assert scene.desk.rows("SELECT target FROM hub.work_start WHERE session_id=%s", session) == [(None,)]
    assert client.post(PATH, json=request(session, 2)).json() == {"state": "grant"}
    scene.desk.hub.clock.advance(31)
    scene.desk.online(scene.short, ROOM)
    assert client.post(PATH, json=request(session, 3)).json() == {"state": "grant"}
    assert waits(client.post(PATH, json=request(session, 2)).json()) == ("waiting", "busy")
    assert client.post(PATH, json=request(session, 3, action="close")).json() == {"state": "closed"}
    scene.desk.hub.clock.advance(4)
    assert client.post(PATH, json=request(session, 2)).json() == {"state": "grant"}


def test_simultaneous_sessions_receive_only_one_grant_for_the_same_host(scene: Moves) -> None:
    sessions = [scene.task(state="working")[1] for _ in range(2)]
    scene.desk.offline(scene.room)
    barrier = Barrier(2)

    def poll(session: str) -> str:
        client = scene.fleet.client(scene.short)
        barrier.wait(timeout=5)
        return str(judged(lambda: client.post(PATH, json=request(session)).json())["state"])

    with ThreadPoolExecutor(max_workers=2) as workers:
        assert sorted(workers.map(poll, sessions)) == ["grant", "waiting"]
    assert scene.desk.rows("SELECT count(*) FROM hub.work_start WHERE target IS NULL") == [(1,)]


def test_move_skips_host_with_room_for_only_the_work_vm(scene: Moves) -> None:
    third = scene.device()
    _, session = scene.task(state="working", away=(third,))
    scene.desk.online(scene.short, ROOM, load=(70, 50))
    scene.desk.online(scene.room, {**ROOM, "memory_free_mib": 6000}, load=(1, 2))
    scene.desk.online(third, ROOM, load=(20, 30))
    client = scene.fleet.client(scene.short)
    assert client.post(PATH, json=request(session)).json() == {"state": "moving"}
    assert scene.mark(session).target == third.id


def test_only_the_hub_sizes_a_work_vm(scene: Moves) -> None:
    _, session = scene.task(state="working")
    scene.desk.offline(scene.room)
    client = scene.fleet.client(scene.short)
    scene.desk.execute("UPDATE hub.device SET vm_class = 'M6' WHERE id = %s", scene.short.id)
    assert client.post(PATH, json={**request(session), "cpus": 16}).is_error
    assert client.post(PATH, json=request(session)).json() == {"state": "grant"}
    assert scene.desk.rows("SELECT memory_mib FROM hub.work_start WHERE session_id=%s", session) == [(4096,)]


def test_ci_controller_must_have_a_link_and_cannot_collect_work(scene: Moves) -> None:
    task, session = scene.task(state="working")
    controller = scene.fleet.client(scene.room)
    check = {**request(session), "kind": "ci"}
    assert controller.post(PATH, json=check).status_code == 403
    scene.desk.execute(
        "INSERT INTO hub.pr_link (wg_id,epoch,tag,task_id,session_id,created_at) VALUES (%s,1,'test',%s,%s,%s)",
        scene.desk.wg,
        task,
        session,
        scene.now(),
    )
    assert controller.post(PATH, json=request(session)).status_code == 403
    assert controller.post(PATH, json=check).json() == {"state": "grant"}
    assert scene.desk.rows("SELECT target::text FROM hub.work_start WHERE session_id=%s", session) == [(scene.room.id,)]


def test_a_ci_check_is_judged_on_its_controller_alone(scene: Moves) -> None:
    """A CI check runs on its controller: no filter of a session placement (the task's model, the owner's credential,
    the strain) holds it back there, only the offered size and another open grant."""
    task, session = scene.task(state="working")
    scene.desk.execute(
        "INSERT INTO hub.pr_link (wg_id,epoch,tag,task_id,session_id,created_at) VALUES (%s,1,'test',%s,%s,%s)",
        scene.desk.wg,
        task,
        session,
        scene.now(),
    )
    scene.desk.execute(
        "UPDATE hub.task SET model_id = 'model-the-controller-does-not-run', model_by_role = false WHERE id = %s", task
    )
    scene.desk.online(scene.room, {**ROOM, "pool_ready": 0}, load=(95, 95))
    controller = scene.fleet.client(scene.room)
    check = {**request(session), "kind": "ci"}
    assert controller.post(PATH, json=check).json() == {"state": "grant"}
    assert waits(controller.post(PATH, json={**check, "ticket": f"{2:016x}"}).json()) == ("waiting", "busy")
