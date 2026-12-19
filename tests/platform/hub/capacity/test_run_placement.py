"""Placed runs at the hub (rule E-92, ADR-1774 gaps V2 and V3, ADR-1776; `agent_hub.capacity.starts._dispatch_run`,
`agent_hub.runplace.store`).

The scene of pull request #4234 of a DFX repository, controlled: the session's device `A` (the scene's device) and a
second device `B` of the workgroup, both certified platform devices of the class sold that announced `run.placed`.
A `test.run` asks for its VM with a work start of kind `run`; the hub places it on the least loaded eligible device,
`A` included, by the same path, and never grants it on `A` by another way.
"""

from __future__ import annotations

from datetime import timedelta
from typing import Any
from uuid import UUID

import pytest

from agent_hub.capacity import disk, starts
from agent_hub.errors import HubError
from agent_hub.runplace import store
from tests.platform.hub.capacity.test_moves import ROOM, Moves
from tests.platform.hub.capacity.test_work_start import PATH
from tests.platform.hub.device.support import Fleet, org_device_scene
from tests.platform.hub.orgs.support import Actor, World, new_id
from tests.platform.hub.tasks.support import Desk

GIB = 1024
REPORT = "/v1/device/run-placements/report"
CANCEL = "/v1/device/run-placements/cancel"
FULL = {**ROOM, disk.ROOM: 0, disk.RECLAIM: 0, disk.MAX: 60 * GIB}
"""Device `A` of #4234: two work VMs of 50 GiB took its 100 GiB quota; no new work VM fits its disk now."""
ROOMY = {**ROOM, disk.ROOM: 150 * GIB, disk.RECLAIM: 0, disk.MAX: 188 * GIB}


@pytest.fixture
def scene(world: World, fleet: Fleet) -> Moves:
    desk = Desk(org_device_scene(world))
    desk.online(desk.scene.device, ROOMY)
    desk.online(desk.scene.other_device, ROOMY)
    moves = Moves(desk, fleet)
    placed(moves, moves.short, moves.room)
    return moves


def placed(scene: Moves, *devices: Actor, vm_class: str = "M6") -> None:
    """The devices are certified platform devices of `vm_class` that announced `run.placed`."""
    scene.desk.execute(
        "UPDATE hub.device SET kind = 'platform', owner_org = NULL, vm_class = %s,"
        " features = array_append(array_remove(features, 'run.placed'), 'run.placed') WHERE id = ANY(%s::uuid[])",
        vm_class,
        [device.id for device in devices],
    )


def operation(
    scene: Moves, session: str, *, device: Actor | None = None, kind: str = "test.run", state: str = "executing"
) -> str:
    """A `test.run` the session's device registered (the hub's record of it, as `agent_hub.operations.register`
    writes it)."""
    ((task, org, wg, owner),) = scene.desk.rows(
        "SELECT task_id, org_id, wg_id, owner_id FROM hub.session WHERE id = %s", session
    )
    found = new_id()
    scene.desk.execute(
        "INSERT INTO hub.operation (id, org_id, wg_id, task_id, session_id, device_id, actor_id, type, state,"
        " created_at) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s)",
        found,
        org,
        wg,
        task,
        session,
        (device or scene.short).id,
        owner,
        kind,
        state,
        scene.now(),
    )
    return found


def busy(scene: Moves, device: Actor, count: int = 2, *, others: tuple[Actor, ...] = ()) -> None:
    """`count` working sessions of other tasks on `device`: the devices of the scene (and `others`) are away while
    they start, so the scheduler places them there, then come back with room."""
    away = [d for d in (scene.short, scene.room, *others) if d.id != device.id]
    for other in away:
        scene.desk.offline(other)
    for _ in range(count):
        _task, session = scene.desk.started()
        scene.desk.walk(session, "vm_assigning", "prompt_delivering", "working", device=device)
    for other in away:
        scene.desk.online(other, ROOMY)


def run(session: str, op: str, ticket: int = 1, *, cpus: int = 1, action: str = "poll") -> dict[str, Any]:
    return {
        "session_id": session,
        "ticket": f"{ticket:016x}",
        "cpus": cpus,
        "kind": "run",
        "action": action,
        "operation_id": op,
    }


def attempts(scene: Moves, session: str) -> list[tuple[Any, ...]]:
    return scene.desk.rows(
        "SELECT target::text, state, reason FROM hub.run_placement WHERE session_id = %s ORDER BY created_at, id",
        session,
    )


