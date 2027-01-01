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

from agent_hub import signals, vm_size
from agent_hub.capacity import disk, starts
from agent_hub.crypto.encoding import format_time
from agent_hub.errors import HubError
from agent_hub.runplace import store
from agent_hub.scheduler import diskroom
from tests.platform.hub.capacity.test_moves import ROOM, Moves
from tests.platform.hub.capacity.test_work_start import PATH, judged
from tests.platform.hub.capacity.test_work_start_disk import rollout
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


def run(
    session: str, op: str, ticket: int = 1, *, cpus: int = 1, action: str = "poll", declared: Any = None
) -> dict[str, Any]:
    return {
        "session_id": session,
        "ticket": f"{ticket:016x}",
        "cpus": cpus,
        "kind": "run",
        "action": action,
        "operation_id": op,
        "declared": declared,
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


def measured(scene: Moves, device: Actor, free_gib: int) -> None:
    """`device` reports its measured disk (#1855): `free_gib` free above the reserve in the container, measured
    30 s ago - what the hub granted there since counts against it (`diskroom.RESERVED_SQL`)."""
    free = diskroom.reserve_mib() + free_gib * GIB
    scene.desk.online(device, {**ROOM, disk.CONTAINER_FREE: free, disk.CONTAINER_GROWTH: 0})
    scene.desk.execute(
        "UPDATE hub.device SET updated_at = %s WHERE id = %s", scene.now() - timedelta(seconds=30), device.id
    )


def reserved_on(scene: Moves, device: Actor) -> disk.Reserved:
    with scene.desk.hub.pool.connection() as connection:
        return disk.reservations(connection, [device.id], scene.now())[device.id]


def test_a_target_whose_measured_disk_the_hub_promised_since_takes_no_run(scene: Moves) -> None:
    """#1855 for placed runs: `B` is less occupied and its last measurement holds the run's disk, but the hub granted
    a work VM there since that measurement; the run is judged with that reservation and goes to `A` (before: judged on
    the stale figures alone, `B` took it and its own check refused it)."""
    _, session = scene.task(state="working")
    _, other = scene.task(state="working")  # before the figures: a new task brings the devices online with `ROOM`
    busy(scene, scene.short)
    need = disk.need_mib(1, "M6") // GIB
    measured(scene, scene.short, 500)
    measured(scene, scene.room, need + 5)
    scene.desk.execute(
        "INSERT INTO hub.work_start (session_id, ticket, caller, kind, cpus, memory_mib, disk_mib, created_at,"
        " expires_at, retry_at, closed_at, granted_at) VALUES (%s, %s, %s, 'work', 1, 2048, %s, %s, %s, %s, %s, %s)",
        other,
        f"{99:016x}",
        scene.room.id,
        30 * GIB,
        scene.now(),
        scene.now(),
        scene.now(),
        scene.now(),
        scene.now() - timedelta(seconds=5),
    )
    answer = poll(scene, session, operation(scene, session)).json()
    assert (answer["state"], answer["device_id"]) == ("placed", scene.short.id)


def test_a_placed_run_reserves_the_disk_its_clone_takes(scene: Moves) -> None:
    """#1901 for placed runs (Review 2 of #1776 at f6a04ea): a clone never has less disk than the target's work image
    clone base, so the attempt records that larger disk, as a grant does, and is charged with what a VM of it takes
    at its start - two runs in one measurement interval are never admitted on disk only one of them gets."""
    _, session = scene.task(state="working")
    busy(scene, scene.short)
    measured(scene, scene.short, 500)
    base = 200 * GIB
    scene.desk.online(scene.room, {**ROOM, disk.CONTAINER_FREE: 500 * GIB, disk.CONTAINER_GROWTH: 0, disk.BASE: base})
    scene.desk.execute(
        "UPDATE hub.device SET updated_at = %s WHERE id = %s", scene.now() - timedelta(seconds=30), scene.room.id
    )
    assert disk.need_mib(1, "M6") < base
    answer = poll(scene, session, operation(scene, session)).json()
    assert answer["device_id"] == scene.room.id
    assert scene.desk.rows("SELECT disk_mib FROM hub.run_placement WHERE session_id = %s", session) == [(base,)]
    assert reserved_on(scene, scene.room).work_mib == diskroom.START_MIB


def test_a_placed_run_reserves_its_disk_on_its_target_while_it_lives(scene: Moves) -> None:
    """The attempt's disk counts on its target - never on the source, the caller of its ticket - until the target
    measures it, and no longer once the attempt ended (its VM is gone)."""
    _, session = scene.task(state="working")
    busy(scene, scene.short)
    measured(scene, scene.short, 500)
    measured(scene, scene.room, 500)
    answer = poll(scene, session, operation(scene, session)).json()
    assert answer["device_id"] == scene.room.id
    ((mib,),) = scene.desk.rows("SELECT disk_mib FROM hub.run_placement WHERE session_id = %s", session)
    assert reserved_on(scene, scene.room).work_mib == mib
    assert reserved_on(scene, scene.short).work_mib == 0
    refused = scene.fleet.client(scene.room).post(
        REPORT, json={"placement_id": answer["placement_id"], "event": "refused", "reason": "disk"}
    )
    assert refused.json()["state"] == "refused"
    assert reserved_on(scene, scene.room).work_mib == 0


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
    """Both devices refuse: the ticket waits `refused` - held back for a while, no ineligibility the backstop would
    bound - and after the hold both are judged again (no lasting bar)."""
    _, session = scene.task(state="working")
    op = operation(scene, session)
    for _ in range(2):
        answer = poll(scene, session, op).json()
        target = scene.short if answer["device_id"] == scene.short.id else scene.room
        refused = scene.fleet.client(target).post(
            REPORT, json={"placement_id": answer["placement_id"], "event": "refused", "reason": "disk"}
        )
        assert refused.json() == {"state": "refused", "go": False}
    assert poll(scene, session, op).json() == {"state": "unplaced", "reason": "refused"}
    scene.desk.hub.clock.advance(int(store.REFUSAL_HOLD.total_seconds()) + 1)
    for device in (scene.short, scene.room):
        scene.desk.online(device, ROOMY)
    assert poll(scene, session, op).json()["state"] == "placed"


def test_a_refusal_never_makes_a_run_impossible_beside_a_device_that_can_never_hold_it(scene: Moves) -> None:
    """Review 2 of #1776: `A` can never hold an 8-core run's disk (its largest VM is 60 GiB), `B` can. `B` refuses the
    attempt: while `B` is held back the ticket waits `refused` - never `impossible`, since `B` is judged again after the
    hold - and it is placed on `B` once the hold is over."""
    _, session = scene.task(state="working")
    scene.desk.online(scene.short, FULL)
    assert disk.need_mib(8, "M6") > FULL[disk.MAX]
    op = operation(scene, session)
    answer = poll(scene, session, op, cpus=8).json()
    assert (answer["state"], answer["device_id"]) == ("placed", scene.room.id)
    refused = scene.fleet.client(scene.room).post(
        REPORT, json={"placement_id": answer["placement_id"], "event": "refused", "reason": "lifetime"}
    )
    assert refused.json() == {"state": "refused", "go": False}
    scene.desk.hub.clock.advance(4)
    assert poll(scene, session, op, cpus=8).json() == {"state": "unplaced", "reason": "refused"}
    scene.desk.hub.clock.advance(int(store.REFUSAL_HOLD.total_seconds()) + 1)
    scene.desk.online(scene.short, FULL)
    scene.desk.online(scene.room, ROOMY)
    again = poll(scene, session, op, cpus=8).json()
    assert (again["state"], again["device_id"]) == ("placed", scene.room.id)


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


def test_the_bookings_of_many_devices_equal_those_of_each_device(scene: Moves) -> None:
    """`room.booked_many` (one round of statements for every target of a placed run) gives exactly `room.booked_mib` of
    each device, whose statements stay those of develop for every other caller."""
    from agent_hub.capacity import room  # noqa: PLC0415

    _, session = scene.task(state="working")
    booked = [scene.device(ROOMY) for _ in range(3)]
    placed(scene, *booked)
    for index, device in enumerate(booked[:2]):
        _task, mover = scene.desk.started()
        scene.desk.execute(
            "UPDATE hub.session SET release_target = %s, release_requested_at = %s, release_need_mib = %s,"
            " release_cut = false WHERE id = %s",
            device.id,
            scene.now(),
            20000 * (index + 1),
            mover,
        )
    poll(scene, session, operation(scene, session))  # an open grant on one of the devices as well
    devices = [device.id for device in (*booked, scene.short, scene.room)]
    with scene.desk.hub.pool.connection() as connection:
        many = room.booked_many(connection, devices, scene.now())
        each = {device: room.booked_mib(connection, device, scene.now()) for device in devices}
    assert many == each
    assert sum(many.values()) > 0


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
    # the hub's time the result stays open (`RESULT_KEEP` after the end): the target keeps its copy that long, and a
    # later report of the ended attempt answers the same time
    kept = {"state": "ended", "go": False, "keep_until": format_time(scene.now() + store.RESULT_KEEP)}
    assert report("ended", outcome="passed").json() == kept
    assert report("alive").json() == kept
    cancel = {"placement_id": pid, "reason": "operation_ended"}
    assert scene.fleet.client(scene.short).post(CANCEL, json=cancel).json() == {"state": "ended"}
    assert attempts(scene, session) == [(answer["device_id"], "ended", None)]


def test_the_begin_and_every_end_of_a_run_are_announced_with_its_session(
    scene: Moves, monkeypatch: pytest.MonkeyPatch
) -> None:
    """`run.moved` (ADR-4783), after the commit: the record of the task follows its test from the first poll, which
    opens the ticket, over the start to the end. A report that only renews and a poll of a living attempt announce
    nothing."""
    told: list[tuple[str, str]] = []
    emit = signals.emit

    def heard(name: str, **ids: Any) -> int:
        if name == store.MOVED:
            session = str(ids["session_id"])
            assert scene.desk.rows("SELECT 1 FROM hub.work_start WHERE session_id = %s", session) == [(1,)]
            found = attempts(scene, session)
            told.append((session, found[-1][1] if found else "queued"))
        return emit(name, **ids)

    monkeypatch.setattr(signals, "emit", heard)
    _, session = scene.task(state="working")
    op = operation(scene, session)
    answer = poll(scene, session, op).json()
    target = scene.fleet.client(_target_of(scene, answer))
    pid = answer["placement_id"]
    target.post(REPORT, json={"placement_id": pid, "event": "accepted"})
    target.post(REPORT, json={"placement_id": pid, "event": "alive"})
    poll(scene, session, op)
    assert told == [(session, "queued")]
    told.clear()
    target.post(REPORT, json={"placement_id": pid, "event": "started", "token": "c" * 32})
    assert told == [(session, "running")]
    target.post(REPORT, json={"placement_id": pid, "event": "ended", "outcome": "passed"})
    assert told[1:] == [(session, "ended")]
    poll(scene, session, op)  # the source learns it: the record is looked at once more
    assert told[2:] == [(session, "ended")]
    _, other = scene.task(state="working")
    second = poll(scene, other, operation(scene, other)).json()
    cancel = {"placement_id": second["placement_id"], "reason": "operation_ended"}
    assert scene.fleet.client(scene.short).post(CANCEL, json=cancel).json() == {"state": "cancelled"}
    assert told[3:] == [(other, "queued"), (other, "cancelled")]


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
        " || jsonb_build_object('id', %s::text, 'state', 'accepted', 'started_at', NULL, 'start_nonce', NULL,"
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


def test_the_declaration_decides_the_class_a_run_may_go_to(scene: Moves) -> None:
    """The run's resource declaration goes to the hub, and only a device whose class's table holds it may
    take the run: a 12-core run that declares 180 GiB of disk fits only the M6 table and is placed on the M6 device;
    a 16-core run that declares 240 GiB fits only the M5 table - no device of that class is a candidate here, so it
    waits `ineligible` instead of running on a device whose VM would not match; a declaration no table holds is
    refused. (The tables of both classes give a 1-core VM the same disk since develop's change of the M5 table.)"""
    placed(scene, scene.room, vm_class="M6")
    placed(scene, scene.short, vm_class="M6")
    assert vm_size.disk_gib(12, "M6") == 180
    assert 12 not in vm_size.CLASSES["M5"].cpus
    assert vm_size.disk_gib(16, "M5") == 240
    assert 16 not in vm_size.CLASSES["M6"].cpus
    _, session = scene.task(state="working")
    client = scene.fleet.client(scene.short)
    m6 = client.post(PATH, json=run(session, operation(scene, session), cpus=12, declared=_sized(12, 180))).json()
    assert m6["state"] == "placed", m6
    m5 = client.post(PATH, json=run(session, operation(scene, session), 2, cpus=16, declared=_sized(16, 240))).json()
    assert m5 == {"state": "unplaced", "reason": starts.INELIGIBLE}
    assert client.post(PATH, json=run(session, operation(scene, session), 3, declared=_disk(99))).status_code == 400


def _sized(cpus: int, gib: int) -> dict[str, Any]:
    return {"cpus": cpus, "memory_mib": None, "disk_gib": gib}


def _disk(gib: int) -> dict[str, Any]:
    return {"cpus": 1, "memory_mib": None, "disk_gib": gib}


def test_after_its_attempts_the_hub_tries_a_run_no_more(scene: Moves, monkeypatch: pytest.MonkeyPatch) -> None:
    """The hub, not a device, decides how often a run is tried (rule E-76): after `RUN_ATTEMPTS` attempts that ended
    before their start the ticket ends `impossible` (`wait`) with a message that says so."""
    monkeypatch.setattr(store, "RUN_ATTEMPTS", 2)
    _, session = scene.task(state="working")
    op = operation(scene, session)
    for _ in range(2):
        answer = poll(scene, session, op).json()
        target = scene.fleet.client(scene.short if answer["device_id"] == scene.short.id else scene.room)
        target.post(REPORT, json={"placement_id": answer["placement_id"], "event": "refused", "reason": "full"})
        scene.desk.hub.clock.advance(int(store.REFUSAL_HOLD.total_seconds()) + int(starts.RETRY.total_seconds()) + 2)
        for device in (scene.short, scene.room):
            scene.desk.online(device, ROOMY)
    ended = poll(scene, session, op).json()
    assert (ended["state"], ended["reason"]) == ("impossible", "wait")
    assert "could not be started on 2 devices" in ended["message"]
    assert [row[1] for row in attempts(scene, session)] == ["refused", "refused"]


def test_an_attempt_whose_workspace_does_not_arrive_in_its_window_is_placed_again(
    scene: Moves, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The target accepted and renews its lease, but the workspace never arrives: after `TRANSFER_WINDOW` the hub ends
    the attempt `lost` (`transfer_timeout`) and places the run again - the device decides no such wait itself."""
    monkeypatch.setattr(store, "TRANSFER_WINDOW", timedelta(seconds=30))
    _, session = scene.task(state="working")
    op = operation(scene, session)
    first = poll(scene, session, op).json()
    target = scene.fleet.client(scene.short if first["device_id"] == scene.short.id else scene.room)
    target.post(REPORT, json={"placement_id": first["placement_id"], "event": "accepted"})
    scene.desk.hub.clock.advance(31)
    target.post(REPORT, json={"placement_id": first["placement_id"], "event": "alive"})
    scene.desk.hub.clock.advance(int(starts.RETRY.total_seconds()) + 1)
    for device in (scene.short, scene.room):
        scene.desk.online(device, ROOMY)
    again = poll(scene, session, op).json()
    assert again["state"] == "placed"
    assert again["placement_id"] != first["placement_id"]
    assert attempts(scene, session)[0][1:] == ("lost", store.REASON_TRANSFER)


def test_an_accepted_of_a_running_attempt_never_renews_its_lease(scene: Moves) -> None:
    """A target that restarted may report `accepted` for an attempt that runs: the hub answers `running`
    without renewing the lease, so the lease ends the attempt `lost` and the run never starts twice."""
    _, session = scene.task(state="working")
    op = operation(scene, session)
    answer = poll(scene, session, op).json()
    target = scene.fleet.client(scene.short if answer["device_id"] == scene.short.id else scene.room)
    pid = answer["placement_id"]
    target.post(REPORT, json={"placement_id": pid, "event": "accepted"})
    target.post(REPORT, json={"placement_id": pid, "event": "started", "token": "b" * 32})
    (before,) = scene.desk.rows("SELECT expires_at FROM hub.run_placement WHERE id = %s", pid)
    scene.desk.hub.clock.advance(30)
    assert target.post(REPORT, json={"placement_id": pid, "event": "accepted"}).json() == {
        "state": "running",
        "go": False,
    }
    assert scene.desk.rows("SELECT expires_at FROM hub.run_placement WHERE id = %s", pid) == [before]
    scene.desk.hub.clock.advance(int(store.ATTEMPT_LEASE.total_seconds()))
    lost = poll(scene, session, op).json()
    assert (lost["placement_state"], lost["reason"]) == ("lost", store.REASON_LOST)


def test_a_result_older_than_the_hub_keeps_it_is_answered_expired(scene: Moves) -> None:
    """The hub decides when a result is lost (rule E-76): an ended attempt's poll names `result_expired` once its end
    lies `RESULT_KEEP` back, and the source ends the run `result_lost`."""
    _, session = scene.task(state="working")
    op = operation(scene, session)
    answer = poll(scene, session, op).json()
    target = scene.fleet.client(scene.short if answer["device_id"] == scene.short.id else scene.room)
    pid = answer["placement_id"]
    target.post(REPORT, json={"placement_id": pid, "event": "accepted"})
    target.post(REPORT, json={"placement_id": pid, "event": "started", "token": "c" * 32})
    target.post(REPORT, json={"placement_id": pid, "event": "ended", "outcome": "passed"})
    fresh = poll(scene, session, op).json()
    assert (fresh["placement_state"], fresh["reason"]) == ("ended", None)
    scene.desk.hub.clock.advance(int(store.RESULT_KEEP.total_seconds()) + 1)
    old = poll(scene, session, op).json()
    assert (old["placement_state"], old["reason"]) == ("ended", store.REASON_EXPIRED)


@pytest.mark.parametrize("own_org", [True, False])
def test_an_own_device_of_the_tasks_organization_takes_part_like_a_platform_device(scene: Moves, own_org: bool) -> None:
    """An own device of the task's organization takes placed runs by the same path (its keys are in the organization's
    verified log): the run goes to it when it is the least loaded; an own device of another organization
    never takes one."""
    task, session = scene.task(state="working")
    ((org,),) = scene.desk.rows("SELECT org_id::text FROM hub.task WHERE id = %s", task)
    owner = org if own_org else new_id()
    scene.desk.execute("UPDATE hub.device SET kind = 'org', owner_org = %s WHERE id = %s", owner, scene.room.id)
    busy(scene, scene.short, 3)
    answer = poll(scene, session, operation(scene, session)).json()
    assert answer["device_id"] == (scene.room.id if own_org else scene.short.id)


def test_the_transfer_window_ends_an_attempt_also_when_only_its_target_reports(
    scene: Moves, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A source that went silent no longer polls: the target's own report meets the transfer window, the hub ends the
    attempt `lost` (`transfer_timeout`) and the target stops - no device's bound decides it."""
    monkeypatch.setattr(store, "TRANSFER_WINDOW", timedelta(seconds=30))
    _, session = scene.task(state="working")
    answer = poll(scene, session, operation(scene, session)).json()
    target = scene.fleet.client(scene.short if answer["device_id"] == scene.short.id else scene.room)
    pid = answer["placement_id"]
    assert target.post(REPORT, json={"placement_id": pid, "event": "accepted"}).json()["state"] == "accepted"
    scene.desk.hub.clock.advance(20)
    assert target.post(REPORT, json={"placement_id": pid, "event": "alive"}).json()["state"] == "accepted"
    scene.desk.hub.clock.advance(11)
    assert target.post(REPORT, json={"placement_id": pid, "event": "alive"}).json() == {"state": "lost", "go": False}
    assert attempts(scene, session)[0][1:] == ("lost", store.REASON_TRANSFER)


@pytest.mark.parametrize("away", ["restarted", "unreachable"])
def test_no_lease_lapses_within_one_lease_after_the_hub_was_away(
    scene: Moves, monkeypatch: pytest.MonkeyPatch, away: str
) -> None:
    """The hub was away longer than a lease while a run ran - restarted, or only unreachable while it kept running (its
    ingress down): once requests of placed runs reach it again it waits one whole lease before
    it judges a target silent, so the target's next report keeps the run; past that grace a silent target's attempt ends
    `lost` as before."""
    import time  # noqa: PLC0415

    _, session = scene.task(state="working")
    op = operation(scene, session)
    answer = poll(scene, session, op).json()
    target = scene.fleet.client(scene.short if answer["device_id"] == scene.short.id else scene.room)
    pid = answer["placement_id"]
    target.post(REPORT, json={"placement_id": pid, "event": "accepted"})
    target.post(REPORT, json={"placement_id": pid, "event": "started", "token": "d" * 32})
    assert store.SERVING_SINCE is not None  # set by the first request of placed runs, not by the app's start
    scene.desk.hub.clock.advance(int(store.ATTEMPT_LEASE.total_seconds()) + 120)  # the hub was away for this long
    if away == "restarted":
        store.started()  # a new app of the hub
    else:  # no request reached the running hub for longer than the gap
        monkeypatch.setattr(store, "_SERVED_AT", time.monotonic() - store.SERVING_GAP - 1)
    assert poll(scene, session, op).json()["placement_state"] == "running"
    assert target.post(REPORT, json={"placement_id": pid, "event": "alive"}).json() == {"state": "running", "go": False}
    scene.desk.hub.clock.advance(int(store.ATTEMPT_LEASE.total_seconds()) + 1)
    lost = poll(scene, session, op).json()
    assert (lost["placement_state"], lost["reason"]) == ("lost", store.REASON_LOST)


def test_a_new_hub_app_has_served_no_placed_run_yet(scene: Moves) -> None:
    """The grace counts from the first request of placed runs the app serves, not from the app's creation, so a slow
    start (the platform log, the jobs) never uses it up."""
    assert store.SERVING_SINCE is None  # the start of the scene's hub app reset it (`agent_hub.app.create_app`)
    _, session = scene.task(state="working")
    scene.desk.hub.clock.advance(300)
    poll(scene, session, operation(scene, session))
    assert scene.desk.hub.clock() == store.SERVING_SINCE


def test_a_running_placed_run_counts_on_the_device_it_runs_on(scene: Moves) -> None:
    """Once started, a placed run's ticket closes; the run still occupies its target, so the next
    placement does not herd onto that device."""
    from agent_hub.scheduler import occupancy  # noqa: PLC0415

    _, session = scene.task(state="working")
    answer = poll(scene, session, operation(scene, session)).json()
    target_actor = scene.short if answer["device_id"] == scene.short.id else scene.room
    target = scene.fleet.client(target_actor)
    pid = answer["placement_id"]
    target.post(REPORT, json={"placement_id": pid, "event": "accepted"})
    target.post(REPORT, json={"placement_id": pid, "event": "started", "token": "e" * 32})

    def counted(lease: str) -> int:
        # the occupancy reads the database's own time, as for an open grant: the lease is set on that clock here
        scene.desk.execute(
            f"UPDATE hub.run_placement SET expires_at = transaction_timestamp() {lease} WHERE id = %s", pid
        )
        with scene.desk.hub.pool.connection() as connection:
            return occupancy.counts(connection, [target_actor.id], locked=False).get(target_actor.id, 0)

    # the ticket closed at the start: the running attempt alone counts the run on its target, while its lease lives
    assert counted("+ interval '1 minute'") == 1
    # an attempt nobody reports on any more (its source gone, its target restarted) counts no longer
    assert counted("- interval '1 second'") == 0
    assert counted("+ interval '1 minute'") == 1
    target.post(REPORT, json={"placement_id": pid, "event": "ended", "outcome": "passed"})
    assert counted("+ interval '1 minute'") == 0


def test_an_accepted_run_frees_its_target_s_one_start_while_the_workspace_streams(scene: Moves) -> None:
    """Review 2 of #1776: until the target accepts the attempt the ticket's grant holds the target's one start at a
    time and books its RAM; with `accepted` the target holds the VM, so the grant goes back. The target's own work and
    CI VMs and other placed runs start there while the workspace streams (up to `TRANSFER_WINDOW`), and the run still
    counts on the target by its attempt, as long as its lease lives."""
    from agent_hub.capacity import room  # noqa: PLC0415
    from agent_hub.scheduler import occupancy  # noqa: PLC0415

    _, session = scene.task(state="working")
    answer = poll(scene, session, operation(scene, session)).json()
    target_actor = _target_of(scene, answer)
    device = target_actor.id
    pid = answer["placement_id"]

    def offered() -> bool:
        with scene.desk.hub.pool.connection() as connection:
            return device in starts._offering(connection, [device], 1, scene.now())

    def booked() -> int:
        with scene.desk.hub.pool.connection() as connection:
            return room.booked_mib(connection, device, scene.now())

    def counted() -> int:
        with scene.desk.hub.pool.connection() as connection:
            return occupancy.counts(connection, [device], locked=False).get(device, 0)

    before = counted()
    assert not offered()  # placed: the grant holds the target's one start
    assert booked() > 0
    accepted = scene.fleet.client(target_actor).post(REPORT, json={"placement_id": pid, "event": "accepted"})
    assert accepted.json() == {"state": "accepted", "go": False}
    assert offered()  # accepted: the target's own starts are granted again while the workspace streams
    assert booked() == 0  # the VM is there and reported; nothing booked beside it
    assert counted() == before  # the attempt counts the run instead of the grant
    assert scene.desk.rows("SELECT target, closed_at FROM hub.work_start WHERE session_id = %s", session) == [
        (None, None)
    ]  # the ticket stays open, its source keeps asking
    assert poll(scene, session, operation_of(scene, pid)).json()["placement_state"] == "accepted"
    # the open ticket without a grant is no waiting start of its source (the fleet's `work_starts`) and holds no turn
    # of the source's later tickets (Review 1 of #1776 at 82fd19a)
    with scene.desk.hub.pool.connection() as connection:
        now = scene.now()
        assert starts.waiting(connection, [scene.short.id], now) == {}
        later = 2**62
        ahead = connection.execute(
            starts.AHEAD, (later, scene.short.id, now, now - starts.RETRY, now + starts.RETRY, starts.DISK)
        ).fetchone()
        assert ahead is None


def operation_of(scene: Moves, pid: str) -> str:
    ((found,),) = scene.desk.rows("SELECT operation_id::text FROM hub.run_placement WHERE id = %s", pid)
    return str(found)


@pytest.mark.parametrize(("beats", "judged"), [(True, True), (False, False)])
def test_heartbeats_keep_the_hub_serving_while_a_source_waits_in_its_stream(beats: bool, judged: bool) -> None:
    """A source that waits in its stream (pairing, `S`, credit) does not poll for up to two minutes, but its socket's
    heartbeats come every 15 s: the hub stays serving and judges a dead target after one lease.
    Without any sign of a device for longer than `SERVING_GAP` the hub counts itself away and waits one lease more."""
    import time  # noqa: PLC0415
    from datetime import UTC, datetime  # noqa: PLC0415

    store.started()
    begun, base = datetime(2026, 12, 19, 15, 0, tzinfo=UTC), time.monotonic() - 120
    for second in range(0, 121, 15) if beats else (0,):
        store.served(begun + timedelta(seconds=second), tick=base + second)
    now = begun + timedelta(seconds=120)
    assert store.lapsed(begun + store.ATTEMPT_LEASE, now) is judged
    store.started()


@pytest.mark.parametrize("state", ["suspended", "vm_assigning", "agent_starting"])
def test_a_suspended_or_resuming_session_keeps_its_placed_run(scene: Moves, state: str) -> None:
    """A session the runner suspends for being idle (or that resumes into a new sandbox) while its test run executes
    keeps the run, as a run on its own device went on before: the target's reports go on, the
    source's poll is answered, and the result is kept; only a session that ends (`store.SESSION_ENDED`) ends it."""
    _, session = scene.task(state="working")
    op = operation(scene, session)
    answer = poll(scene, session, op).json()
    target = scene.fleet.client(_target_of(scene, answer))
    pid = answer["placement_id"]
    target.post(REPORT, json={"placement_id": pid, "event": "accepted"})
    assert target.post(REPORT, json={"placement_id": pid, "event": "started", "token": "c" * 32}).json()["go"]
    scene.desk.execute("UPDATE hub.session SET state = %s WHERE id = %s", state, session)
    assert target.post(REPORT, json={"placement_id": pid, "event": "alive"}).json() == {"state": "running", "go": False}
    assert poll(scene, session, op).json()["placement_state"] == "running"
    ended = target.post(REPORT, json={"placement_id": pid, "event": "ended", "outcome": "passed"}).json()
    assert (ended["state"], "keep_until" in ended) == ("ended", True)
    assert attempts(scene, session) == [(answer["device_id"], "ended", None)]


def test_attempts_ended_because_the_source_was_gone_count_toward_the_attempts(
    scene: Moves, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A source whose asks keep failing loses attempt after attempt (`source_gone`); each counts as an attempt that
    ended before its start, so after `RUN_ATTEMPTS` the hub ends the ticket `impossible` instead of placing and
    streaming the run again without end."""
    monkeypatch.setattr(store, "RUN_ATTEMPTS", 2)
    _, session = scene.task(state="working")
    op = operation(scene, session)
    scene.desk.hub.clock.advance(1)
    for _ in range(2):
        for device in (scene.short, scene.room):
            scene.desk.online(device, ROOMY)
        answer = poll(scene, session, op).json()
        assert answer["state"] == "placed", answer
        target = scene.fleet.client(_target_of(scene, answer))
        pid = answer["placement_id"]
        target.post(REPORT, json={"placement_id": pid, "event": "accepted"})
        scene.desk.hub.clock.advance(int(store.ATTEMPT_LEASE.total_seconds()) + 1)  # past the hub's grace
        target.post(REPORT, json={"placement_id": pid, "event": "alive"})
        scene.desk.execute(  # the source stopped asking: its grant lapsed
            "UPDATE hub.work_start SET expires_at = %s WHERE seq = (SELECT work_start FROM hub.run_placement"
            " WHERE id = %s)",
            scene.now() - timedelta(seconds=1),
            pid,
        )
        assert target.post(REPORT, json={"placement_id": pid, "event": "alive"}).json()["state"] == "cancelled"
        scene.desk.hub.clock.advance(int(starts.RETRY.total_seconds()) + 1)
    for device in (scene.short, scene.room):
        scene.desk.online(device, ROOMY)
    ended = poll(scene, session, op).json()
    assert (ended["state"], ended["reason"]) == ("impossible", "wait")
    assert [row[1:] for row in attempts(scene, session)] == [("cancelled", store.SOURCE_GONE)] * 2


def test_the_grant_of_a_live_attempt_lives_one_attempt_lease(scene: Moves) -> None:
    """The source's grant of a live attempt is renewed for one attempt lease by every ask, the time a target has: one
    slow request of the source neither frees the target's booking nor makes it gone."""
    _, session = scene.task(state="working")
    op = operation(scene, session)
    answer = poll(scene, session, op).json()
    grant = "SELECT w.expires_at FROM hub.work_start w JOIN hub.run_placement p ON p.work_start = w.seq WHERE p.id = %s"
    assert scene.desk.rows(grant, answer["placement_id"]) == [(scene.now() + store.ATTEMPT_LEASE,)]
    scene.desk.hub.clock.advance(10)
    poll(scene, session, op)
    assert scene.desk.rows(grant, answer["placement_id"]) == [(scene.now() + store.ATTEMPT_LEASE,)]


def test_the_backstop_counts_a_wait_from_the_end_of_the_last_attempt(scene: Moves) -> None:
    """An attempt that took longer than the backstop and then ended before its start leaves the ticket a whole backstop
    to be placed again, as the source's own queue bound does: the hub ends it `impossible` only a
    backstop after that attempt's end."""
    _, session = scene.task(state="working")
    op = operation(scene, session)
    answer = poll(scene, session, op).json()
    target = scene.fleet.client(_target_of(scene, answer))
    pid = answer["placement_id"]
    target.post(REPORT, json={"placement_id": pid, "event": "accepted"})
    for _ in range(int(starts.BACKSTOP.total_seconds()) // 20 + 1):  # longer than the backstop, kept alive
        scene.desk.hub.clock.advance(20)
        poll(scene, session, op)
        target.post(REPORT, json={"placement_id": pid, "event": "alive"})
    target.post(REPORT, json={"placement_id": pid, "event": "refused", "reason": "full"})
    scene.desk.execute("UPDATE hub.device SET features = array_remove(features, 'run.placed')")
    scene.desk.hub.clock.advance(int(starts.RETRY.total_seconds()) + 1)
    assert poll(scene, session, op).json() == {"state": "unplaced", "reason": starts.INELIGIBLE}
    scene.desk.hub.clock.advance(int(starts.BACKSTOP.total_seconds()))
    assert poll(scene, session, op).json()["state"] == "impossible"


def test_a_run_no_device_takes_during_a_rollout_is_not_ended_and_says_so(scene: Moves) -> None:
    """PR 3021: the wait for a target counts from the end of the rollout that holds the source's device closed."""
    _, session = scene.task(state="working")
    op = operation(scene, session)
    scene.desk.execute("UPDATE hub.device SET features = array_remove(features, 'run.placed')")
    rollout(scene, scene.short)
    waiting = {"state": "unplaced", "reason": starts.INELIGIBLE}
    for _ in range(3):
        assert poll(scene, session, op).json() == {**waiting, "rollout": True}
        scene.desk.hub.clock.advance(int(starts.BACKSTOP.total_seconds()) + 1)
    rollout(scene, scene.short, closed=False)
    scene.desk.hub.clock.advance(-2)  # just below the backstop since the last judgement of the rollout
    assert poll(scene, session, op).json() == waiting
    scene.desk.hub.clock.advance(4)
    ended = poll(scene, session, op).json()
    assert (ended["state"], ended["reason"]) == ("impossible", "wait")


@pytest.mark.parametrize("asking", [True, False])
def test_a_source_that_stops_asking_before_the_start_loses_the_attempt_on_the_targets_report(
    scene: Moves, asking: bool
) -> None:
    """The source renews its ticket with every ask, also while it streams the workspace; the target's lease alone keeps
    no attempt. Once the ticket's grant lapsed (past the hub's grace, `lapsed`), the target's next
    report ends the attempt `cancelled` (`source_gone`) and the target stops; nothing ran, so the ticket stays open and
    a source that asks again is placed anew. A source that keeps asking keeps its attempt."""
    _, session = scene.task(state="working")
    op = operation(scene, session)
    answer = poll(scene, session, op).json()
    target = scene.fleet.client(_target_of(scene, answer))
    pid = answer["placement_id"]
    assert target.post(REPORT, json={"placement_id": pid, "event": "accepted"}).json()["state"] == "accepted"
    for _ in range(4):  # 100 s: past the grant of a live attempt and the hub's grace (one attempt lease each, 90 s)
        scene.desk.hub.clock.advance(25)
        if asking:
            assert poll(scene, session, op).json()["placement_state"] == "accepted"
        assert target.post(REPORT, json={"placement_id": pid, "event": "alive"}).json()["state"] in (
            "accepted",
            "cancelled",
        )
    alive = target.post(REPORT, json={"placement_id": pid, "event": "alive"}).json()
    if asking:
        assert alive == {"state": "accepted", "go": False}
        assert attempts(scene, session) == [(answer["device_id"], "accepted", None)]
        return
    assert alive == {"state": "cancelled", "go": False}
    assert attempts(scene, session) == [(answer["device_id"], "cancelled", store.SOURCE_GONE)]
    for device in (scene.short, scene.room):  # their capacity reports of before the 100 s are stale
        scene.desk.online(device, ROOMY)
    again = poll(scene, session, op).json()  # the source comes back: placed anew, the operation never ran
    assert again["state"] == "placed"
    assert again["placement_id"] != pid


@pytest.mark.parametrize(
    ("ended", "started"),
    [(kind, started) for kind in ("session", "task", "operation") for started in (False, True)],
)
def test_the_target_stops_an_attempt_whose_session_task_or_operation_ended(
    scene: Moves, ended: str, started: bool
) -> None:
    """The hub ends a live attempt whose session left its live states, whose task closed or whose operation ended, on
    the target's next report, before and after the start - not a device's word: the attempt ends
    `cancelled`, the ticket closes and the target stops its VM."""
    task, session = scene.task(state="working")
    op = operation(scene, session)
    answer = poll(scene, session, op).json()
    target = scene.fleet.client(_target_of(scene, answer))
    pid = answer["placement_id"]
    target.post(REPORT, json={"placement_id": pid, "event": "accepted"})
    if started:
        assert target.post(REPORT, json={"placement_id": pid, "event": "started", "token": "a" * 32}).json()["go"]
    if ended == "session":
        scene.desk.execute("UPDATE hub.session SET state = 'stopping' WHERE id = %s", session)
    elif ended == "task":
        scene.desk.execute("UPDATE hub.task SET state = 'closed', closed_at = now() WHERE id = %s", task)
    else:
        scene.desk.execute("UPDATE hub.operation SET state = 'succeeded' WHERE id = %s", op)
    reason = {"session": "session_ended", "task": "task_closed", "operation": "operation_ended"}[ended]
    assert target.post(REPORT, json={"placement_id": pid, "event": "alive"}).json() == {
        "state": "cancelled",
        "go": False,
    }
    assert attempts(scene, session) == [(answer["device_id"], "cancelled", reason)]
    assert scene.desk.rows(
        "SELECT w.closed_at IS NOT NULL FROM hub.work_start w JOIN hub.run_placement p ON p.work_start = w.seq"
        " WHERE p.id = %s",
        pid,
    ) == [(True,)]


def test_a_report_that_meets_a_poll_of_its_ticket_waits_for_it_and_never_deadlocks(scene: Moves) -> None:
    """The source's poll locks the ticket and then its live attempt; the target's report (and the source's cancel) lock
    them in the same order, so a report that arrives while a poll holds the ticket waits for it - before it, the report
    held the attempt and waited for the ticket while the poll waited for the attempt."""
    import threading  # noqa: PLC0415

    _, session = scene.task(state="working")
    answer = poll(scene, session, operation(scene, session)).json()
    target = scene.fleet.client(scene.short if answer["device_id"] == scene.short.id else scene.room)
    pid = answer["placement_id"]
    target.post(REPORT, json={"placement_id": pid, "event": "accepted"})
    answers: list[int] = []
    reporter = threading.Thread(
        target=lambda: answers.append(target.post(REPORT, json={"placement_id": pid, "event": "alive"}).status_code)
    )
    with scene.desk.hub.pool.connection() as connection, connection.transaction():
        connection.execute("SET LOCAL lock_timeout = '5s'")
        # as the poll does: the ticket first ...
        connection.execute(
            "SELECT 1 FROM hub.work_start WHERE seq = (SELECT work_start FROM hub.run_placement WHERE id = %s)"
            " FOR UPDATE",
            (pid,),
        )
        reporter.start()
        reporter.join(0.03)  # the report now waits for the ticket (briefly: its statement keeps within the maximum)
        assert answers == []
        # ... then the attempt: free, since the report waits before it takes the attempt
        connection.execute("SELECT 1 FROM hub.run_placement WHERE id = %s FOR UPDATE", (pid,))
    reporter.join(10)
    assert answers == [200]


def _not_placed(scene: Moves) -> None:
    """No device of the scene announces placed runs: every run ticket waits `ineligible`."""
    scene.desk.execute("UPDATE hub.device SET features = array_remove(features, 'run.placed')")


def test_a_work_start_whose_kind_operation_and_declaration_do_not_belong_together_is_invalid(scene: Moves) -> None:
    """`starts.dispatch` checks it itself (the route's contract already refuses it): a work start of kind `work` that
    names an operation or a declaration is no run, and one of kind `run` names its operation."""
    from agent_hub.sessions.effects import Effects  # noqa: PLC0415

    _, session = scene.task(state="working")
    op = operation(scene, session)
    for body in ({**run(session, op), "kind": "work"}, {**run(session, op), "operation_id": None}):
        with (
            scene.desk.hub.pool.connection() as connection,
            connection.transaction(),
            pytest.raises(HubError, match="request_invalid"),
        ):
            starts.dispatch(
                connection, UUID(scene.short.id), starts.Request(**body), scene.now(), 90, effects=Effects()
            )


def test_a_refuse_of_a_run_ticket_the_hub_does_not_know_answers_closed(scene: Moves) -> None:
    """`starts._dispatch_run`: only a poll creates a run ticket; another action of an unknown one answers `closed`, and
    `_unjudged_run` leaves every action but a poll to the judged path."""
    _, session = scene.task(state="working")
    client = scene.fleet.client(scene.short)
    answer = client.post(PATH, json=run(session, operation(scene, session), action="refuse"))
    assert answer.json() == {"state": "closed"}
    assert scene.desk.rows("SELECT count(*) FROM hub.work_start WHERE session_id = %s", session) == [(0,)]


def test_a_poll_before_the_retry_time_answers_the_wait_without_a_judgement(scene: Moves) -> None:
    """The third poll `_unjudged_run` answers without the placement lock: a run ticket before its retry time answers
    the reason of its last judgement, and nothing is judged again until its retry time."""
    _not_placed(scene)
    _, session = scene.task(state="working")
    op = operation(scene, session)
    assert poll(scene, session, op).json() == {"state": "unplaced", "reason": "ineligible"}
    placed(scene, scene.short, scene.room)  # eligible now, but the ticket waits for its retry time
    assert poll(scene, session, op).json() == {"state": "unplaced", "reason": "ineligible"}
    scene.desk.hub.clock.advance(int(starts.RETRY.total_seconds()) + 1)
    assert poll(scene, session, op).json()["state"] == "placed"


def test_a_run_waits_its_turn_behind_an_older_due_ticket_of_its_device(scene: Moves) -> None:
    """`starts._admit_run`: while an older ticket of the same device is due, a new one waits `turn`, so the device's
    starts keep their order."""
    _not_placed(scene)
    _, first = scene.task(state="working")
    _, second = scene.task(state="working")
    assert poll(scene, first, operation(scene, first)).json() == {"state": "unplaced", "reason": "ineligible"}
    scene.desk.hub.clock.advance(int(starts.RETRY.total_seconds()))  # the older ticket is due now
    assert poll(scene, second, operation(scene, second), 2).json() == {"state": "unplaced", "reason": "turn"}


def test_a_run_that_waited_its_turn_counts_the_backstop_anew(scene: Moves) -> None:
    """`starts.counted` in `_dispatch_run`: after a judgement that named a reason the backstop does not bound, the wait
    for an eligible device counts from the first judgement that names it, also after a gap of a whole backstop. Red
    before: that first judgement ended the run."""
    _not_placed(scene)
    _, first = scene.task(state="working")
    _, second = scene.task(state="working")
    op = operation(scene, second)
    assert poll(scene, first, operation(scene, first)).json() == {"state": "unplaced", "reason": "ineligible"}
    assert poll(scene, second, op, 2).json() == {"state": "unplaced", "reason": "ineligible"}
    scene.desk.hub.clock.advance(int(starts.RETRY.total_seconds()))
    assert poll(scene, second, op, 2).json() == {"state": "unplaced", "reason": "turn"}
    for gap in (int(starts.BACKSTOP.total_seconds()) + 1, int(starts.BACKSTOP.total_seconds()) - 1):
        scene.desk.hub.clock.advance(gap)
        assert poll(scene, second, op, 2).json() == {"state": "unplaced", "reason": "ineligible"}
    scene.desk.hub.clock.advance(int(starts.RETRY.total_seconds()))
    ended = poll(scene, second, op, 2).json()
    assert (ended["state"], ended["reason"]) == ("impossible", "wait")


def test_a_run_no_device_can_ever_hold_is_impossible(scene: Moves) -> None:
    """`starts._admit_run` and `_dispatch_run`: when no eligible device can ever hold the test VM's disk, the ticket
    ends `impossible` with the reason `disk` at once."""
    _, session = scene.task(state="working")
    tiny = {**ROOM, disk.ROOM: GIB, disk.RECLAIM: 0, disk.MAX: GIB}
    scene.desk.online(scene.short, tiny)
    scene.desk.online(scene.room, tiny)
    answer = poll(scene, session, operation(scene, session)).json()
    assert (answer["state"], answer["reason"]) == ("impossible", "disk"), answer


ONE_RUN = {
    **ROOM,
    disk.CONTAINER_FREE: diskroom.reserve_mib() + 20 * GIB,
    disk.CONTAINER_GROWTH: 0,
    disk.RECLAIM: 0,
    disk.MAX: 188 * GIB,
}
"""Measured disk above the reserve for one test VM of one core (15 GiB on M6), not for two. The measured figures
(DISK-MEASURED.md) are what the reservations are judged against and what lets `B` take a second start beside its open
grant (`starts.several`, ML-15): with the class figures of WORK-DISK.md alone the hub reserves nothing, and the second
run waited `busy` behind `B`'s one grant instead of `disk` - the failure of this test on develop 7fdb2387."""


def test_two_runs_judged_at_once_on_a_disk_for_one_place_one(scene: Moves, monkeypatch: pytest.MonkeyPatch) -> None:
    """Two runs of the same device are judged at the same moment while only `B` holds the disk, and only for one test
    VM: the placement lock serializes the judgements (`starts.dispatch`), and the second reads the reservations after
    the first committed its attempt on `B` (`diskroom.RESERVED_SQL` counts a live attempt on its target), so it is not
    placed there and waits with the reason `disk` - never two attempts on one disk. Each judgement makes one statement
    of the reservations (`disk.Reads`, V23 of the hub call inventory), read after the placement lock."""
    from concurrent.futures import ThreadPoolExecutor  # noqa: PLC0415
    from threading import Barrier  # noqa: PLC0415

    sessions = [scene.task(state="working")[1] for _ in range(2)]
    ops = [operation(scene, session) for session in sessions]
    for session in sessions:  # each named its session VM long before the measurement: no session disk is reserved
        vm = scene.desk.vm(scene.short, "running")
        scene.desk.execute("UPDATE hub.vm SET created_at = %s WHERE id = %s", scene.now() - timedelta(hours=1), vm)
        scene.desk.execute("UPDATE hub.session SET vm_id = %s WHERE id = %s", vm, session)
    scene.desk.online(scene.short, FULL)
    scene.desk.online(scene.room, ONE_RUN)
    # both devices measured before the attempts: an attempt placed now counts as reserved on its target
    scene.desk.execute("UPDATE hub.device SET updated_at = %s", scene.now() - timedelta(seconds=30))
    reads: list[list[str]] = []
    original = diskroom.reservations

    def counted(connection: Any, devices: Any, now: Any, **options: Any) -> dict[str, diskroom.Reserved]:
        reads.append(sorted(set(devices)))
        return original(connection, devices, now, **options)

    monkeypatch.setattr(diskroom, "reservations", counted)
    barrier = Barrier(2)

    def start(index: int) -> dict[str, Any]:
        barrier.wait(timeout=5)
        return judged(lambda: dict(poll(scene, sessions[index], ops[index], index + 1).json()))

    with ThreadPoolExecutor(max_workers=2) as workers:
        answers = list(workers.map(start, range(2)))
    states = sorted(answer["state"] for answer in answers)
    assert states == ["placed", "unplaced"], answers
    winner = next(answer for answer in answers if answer["state"] == "placed")
    loser = next(answer for answer in answers if answer["state"] == "unplaced")
    assert winner["device_id"] == scene.room.id
    assert loser == {"state": "unplaced", "reason": "disk"}, loser
    live = scene.desk.rows(
        "SELECT target::text FROM hub.run_placement WHERE state IN ('placed', 'accepted', 'running') AND"
        " session_id = ANY(%s::uuid[])",
        sessions,
    )
    assert live == [(scene.room.id,)]
    assert len(reads) == 2, reads


def test_a_poll_of_a_run_whose_session_ended_closes_it_without_the_placement_lock(scene: Moves) -> None:
    """`starts._unjudged_run`: a poll of a run ticket with a live attempt whose session ended (or whose task closed)
    closes the ticket and ends its attempt, as the judged path does."""
    _, session = scene.task(state="working")
    op = operation(scene, session)
    assert poll(scene, session, op).json()["state"] == "placed"
    scene.desk.execute("UPDATE hub.session SET state = 'stopping' WHERE id = %s", session)
    assert poll(scene, session, op).json() == {"state": "closed"}
    assert [row[1:] for row in attempts(scene, session)] == [("cancelled", "operation_ended")]


def test_a_device_with_room_for_the_test_vm_but_not_for_a_session_vm_takes_the_run(scene: Moves) -> None:
    """Review 2 of #1776 on 759e5d5: a target is judged on what the test VM needs, never as the target of a new session
    (`starts._run_ranked`). With 35 GiB free on both devices the 15 GiB test VM fits where a session VM, charged with
    16, does not; the run is placed at once instead of waiting `busy`."""
    _, session = scene.task(state="working")  # placed first, while its device still holds a session VM
    tight = {**ROOM, disk.ROOM: 40 * GIB, disk.RECLAIM: 0, disk.MAX: 188 * GIB, "disk_free_mib": 35 * GIB}
    scene.desk.online(scene.short, tight)
    scene.desk.online(scene.room, tight)
    answer = poll(scene, session, operation(scene, session)).json()
    assert answer["state"] == "placed", answer
    assert answer["device_id"] in {scene.short.id, scene.room.id}


def test_a_device_whose_class_does_not_offer_the_session_vm_size_takes_the_run(scene: Moves) -> None:
    """Review 1 of #1776 on 0476a2e: the targets of a placed run are read without the session VM's size
    (`load.class_allows(run=True)`). The workgroup's session VM of 16 cores only an M5 device offers; its 1-core test
    VM is placed on an M6 device all the same, instead of waiting `ineligible`."""
    task, session = scene.task(state="working")  # placed first, while the size still fits the M6 devices
    scene.desk.execute(
        "UPDATE hub.wg SET session_vm_cpus = 16 WHERE id = (SELECT wg_id FROM hub.task WHERE id = %s)", task
    )
    answer = poll(scene, session, operation(scene, session)).json()
    assert answer["state"] == "placed", answer
    assert answer["device_id"] in {scene.short.id, scene.room.id}


def test_a_target_whose_disk_a_pending_session_vm_of_the_run_workgroup_holds_takes_no_run(scene: Moves) -> None:
    """Review 2 of #1776 on e2e0771: a run's targets keep their whole reservations (`diskroom.Reserved`). The
    session waits for its session VM on its device (placed, no VM yet), so that VM's start is promised there; the
    container holds it and 5 GiB more above the reserve, less than the test VM's disk, so the run waits instead of
    taking that disk."""
    _, session = scene.task(state="working")
    ((vm_id, cpus),) = scene.desk.rows(
        "SELECT s.vm_id, w.session_vm_cpus FROM hub.session s JOIN hub.wg w ON w.id = s.wg_id WHERE s.id = %s", session
    )
    assert vm_id is None  # a pending session VM of the run's own workgroup on the session's device
    promised = diskroom.reserve_mib() + diskroom.start_mib(vm_size.disk_gib(int(cpus), "M6") * GIB)
    scene.desk.offline(scene.room)
    scene.desk.online(scene.short, {**ROOM, disk.CONTAINER_FREE: promised + 5 * GIB, disk.CONTAINER_GROWTH: 0})
    answer = poll(scene, session, operation(scene, session)).json()
    assert answer["state"] == "unplaced", answer


@pytest.mark.parametrize("stage", ["placed", "accepted", "running", "ended"])
def test_the_one_core_rule_leaves_a_larger_run_alone(scene: Moves, stage: str) -> None:
    """#2481: the test VM of `test.run` is no work VM, so `work_vm_one_core_all` (the poll judged with the hub's
    switches all on) ends a run of two cores at no stage: its attempt goes on, and an ended one answers its outcome."""
    from agent_hub.sessions.effects import Effects  # noqa: PLC0415
    from tests.platform import feature_switches  # noqa: PLC0415

    _, session = scene.task(state="working")
    op = operation(scene, session)
    answer = poll(scene, session, op, cpus=2).json()
    assert answer["state"] == "placed", answer
    target = scene.fleet.client(_target_of(scene, answer))
    pid = answer["placement_id"]
    for event, extra in (("accepted", {}), ("started", {"token": "a" * 32}), ("ended", {"outcome": "passed"})):
        if (
            stage == "placed"
            or (stage == "accepted" and event != "accepted")
            or (stage == "running" and event == "ended")
        ):
            break
        assert target.post(REPORT, json={"placement_id": pid, "event": event, **extra}).status_code == 200
    with scene.desk.hub.pool.connection() as connection, connection.transaction():
        found = starts.dispatch(
            connection,
            UUID(scene.short.id),
            starts.Request(**run(session, op, cpus=2)),
            scene.now(),
            90,
            effects=Effects(),
            switches=feature_switches.without(),
        )
    ((state,),) = scene.desk.rows("SELECT state FROM hub.run_placement WHERE id = %s", pid)
    assert found["state"] != "impossible", found
    assert found["placement_state"] == state == stage, found
    if stage == "ended":
        assert found["outcome"] == "passed"


def test_a_placement_hints_its_target_at_once(scene: Moves, published: Any) -> None:
    """Review 2 of #1776 on ff37061: the target of a new attempt gets the hint `reconcile` after the work start's
    commit, so it reads its orders at once instead of with its next periodic reconcile; a repeated poll of the live
    attempt places nothing and hints nothing more."""
    from tests.platform.hub.capacity.test_moves import reconciles  # noqa: PLC0415

    _, session = scene.task(state="working")
    op = operation(scene, session)
    before = {device.id: reconciles(published, device) for device in (scene.short, scene.room)}
    answer = poll(scene, session, op).json()
    target = _target_of(scene, answer)
    assert reconciles(published, target) == before[target.id] + 1
    poll(scene, session, op)
    assert reconciles(published, target) == before[target.id] + 1


def test_a_poll_of_a_run_that_places_nothing_never_waits_for_the_placement_lock(scene: Moves) -> None:
    """Review 2 of #1776 on 35a511f: the poll of a run ticket with a live attempt (every 2 s while the workspace
    streams) and of a closed one (every 5 s while the run runs) place nothing, so they answer without the placement lock
    (`starts._unjudged_run`), as develop's polls of kinds `work` and `ci` do since #1850; asserted while another
    transaction holds the global audit lock that a judgement would wait for."""
    import threading  # noqa: PLC0415

    from agent_hub.audit.chain import AUDIT_LOCK  # noqa: PLC0415

    _, session = scene.task(state="working")
    op = operation(scene, session)
    answer = poll(scene, session, op).json()
    assert answer["state"] == "placed"
    _, other = scene.task(state="working")
    other_op = operation(scene, other)
    assert poll(scene, other, other_op).status_code == 200  # placed or waiting: the close below ends it either way
    client = scene.fleet.client(scene.short)
    assert client.post(PATH, json=run(other, other_op, action="close")).json()["state"] == "closed"
    # past the retry time of the placing poll, well within the attempt's lease: the live attempt alone keeps the poll
    # off the judged path (`RUN_PEEK`), as in production, where it is polled long after its retry time
    scene.desk.hub.clock.advance(int(starts.RETRY.total_seconds()) + 1)
    ((due,),) = scene.desk.rows(
        "SELECT retry_at <= %s FROM hub.work_start WHERE session_id = %s AND kind = 'run'", scene.now(), session
    )
    assert due

    def under_the_lock(body: dict[str, Any]) -> dict[str, Any]:
        found: list[dict[str, Any]] = []
        asker = threading.Thread(target=lambda: found.append(client.post(PATH, json=body).json()))
        with scene.desk.hub.pool.connection() as writer, writer.transaction():
            writer.execute("SELECT pg_catalog.pg_advisory_xact_lock(%s)", (AUDIT_LOCK,))
            asker.start()
            asker.join(10)  # answered while the lock is still held: the poll never asked for it
            assert found, body
        return found[0]

    live = under_the_lock(run(session, op))
    assert (live["state"], live["placement_id"]) == ("placed", answer["placement_id"])
    assert live["placement_state"] == "placed"
    assert under_the_lock(run(other, other_op))["state"] in {"closed", "placed"}