def poll(scene: Moves, session: str, op: str, ticket: int = 1, *, cpus: int = 1, device: Actor | None = None) -> Any:
    return scene.fleet.client(device or scene.short).post(PATH, json=run(session, op, ticket, cpus=cpus))


def test_the_less_loaded_device_takes_the_run_although_the_session_device_has_room(scene: Moves) -> None:
    """ADR-1452's order alone decides: `B` is less occupied, so it takes the run while `A` has room - and the session
    stays where it is (no release asked)."""
    _, session = scene.task(state="working")
    busy(scene, scene.short)
    op = operation(scene, session)
    answer = poll(scene, session, op).json()
    assert answer["state"] == "placed"
    assert answer["device_id"] == scene.room.id
    assert attempts(scene, session) == [(scene.room.id, "placed", None)]
    assert scene.mark(session).target is None
    assert scene.desk.rows("SELECT device_id::text FROM hub.session WHERE id = %s", session) == [(scene.short.id,)]


def test_reversed_the_session_device_takes_its_own_run_by_the_same_path(scene: Moves) -> None:
    """The same scene reversed: `B` carries the work, so `A` takes the run - as a placed run with an attempt, never as
    a local grant (rule E-92: one device or two makes no difference)."""
    _, session = scene.task(state="working")
    busy(scene, scene.room, 3)
    op = operation(scene, session)
    answer = poll(scene, session, op).json()
    assert answer == {
        "state": "placed",
        "placement_id": answer["placement_id"],
        "device_id": scene.short.id,
        "placement_state": "placed",
        "duplicate": False,
        "reason": None,
        "outcome": None,
    }
    assert scene.desk.rows("SELECT target::text FROM hub.work_start WHERE session_id = %s", session) == [
        (scene.short.id,)
    ]


@pytest.mark.parametrize("cpus", [1, 2])
def test_issue_4234_a_full_session_device_places_one_and_two_core_runs_on_b(scene: Moves, cpus: int) -> None:
    """#4234: `A`'s disk holds no new work VM; fresh runs of 1 and 2 cores go to `B` at once, `A` and its session
    stay."""
    _, session = scene.task(state="working")
    scene.desk.online(scene.short, FULL)
    op = operation(scene, session)
    answer = poll(scene, session, op, cpus=cpus).json()
    assert (answer["state"], answer["device_id"]) == ("placed", scene.room.id)
    assert scene.mark(session).target is None


def test_a_size_the_source_cannot_offer_is_placed_where_a_target_offers_it(scene: Moves) -> None:
    """The targets' classes decide, never the source's: an M5 source (no 12 cores) gets a 12-core run placed on an M6
    target that offers it."""
    _, session = scene.task(state="working")
    placed(scene, scene.short, vm_class="M5")
    op = operation(scene, session)
    answer = poll(scene, session, op, cpus=12).json()
    assert (answer["state"], answer["device_id"]) == ("placed", scene.room.id)


def test_no_eligible_device_waits_visibly_and_never_grants_locally(scene: Moves) -> None:
    """The source without the feature: no device may take a placed run, so the ticket waits `ineligible` - no grant on
    the caller, no attempt - and is placed as soon as the device announces the feature."""
    scene.desk.execute(
        "UPDATE hub.device SET features = array_remove(features, 'run.placed') WHERE id = %s", scene.short.id
    )
    _, session = scene.task(state="working")
    op = operation(scene, session)
    assert poll(scene, session, op).json() == {"state": "unplaced", "reason": "ineligible"}
    assert scene.desk.rows("SELECT target, reason FROM hub.work_start WHERE session_id = %s", session) == [
        (None, "ineligible")
    ]
    assert attempts(scene, session) == []
    placed(scene, scene.short)
    scene.desk.hub.clock.advance(4)
    assert poll(scene, session, op).json()["state"] == "placed"


def test_a_refusal_holds_the_device_back_only_for_a_while(scene: Moves) -> None:
    """Both devices refuse: the ticket waits `ineligible`, and after the hold both are judged again (no lasting bar)."""
    _, session = scene.task(state="working")
    op = operation(scene, session)
    for _ in range(2):
        answer = poll(scene, session, op).json()
        target = scene.short if answer["device_id"] == scene.short.id else scene.room
        refused = scene.fleet.client(target).post(
            REPORT, json={"placement_id": answer["placement_id"], "event": "refused", "reason": "disk"}
        )
        assert refused.json() == {"state": "refused", "go": False}
    assert poll(scene, session, op).json() == {"state": "unplaced", "reason": "ineligible"}
    scene.desk.hub.clock.advance(int(store.REFUSAL_HOLD.total_seconds()) + 1)
    for device in (scene.short, scene.room):
        scene.desk.online(device, ROOMY)
    assert poll(scene, session, op).json()["state"] == "placed"


def test_the_ticket_is_bound_to_its_operation(scene: Moves) -> None:
    """Another type, another session's operation or an ended one is `404`; the same ticket with another operation,
    another ticket of the operation with other cores, and a close with another operation are `409`."""
    _, session = scene.task(state="working")
    _, other_session = scene.task(state="working")
    client = scene.fleet.client(scene.short)
    assert client.post(PATH, json=run(session, operation(scene, session, kind="github.comment"))).status_code == 404
    assert client.post(PATH, json=run(session, operation(scene, other_session))).status_code == 404
    assert client.post(PATH, json=run(session, operation(scene, session, state="succeeded"))).status_code == 404
    assert client.post(PATH, json=run(session, operation(scene, session, device=scene.room))).status_code == 404
    op, second = operation(scene, session), operation(scene, session)
    assert client.post(PATH, json=run(session, op)).json()["state"] == "placed"
    assert client.post(PATH, json=run(session, second)).status_code == 409
    assert client.post(PATH, json=run(session, op, 2, cpus=2)).status_code == 409
    assert client.post(PATH, json=run(session, second, action="close")).status_code == 409


def test_a_duplicate_ticket_of_one_operation_gets_the_one_attempt(scene: Moves) -> None:
    """A second ticket of the same operation (a duplicate delivery) makes no second attempt: it gets the first one's
    answer with `duplicate`."""
    _, session = scene.task(state="working")
    op = operation(scene, session)
    first = poll(scene, session, op).json()
    second = poll(scene, session, op, 2).json()
    assert second["duplicate"] is True
    assert second["placement_id"] == first["placement_id"]
    assert len(attempts(scene, session)) == 1


def test_the_start_is_authorized_once_per_operation(scene: Moves) -> None:
    """`go` exactly once: to the first token and to its repetition, never to another token, never to a later attempt
    after a lease lost while running."""
    _, session = scene.task(state="working")
    op = operation(scene, session)
    answer = poll(scene, session, op).json()
    target = scene.fleet.client(scene.short if answer["device_id"] == scene.short.id else scene.room)
    pid = answer["placement_id"]
    assert target.post(REPORT, json={"placement_id": pid, "event": "accepted"}).json()["state"] == "accepted"
    token = "a" * 32
    started = {"placement_id": pid, "event": "started", "token": token}
    assert target.post(REPORT, json=started).json() == {"state": "running", "go": True}
    assert target.post(REPORT, json=started).json() == {"state": "running", "go": True}
    assert target.post(REPORT, json={**started, "token": "b" * 32}).json() == {"state": "running", "go": False}
    scene.desk.hub.clock.advance(int(store.ATTEMPT_LEASE.total_seconds()) + 1)
    lost = poll(scene, session, op).json()
    assert (lost["placement_state"], lost["reason"]) == ("lost", "device_lost")
    assert poll(scene, session, op, 2).json()["duplicate"] is True
    assert [row[1] for row in attempts(scene, session)] == ["lost"]


@pytest.mark.parametrize("same_device", [True, False])
def test_a_lease_lost_before_the_start_places_the_run_again(scene: Moves, same_device: bool) -> None:
    """A target that went silent before the start loses only that attempt - on the session's own device as on another
    - and the next poll places the run again, the silent device held back."""
    _, session = scene.task(state="working")
    loaded = scene.room if same_device else scene.short
    busy(scene, loaded, 3)
    op = operation(scene, session)
    first = poll(scene, session, op).json()
    assert first["device_id"] == (scene.short.id if same_device else scene.room.id)
    scene.desk.hub.clock.advance(int(store.ATTEMPT_LEASE.total_seconds()) + 1)
    for device in (scene.short, scene.room):
        scene.desk.online(device, ROOMY)
    again = poll(scene, session, op).json()
    assert again["state"] == "placed"
    assert again["device_id"] != first["device_id"]
    assert [row[1:] for row in attempts(scene, session)] == [("lost", "device_lost"), ("placed", None)]


def test_every_ranked_target_is_weighed_also_past_the_first_four(scene: Moves) -> None:
    """Five less occupied devices whose RAM is booked by moves to them come first and cannot take the run; the sixth,
    busier one takes it - no device is left unweighed (the old cut after `WEIGHED`)."""
    _, session = scene.task(state="working")
    booked = [scene.device(ROOMY) for _ in range(5)]
    last = scene.device(ROOMY)
    placed(scene, *booked, last)
    for device in booked:
        _task, mover = scene.desk.started()
        scene.desk.execute(
            "UPDATE hub.session SET release_target = %s, release_requested_at = %s, release_need_mib = 60000,"
            " release_cut = false"
            " WHERE id = %s",
            device.id,
            scene.now(),
            mover,
        )
    busy(scene, last, 3, others=(*booked,))
    scene.desk.online(scene.short, FULL)
    scene.desk.online(scene.room, FULL)
    assert starts.WEIGHED == 4
    op = operation(scene, session)
    answer = poll(scene, session, op).json()
    assert (answer["state"], answer["device_id"]) == ("placed", last.id)


def test_a_cancel_by_the_source_ends_the_attempt(scene: Moves) -> None:
    _, session = scene.task(state="working")
    op = operation(scene, session)
    answer = poll(scene, session, op).json()
    cancel = {"placement_id": answer["placement_id"], "reason": "operation_ended"}
    assert scene.fleet.client(scene.room).post(CANCEL, json=cancel).status_code == 404  # not the source
    assert scene.fleet.client(scene.short).post(CANCEL, json=cancel).json()["state"] == "cancelled"
    assert [row[1] for row in attempts(scene, session)] == ["cancelled"]
    assert poll(scene, session, op).json() == {"state": "closed"}


def test_the_runs_of_a_moving_session_are_still_placed(scene: Moves) -> None:
    """A run never waits for its session's move (rule E-92): a session with an open release mark gets its run placed."""
    _, session = scene.task(state="working")
    scene.desk.execute(
        "UPDATE hub.session SET release_target = %s, release_requested_at = %s, release_need_mib = 1,"
        " release_cut = false WHERE id = %s",
        scene.room.id,
        scene.now() - timedelta(seconds=1),
        session,
    )
    op = operation(scene, session)
    assert poll(scene, session, op).json()["state"] == "placed"


def test_the_target_reads_its_orders_in_its_desired_state(scene: Moves) -> None:
    """The target lists the attempt in `run_placements` (no command, workspace or credential); a device that did not
    announce `run.placed` gets no such section, and a cancelled attempt leaves the list."""
    _, session = scene.task(state="working")
    op = operation(scene, session)
    answer = poll(scene, session, op).json()
    target = scene.short if answer["device_id"] == scene.short.id else scene.room
    orders = scene.fleet.client(target).get("/v1/device/state").json()["run_placements"]
    assert [(order["placement_id"], order["operation_id"], order["source"], order["state"]) for order in orders] == [
        (answer["placement_id"], op, scene.short.id, "placed")
    ]
    assert set(orders[0]) == {
        "placement_id",
        "operation_id",
        "session_id",
        "task_id",
        "org_id",
        "wg_id",
        "source",
        "cpus",
        "state",
        "expires_at",
    }
    scene.fleet.client(scene.short).post(CANCEL, json={"placement_id": answer["placement_id"], "reason": "restart"})
    assert scene.fleet.client(target).get("/v1/device/state").json()["run_placements"] == []
    scene.desk.execute("UPDATE hub.device SET features = array_remove(features, 'run.placed') WHERE id = %s", target.id)
    assert "run_placements" not in scene.fleet.client(target).get("/v1/device/state").json()


def _target_of(scene: Moves, answer: dict[str, Any]) -> Actor:
    return scene.short if answer["device_id"] == scene.short.id else scene.room


def test_each_report_of_the_target_answers_from_the_attempts_state(scene: Moves) -> None:
    """The report walks the attempt through its states and answers every other report from the state it is in: only
    its target reports, a repeated `accepted` renews, a start needs its token, a started run ends only with `ended` and
    its outcome, and an ended attempt answers its state to everything (the target stops)."""
    _, session = scene.task(state="working")
    op = operation(scene, session)
    answer = poll(scene, session, op).json()
    target = scene.fleet.client(_target_of(scene, answer))
    other = scene.fleet.client(scene.room if _target_of(scene, answer) is scene.short else scene.short)
    pid = answer["placement_id"]

    def report(event: str, **extra: Any) -> Any:
        return target.post(REPORT, json={"placement_id": pid, "event": event, **extra})

    assert other.post(REPORT, json={"placement_id": pid, "event": "alive"}).status_code == 404
    assert report("alive").json() == {"state": "placed", "go": False}
    assert report("accepted").json() == {"state": "accepted", "go": False}
    assert report("accepted").json() == {"state": "accepted", "go": False}
    assert report("ended").status_code == 400  # no outcome, and not running
    assert report("started").status_code == 400  # no token
    assert report("started", token="c" * 32).json() == {"state": "running", "go": True}
    assert report("refused", reason="late").status_code == 400  # a started run is never refused
    assert report("ended", outcome="passed").json() == {"state": "ended", "go": False}
    assert report("alive").json() == {"state": "ended", "go": False}
    cancel = {"placement_id": pid, "reason": "operation_ended"}
    assert scene.fleet.client(scene.short).post(CANCEL, json=cancel).json() == {"state": "ended"}
    assert attempts(scene, session) == [(answer["device_id"], "ended", None)]


def test_an_attempt_of_an_operation_started_under_another_attempt_never_starts(scene: Moves) -> None:
    """Defence in depth of the one authorization per operation: should a second attempt of an operation that started
    under another one ever exist, its start is answered `go: false` and the attempt ends `cancelled` (`duplicate`)."""
    _, session = scene.task(state="working")
    op = operation(scene, session)
    answer = poll(scene, session, op).json()
    target = scene.fleet.client(_target_of(scene, answer))
    pid = answer["placement_id"]
    target.post(REPORT, json={"placement_id": pid, "event": "accepted"})
    target.post(REPORT, json={"placement_id": pid, "event": "started", "token": "d" * 32})
    scene.desk.execute("UPDATE hub.run_placement SET state = 'lost', ended_at = %s WHERE id = %s", scene.now(), pid)
    second = new_id()
    scene.desk.execute(
        "INSERT INTO hub.run_placement SELECT (jsonb_populate_record(NULL::hub.run_placement, to_jsonb(p)"
        " || jsonb_build_object('id', %s::text, 'state', 'accepted', 'started_at', NULL, 'start_token', NULL,"
        " 'ended_at', NULL, 'reason', NULL, 'created_at', %s::text))).* FROM hub.run_placement p WHERE p.id = %s",
        second,
        (scene.now() + timedelta(seconds=1)).isoformat(),
        pid,
    )
    started = {"placement_id": second, "event": "started", "token": "e" * 32}
    assert target.post(REPORT, json=started).json() == {"state": "cancelled", "go": False}
    assert scene.desk.rows("SELECT state, reason FROM hub.run_placement WHERE id = %s", second) == [
        ("cancelled", "duplicate")
    ]


def test_the_stores_own_checks_refuse_what_no_route_sends(scene: Moves) -> None:
    """The store checks its inputs itself (the routes' models already do): an unknown event, an unknown cancel reason;
    and a live attempt whose lease ran out while running ends `lost` and closes its ticket (never placed again)."""
    _, session = scene.task(state="working")
    op = operation(scene, session)
    answer = poll(scene, session, op).json()
    target = _target_of(scene, answer)
    pid = answer["placement_id"]
    client = scene.fleet.client(target)
    client.post(REPORT, json={"placement_id": pid, "event": "accepted"})
    client.post(REPORT, json={"placement_id": pid, "event": "started", "token": "f" * 32})
    with scene.desk.hub.pool.connection() as connection, connection.transaction():
        with pytest.raises(HubError, match="request_invalid"):
            store.report(connection, UUID(target.id), attempt_id=UUID(pid), event="paused", now=scene.now())
        with pytest.raises(HubError, match="request_invalid"):
            store.cancel(connection, UUID(scene.short.id), attempt_id=UUID(pid), reason="bored", now=scene.now())
        attempt = store.of_target(connection, UUID(target.id), UUID(pid))
        later = scene.now() + store.ATTEMPT_LEASE + timedelta(seconds=1)
        assert store.settle(connection, attempt, later) is None
    assert attempts(scene, session) == [(answer["device_id"], "lost", store.REASON_LOST)]
    assert scene.desk.rows(
        "SELECT closed_at IS NOT NULL, target FROM hub.work_start WHERE seq = %s", attempt.work_start
    ) == [(True, None)]
