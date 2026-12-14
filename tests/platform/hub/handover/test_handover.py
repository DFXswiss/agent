"""U-HUB-handover (ADR-631 implementation step 5): test runs and CI checks of a device short of room run on a device
with room.

The scene: the scene's device `S` (short: its capacity warning on and a work start waiting longer than 60 s in its VM
queue) and its other device `B` (room), both of the organization and assigned to the workgroup. Registrations, uploads,
outbox items, the CI handover routes and the device state run through the hub's real code with the devices' signed
clients; the workspace copies are sealed like checkpoints (`tests/platform/hub/contexts/support.py`).
"""

from __future__ import annotations

from collections.abc import Iterator
from dataclasses import replace
from datetime import timedelta
from typing import Any
from uuid import UUID

import pytest
from psycopg.types.json import Jsonb

from agent_hub.capacity import room as capacity_room
from agent_hub.config import ConfigError, load_config
from agent_hub.crypto.encoding import format_time
from agent_hub.device.features import CI_CHECKS
from agent_hub.failover import sweep
from agent_hub.handover import checks, jobs, runs, target
from agent_hub.monitoring.read import STALE_SECONDS
from agent_hub.operations import jobs as operation_jobs
from agent_hub.operations import placement
from agent_hub.scheduler.core import LOAD_FRESH_SECONDS
from agent_hub.sessions.effects import Effects
from tests.platform.hub.conftest import hub_environ
from tests.platform.hub.contexts.support import NOT_CONTRACT, Checkpoints, Sealed
from tests.platform.hub.device.support import Fleet, org_device_scene
from tests.platform.hub.events.support import Json
from tests.platform.hub.operations.support import Ops
from tests.platform.hub.orgs.support import Actor, World, new_id
from tests.platform.hub.outbox.support import Outbox, item, sample
from tests.platform.hub.placement.test_placement import operator_choice
from tests.platform.hub.tasks.support import Desk

SHORT = {
    "vm_memory_budget_mib": 65536,
    "vm_memory_used_mib": 60000,
    "vm_slots_total": 8,
    "vm_slots_free": 1,
    "pool_ready": 0,
    "memory_free_mib": 1000,
}
"""A capacity whose warning is on: less than a tenth of the RAM above the reserve is free."""
ROOM = {
    "vm_memory_budget_mib": 32768,
    "vm_memory_used_mib": 8192,
    "vm_slots_total": 8,
    "vm_slots_free": 7,
    "pool_ready": 2,
    "memory_free_mib": 40000,
}
"""A capacity whose warning is off."""
RESULT: Json = {
    "state": "passed",
    "exit_code": 0,
    "duration_ms": 61000,
    "ready_ms": 2000,
    "summary": {"passed": 12, "failed": 0, "skipped": None, "errors": None},
    "log": None,
    "reason": None,
    "workvm_id": "wvm-0a1b2c3d",
}


class Scene:
    """The scene of the module docstring with the hub's gate on."""

    def __init__(self, desk: Desk, fleet: Fleet) -> None:
        self.desk = desk
        self.fleet = fleet
        self.outbox = Outbox(desk, fleet)
        self.ops = Ops(self.outbox, fleet)
        self.objects = Checkpoints(self.outbox)
        self.short = desk.scene.device
        self.room = desk.scene.other_device

    def now(self) -> Any:
        return self.desk.hub.clock()

    def device(self, capacity: dict[str, int] | None = None) -> Actor:
        """A further org device assigned to the workgroup, online with `capacity`."""
        world = self.desk.scene.world
        found = world.device()
        world.join(self.desk.scene.draft, found, wgs={self.desk.wg: "device"})
        self.desk.execute("UPDATE hub.device SET owner_org = %s WHERE id = %s", self.desk.org, found.id)
        self.desk.online(found, capacity or ROOM)
        return found

    def queue(self, device: Actor, *, waited: int = 120, kind: str = "work", stale: bool = False) -> None:
        """The device's VM start queue with one start of another task waiting `waited` s."""
        now = self.now()
        entry = {
            "kind": kind,
            "task_id": new_id(),
            "memory_mib": 4096,
            "cpus": 2,
            "since": format_time(now - timedelta(seconds=waited)),
            "reason": "memory",
            "hold": False,
        }
        self.desk.execute(
            "INSERT INTO hub.device_vm_queue (device_id, ts, counts, entries) VALUES (%s, %s, %s, %s)"
            " ON CONFLICT (device_id) DO UPDATE SET ts = EXCLUDED.ts, counts = EXCLUDED.counts,"
            " entries = EXCLUDED.entries",
            device.id,
            now - timedelta(hours=1) if stale else now,
            Jsonb({"session": 0, "work": 1, "ci": 0}),
            Jsonb([entry]),
        )

    def session(self, device: Actor | None = None) -> tuple[str, str]:
        return self.outbox.session(device or self.short)

    def copy(self, task: str, session: str, device: Actor | None = None) -> Sealed:
        """A committed workspace copy of the session by `device` (default `S`)."""
        sealed = replace(self.objects.seal(task, session, [b"workspace"], device), kind="workspace")
        self.objects.upload(sealed, session, device)
        response = self.objects.commit(sealed, device)
        assert response.status_code == 200, response.text
        return sealed

    def run(self, session: str, sealed: Sealed, memory_mib: int = 8192, **options: Any) -> tuple[str, Json]:
        """Register a `test.run` with the copy; its ID and the answer."""
        body = self.ops.request(session, "test.run", **options)
        body["workspace_copy"] = {"object_id": sealed.object_id, "memory_mib": memory_mib}
        response = self.ops.register(body)
        assert response.status_code == 200, response.text
        return str(body["operation_id"]), dict(response.json())

    def state(self, device: Actor) -> dict[str, Any]:
        response = self.fleet.client(device).get("/v1/device/state")
        assert response.status_code == 200, response.text
        return dict(response.json())

    def exists(self, object_id: str) -> bool:
        return bool(self.desk.rows("SELECT 1 FROM hub.context_object WHERE id = %s", object_id))

    def released(self, object_id: str) -> bool:
        """The workspace object is still stored with its chunks and marked released (KONZEPT E-66: never deleted)."""
        rows = self.desk.rows(
            "SELECT o.released_at IS NOT NULL, (SELECT count(*) FROM hub.context_chunk c WHERE c.object_id = o.id)"
            " FROM hub.context_object o WHERE o.id = %s",
            object_id,
        )
        return bool(rows) and rows[0][0] is True and rows[0][1] > 0

    def step(self, operation: str, state: str, device: Actor, **extra: Any) -> list[tuple[int, str, str | None]]:
        seq = self.outbox.position(device) + 1
        body = {"operation_id": operation, "state": state, "at": self.outbox.now(-0.01), **extra}
        return self.outbox.statuses(item(seq, "operation_transition", body), device=device)

    def finish(self, operation: str, session: str, device: Actor) -> list[tuple[int, str, str | None]]:
        """`executing`, the `operation.result` event and `succeeded` of `device`."""
        task = self.desk.scene.sessions[session][0]
        seq = self.outbox.position(device) + 1
        event = self.desk.scene.wg_event(device, "operation.result", ref=operation, task=task, session=session)
        started = {"operation_id": operation, "state": "executing", "at": self.outbox.now(-0.03)}
        return self.outbox.statuses(
            item(seq, "operation_transition", started),
            self.outbox.event(seq + 1, event),
            item(
                seq + 2,
                "operation_transition",
                {
                    "operation_id": operation,
                    "state": "succeeded",
                    "at": self.outbox.now(-0.01),
                    "result_event_id": event["header"]["id"],
                },
            ),
            device=device,
        )

    def hand(self, body: Json, device: Actor | None = None) -> Any:
        return self.fleet.client(device or self.short).post("/v1/device/ci-handovers", json=body)

    def check(self, session: str, sealed: Sealed, memory_mib: int = 8192) -> tuple[str, Json]:
        handover = new_id()
        body = {"handover_id": handover, "session_id": session, "object_id": sealed.object_id, "memory_mib": memory_mib}
        response = self.hand(body)
        assert response.status_code == 200, response.text
        return handover, dict(response.json())

    def report(self, handover: str, body: Json, device: Actor | None = None) -> Any:
        return self.fleet.client(device or self.room).post(
            f"/v1/device/ci-handovers/{handover}/report", json=body, extensions=NOT_CONTRACT
        )

    def cancel(self, handover: str, reason: str = "superseded", device: Actor | None = None) -> Any:
        return self.fleet.client(device or self.short).post(
            f"/v1/device/ci-handovers/{handover}/cancel", json={"reason": reason}
        )


def gate(desk: Desk, on: bool) -> None:
    state = desk.hub.app.state
    state.hub = replace(state.hub, config=replace(state.hub.config, capacity_move=on))


@pytest.fixture
def scene(world: World, fleet: Fleet) -> Iterator[Scene]:
    """`S` short, `B` with room, the gate on."""
    desk = Desk(org_device_scene(world))
    desk.online(desk.scene.device, SHORT)
    desk.online(desk.scene.other_device, ROOM)
    desk.execute("UPDATE hub.device SET features = %s WHERE id = %s", [CI_CHECKS], desk.scene.other_device.id)
    found = Scene(desk, fleet)
    found.queue(found.short)
    original = desk.hub.app.state.hub
    gate(desk, True)
    yield found
    desk.hub.app.state.hub = original


# -- the switch and the section capacity_move --------------------------------------------------------------------------


def test_switch_reads_zero_or_one() -> None:
    assert load_config(hub_environ()).capacity_move is False
    assert load_config(hub_environ(AGENT_HUB_CAPACITY_MOVE="1")).capacity_move is True
    with pytest.raises(ConfigError, match="AGENT_HUB_CAPACITY_MOVE must be 0 or 1"):
        load_config(hub_environ(AGENT_HUB_CAPACITY_MOVE="on"))


def test_capacity_move_follows_the_gate(scene: Scene) -> None:
    assert scene.state(scene.short)["capacity_move"] == {"api": 1}
    gate(scene.desk, False)
    assert "capacity_move" not in scene.state(scene.short)


# -- short and room ---------------------------------------------------------------------------------------------------


def _short(scene: Scene, device: Actor) -> bool:
    with scene.desk.hub.pool.connection() as connection:
        return target.short(connection, device.id, scene.now())


def test_short_needs_the_warning_and_a_slow_work_start(scene: Scene) -> None:
    assert _short(scene, scene.short)
    assert not _short(scene, scene.room)  # no queue
    scene.queue(scene.room)
    assert not _short(scene, scene.room)  # its capacity warning is off
    scene.queue(scene.short, waited=30)
    assert not _short(scene, scene.short)  # the start waits less than 60 s
    scene.queue(scene.short, kind="ci")
    assert not _short(scene, scene.short)  # no work start
    with scene.desk.hub.pool.connection() as connection:
        assert target.short(connection, scene.short.id, scene.now(), kinds=target.CI_KINDS)  # but for a CI check
    scene.queue(scene.short, stale=True)
    assert not _short(scene, scene.short)  # a stale queue says nothing
    scene.desk.execute("DELETE FROM hub.device_vm_queue WHERE device_id = %s", scene.short.id)
    assert not _short(scene, scene.short)  # no queue
    with scene.desk.hub.pool.connection() as connection:
        assert not target.short(connection, new_id(), scene.now())  # an unknown device


def test_a_sample_ahead_of_the_hubs_clock_beyond_the_stale_bound_is_not_short(scene: Scene) -> None:
    """The queue counts while its sample lies within the monitoring's stale bound of the hub's clock, behind or ahead
    (`agent_hub.capacity.room.fresh_queues`): a device whose clock runs ahead proves no wait by a sample of the
    future, however long its start says it waited."""
    shifts = (
        (-STALE_SECONDS, True),
        (-STALE_SECONDS - 1, False),
        (STALE_SECONDS, True),
        (STALE_SECONDS + 1, False),
        (7200, False),
    )
    for shift, fresh in shifts:
        scene.queue(scene.short, waited=900)
        scene.desk.execute(
            "UPDATE hub.device_vm_queue SET ts = %s WHERE device_id = %s",
            scene.now() + timedelta(seconds=shift),
            scene.short.id,
        )
        assert _short(scene, scene.short) is fresh, shift


@pytest.mark.parametrize("ts", ["9999-12-31T23:59:59.999Z", "0001-01-01T00:00:00.000Z", "2999-01-01T00:00:00.000Z"])
def test_a_sample_time_out_of_range_is_not_short_and_breaks_no_registration(scene: Scene, ts: str) -> None:
    """The outbox accepts any `ts` of its pattern and the hub stores it. The database judges the stored time, so such
    a row is no fresh queue: the device is not short for a test run or a CI check, nothing raises, the row of the
    other device is judged as before, and a `test.run` registered on the device is accepted and stays there."""
    scene.desk.execute("DELETE FROM hub.device_vm_queue WHERE device_id = %s", scene.short.id)
    slow = {
        "kind": "work",
        "task_id": None,
        "memory_mib": 4096,
        "cpus": 2,
        "since": format_time(scene.now() - timedelta(seconds=900)),
        "reason": "memory",
        "hold": False,
    }
    queue = {"counts": {"session": 0, "work": 1, "ci": 0}, "entries": [slow]}
    seq = scene.outbox.position(scene.short) + 1
    stored = item(seq, "metrics", {"samples": [sample("device", scene.short.id, ts, vm_queue=queue)]})
    assert scene.outbox.statuses(stored, device=scene.short) == [(seq, "ok", None)]
    assert scene.desk.rows("SELECT count(*) FROM hub.device_vm_queue WHERE device_id = %s", scene.short.id) == [(1,)]
    scene.queue(scene.room)
    assert not _short(scene, scene.short)
    with scene.desk.hub.pool.connection() as connection:
        assert not target.short(connection, scene.short.id, scene.now(), kinds=target.CI_KINDS)
        assert capacity_room.device(connection, scene.short.id, scene.now()).queue is None
        assert capacity_room.device(connection, scene.room.id, scene.now()).queue is not None
    task, session = scene.session()
    assert "handed_to" not in scene.run(session, scene.copy(task, session))[1]


def test_short_is_the_capacity_warning_whatever_the_load_score(scene: Scene) -> None:
    """Short is the capacity warning (`Capacity.low`) with a slow start (ADR-631 section 1 as ADR-819 amended it); the
    load score orders the devices for a new session and is no part of short, and neither are starts in flight."""
    scene.desk.online(scene.short, ROOM, load=(100, 100))
    assert not _short(scene, scene.short)  # the warning is off: a full load alone is no shortage
    task, _session = scene.session()
    scene.desk.execute("UPDATE hub.session SET state = 'agent_starting' WHERE task_id = %s", task)
    assert not _short(scene, scene.short)  # nor is a start in flight
    scene.desk.online(scene.short, SHORT, load=(5, 5))
    assert _short(scene, scene.short)  # the warning is on, however low the load


def test_room_needs_a_fresh_score_and_no_capacity_warning(scene: Scene) -> None:
    """A device has room while it is eligible as the scheduler judges it - its load score is fresh (ADR-819 section
    6) - and its capacity warning is off, besides the free RAM."""
    task, session = scene.session()
    scene.desk.online(scene.room, {**ROOM, "memory_measured_free_mib": 2000})
    assert "handed_to" not in scene.run(session, scene.copy(task, session))[1]  # short of really free memory
    scene.desk.online(scene.room, ROOM)
    scene.desk.execute(
        "UPDATE hub.device SET load_measured_at = %s WHERE id = %s",
        scene.now() - timedelta(seconds=LOAD_FRESH_SECONDS + 1),
        scene.room.id,
    )
    assert "handed_to" not in scene.run(session, scene.copy(task, session))[1]  # its score is stale
    scene.desk.online(scene.room, ROOM, load=(100, 100))
    assert scene.run(session, scene.copy(task, session))[1]["handed_to"] == scene.room.id  # fresh, however high


def _booked(scene: Scene, device: Actor) -> int:
    with scene.desk.hub.pool.connection() as connection:
        return capacity_room.booked_mib(connection, device.id, scene.now())


def test_a_move_booked_on_a_device_takes_its_room_from_a_handed_run(scene: Scene) -> None:
    """ADR-631 section 1: one booking for every writer. An open release mark whose target is `B` (implementation step
    3) books the moved task's need there, so a run is no longer handed to `B`; once the mark is cleared it is, and the
    move's booking counts the handed run (`capacity.room.booked_mib`)."""
    task, session = scene.session()
    _moving_task, moving = scene.session()
    scene.desk.execute(
        "UPDATE hub.session SET release_requested_at = %s, release_target = %s, release_cut = false,"
        " release_need_mib = %s WHERE id = %s",
        scene.now(),
        scene.room.id,
        ROOM["memory_free_mib"] - 4000,
        moving,
    )
    assert _booked(scene, scene.room) == ROOM["memory_free_mib"] - 4000
    assert "handed_to" not in scene.run(session, scene.copy(task, session))[1]  # 4000 MiB left for 8192
    scene.desk.execute("UPDATE hub.session SET release_closed_at = %s WHERE id = %s", scene.now(), moving)
    assert scene.run(session, scene.copy(task, session))[1]["handed_to"] == scene.room.id
    assert _booked(scene, scene.room) == 8192


def test_children_and_handed_runs_share_one_booking(scene: Scene) -> None:
    """ADR-631 section 1: a child placed on `B` (implementation step 4) and a run handed to `B` (step 5) book from the
    same free RAM: with room for one child and one run, a second run stays on `S` and a second child with its parent."""
    scene.desk.online(scene.room, {**ROOM, "memory_free_mib": placement.CHILD_MIB + 8192 + 100})
    task, session = scene.session()
    first = scene.ops.decide(session, "subagent.request")[1]
    assert first.get("child_elsewhere") is True
    assert _booked(scene, scene.room) == placement.CHILD_MIB
    assert scene.run(session, scene.copy(task, session))[1]["handed_to"] == scene.room.id
    assert _booked(scene, scene.room) == placement.CHILD_MIB + 8192
    assert "handed_to" not in scene.run(session, scene.copy(task, session))[1]  # the child holds the rest
    second = scene.ops.decide(session, "subagent.request")[1]
    assert "child_elsewhere" not in second  # the run holds the room the child would need
    assert _booked(scene, scene.room) == placement.CHILD_MIB + 8192


# -- the workspace object ---------------------------------------------------------------------------------------------


def test_workspace_copy_is_no_checkpoint_and_only_its_target_reads_it(scene: Scene) -> None:
    task, session = scene.session()
    sealed = scene.copy(task, session)
    assert scene.desk.rows("SELECT kind FROM hub.context_object WHERE id = %s", sealed.object_id) == [("workspace",)]
    contexts = scene.desk.scene.writer.browser.get(f"/v1/tasks/{task}/contexts")
    assert contexts.status_code == 200
    assert contexts.json()["contexts"] == []
    for device in (scene.short, scene.room):  # nobody reads it before it is handed
        assert scene.fleet.client(device).get(f"/v1/device/contexts/{sealed.object_id}").status_code == 404
    operation, answer = scene.run(session, sealed)
    assert answer["handed_to"] == scene.room.id
    got = scene.fleet.client(scene.room).get(f"/v1/device/contexts/{sealed.object_id}")
    assert got.status_code == 200
    assert got.json()["manifest"] == sealed.manifest
    chunk = scene.fleet.client(scene.room).get(f"/v1/device/contexts/{sealed.object_id}/chunks/0")
    assert chunk.status_code == 200
    assert scene.fleet.client(scene.short).get(f"/v1/device/contexts/{sealed.object_id}").status_code == 404
    assert [status for _seq, status, _error in scene.finish(operation, session, scene.room)] == ["ok", "ok", "ok"]
    assert scene.released(sealed.object_id)  # released with the run, still stored (E-66)
    # access ended with the run: the target reads it no more, and no registration takes a released copy
    assert scene.fleet.client(scene.room).get(f"/v1/device/contexts/{sealed.object_id}").status_code == 404
    refused = scene.ops.register(
        {
            **scene.ops.request(session, "test.run"),
            "workspace_copy": {"object_id": sealed.object_id, "memory_mib": 8192},
        }
    )
    assert refused.status_code == 400
    assert refused.json()["detail"]["pointers"] == ["/workspace_copy/object_id"]
    # nor a new chunk; and the released copy no longer counts against the log quota
    assert scene.objects.put(sealed.object_id, 1, session, sealed.chunks[0], kind="workspace").status_code == 409
    with scene.desk.hub.pool.connection() as connection:
        used = connection.execute(
            "SELECT COALESCE(SUM(size), 0) FROM hub.context_object WHERE kind = 'workspace' AND released_at IS NULL"
        ).fetchone()
    assert used == (0,)


# -- the registration -------------------------------------------------------------------------------------------------


def test_gate_off_runs_on_the_session_device(scene: Scene) -> None:
    gate(scene.desk, False)
    task, session = scene.session()
    sealed = scene.copy(task, session)
    operation, answer = scene.run(session, sealed)
    assert answer == {"state": "accepted"}
    assert scene.released(sealed.object_id)
    assert scene.desk.rows("SELECT handed_to FROM hub.operation WHERE id = %s", operation) == [(None,)]
    assert "handed_runs" not in scene.state(scene.room)
    assert [status for _seq, status, _error in scene.finish(operation, session, scene.short)] == ["ok", "ok", "ok"]


def test_a_device_with_room_keeps_its_run(scene: Scene) -> None:
    scene.desk.online(scene.short, ROOM)
    task, session = scene.session()
    sealed = scene.copy(task, session)
    _operation, answer = scene.run(session, sealed)
    assert "handed_to" not in answer
    assert scene.released(sealed.object_id)


def test_no_device_with_room_keeps_the_run(scene: Scene) -> None:
    scene.desk.online(scene.room, SHORT)
    task, session = scene.session()
    sealed = scene.copy(task, session)
    assert "handed_to" not in scene.run(session, sealed)[1]
    scene.desk.online(scene.room, {**ROOM, "memory_free_mib": 4000})  # no warning, but too little RAM
    sealed = scene.copy(task, session)
    assert "handed_to" not in scene.run(session, sealed)[1]


def test_a_run_goes_to_an_outdated_device_also_for_a_task_with_a_model(scene: Scene) -> None:
    """A test run never runs the task's model (ADR-641 section 2 as amended): the only device with room takes it
    although it has not announced `task.model` and the task's model is chosen; the model filter is for sessions."""
    task, session = scene.session()
    scene.desk.execute("UPDATE hub.task SET model_id = 'claude-opus-5-5' WHERE id = %s", task)
    assert scene.desk.rows("SELECT 'task.model' = ANY(features) FROM hub.device WHERE id = %s", scene.room.id) == [
        (False,)
    ]
    assert scene.run(session, scene.copy(task, session))[1]["handed_to"] == scene.room.id


def test_handed_run_is_listed_booked_and_replayed(scene: Scene) -> None:
    task, session = scene.session()
    sealed = scene.copy(task, session)
    body = scene.ops.request(session, "test.run")
    body["workspace_copy"] = {"object_id": sealed.object_id, "memory_mib": 8192}
    first = scene.ops.register(body)
    assert first.status_code == 200
    assert first.json() == {"state": "accepted", "handed_to": scene.room.id}
    again = scene.ops.register(body)
    assert again.json() == {"state": "accepted", "handed_to": scene.room.id, "replayed": True}
    operation = str(body["operation_id"])
    assert scene.state(scene.room)["handed_runs"] == [
        {
            "operation_id": operation,
            "session_id": session,
            "task_id": task,
            "wg_id": scene.desk.wg,
            "object_id": sealed.object_id,
            "decided_at": scene.outbox.now(),
        }
    ]
    assert "handed_runs" not in scene.state(scene.short)
    with scene.desk.hub.pool.connection() as connection:
        assert target.booked_mib(connection, scene.room.id) == 8192
    assert scene.step(operation, "executing", scene.room) == [(scene.outbox.position(scene.room), "ok", None)]
    assert "handed_runs" not in scene.state(scene.room)  # listed only until it starts
    with scene.desk.hub.pool.connection() as connection:
        assert target.booked_mib(connection, scene.room.id) == 8192  # its VM is in no capacity sample of B yet
    _sampled(scene, scene.room, target.SAMPLE - timedelta(seconds=1))
    with scene.desk.hub.pool.connection() as connection:
        assert target.booked_mib(connection, scene.room.id) == 8192  # a sample too soon after the start
    _sampled(scene, scene.room, target.SAMPLE)
    with scene.desk.hub.pool.connection() as connection:
        assert target.booked_mib(connection, scene.room.id) == 0  # the sample counts its VM
    scene.desk.offline(scene.room)
    with scene.desk.hub.pool.connection() as connection:
        assert target.booked_mib(connection, scene.room.id) == 0  # no heartbeat row: no candidate anyway


def _sampled(scene: Scene, device: Actor, after: timedelta) -> None:
    """A heartbeat of `device` with its capacity sample `after` the hub's now (the time of the reported start)."""
    scene.desk.online(device, ROOM, seen=scene.now() + after)


def test_the_next_device_takes_the_run_when_the_best_is_booked(scene: Scene) -> None:
    third = scene.device({**ROOM, "memory_free_mib": 30000})
    task, session = scene.session()
    first = scene.run(session, scene.copy(task, session), memory_mib=25000)[1]
    second = scene.run(session, scene.copy(task, session), memory_mib=25000)[1]
    third_run = scene.run(session, scene.copy(task, session), memory_mib=25000)[1]
    assert first["handed_to"] == scene.room.id  # the most free RAM first
    assert second["handed_to"] == third.id  # B is booked with 25000 of its 40000
    assert "handed_to" not in third_run  # both are booked


def test_copy_form_is_checked(scene: Scene) -> None:
    task, session = scene.session()
    sealed = scene.copy(task, session)
    body = scene.ops.request(session, "github.comment")
    body["workspace_copy"] = {"object_id": sealed.object_id, "memory_mib": 8192}
    refused = scene.ops.register(body)
    assert refused.status_code == 400
    assert refused.json()["detail"]["pointers"] == ["/workspace_copy"]
    other_task, other = scene.session()
    foreign = scene.copy(other_task, other)
    body = scene.ops.request(session, "test.run")
    body["workspace_copy"] = {"object_id": foreign.object_id, "memory_mib": 8192}
    refused = scene.ops.register(body)
    assert refused.status_code == 400
    assert refused.json()["detail"]["pointers"] == ["/workspace_copy/object_id"]
    with pytest.raises(Exception, match="request_invalid"):
        runs.check_form("test.run", "rejected", True)
    runs.check_form("github.comment", "passed", False)


def test_a_denied_run_releases_its_copy(scene: Scene) -> None:
    task, session = scene.session()
    sealed = scene.copy(task, session)
    scene.desk.execute("UPDATE hub.session SET state = 'stopped' WHERE id = %s", session)
    _operation, answer = scene.run(session, sealed)
    assert answer["state"] == "denied"
    assert "handed_to" not in answer
    assert scene.released(sealed.object_id)


def test_a_repeated_registration_answers_its_decision_after_the_copy_was_released(scene: Scene) -> None:
    """A repeated registration (the runner's retry after a transport error) answers the stored decision although
    `runs.hand` released the copy (a denied run, a run kept by the source) - never `/workspace_copy/object_id`."""
    task, session = scene.session()
    sealed = scene.copy(task, session)
    scene.desk.execute("UPDATE hub.session SET state = 'stopped' WHERE id = %s", session)
    body = scene.ops.request(session, "test.run")
    body["workspace_copy"] = {"object_id": sealed.object_id, "memory_mib": 8192}
    first = scene.ops.register(body)
    assert first.status_code == 200, first.text
    assert first.json()["state"] == "denied"
    assert scene.released(sealed.object_id)
    again = scene.ops.register(body)
    assert again.status_code == 200, again.text
    assert again.json() == {**first.json(), "replayed": True}
    gate(scene.desk, False)
    task, session = scene.session()
    kept = scene.copy(task, session)
    body = scene.ops.request(session, "test.run")
    body["workspace_copy"] = {"object_id": kept.object_id, "memory_mib": 8192}
    assert scene.ops.register(body).json() == {"state": "accepted"}
    assert scene.released(kept.object_id)
    assert scene.ops.register(body).json() == {"state": "accepted", "replayed": True}


def test_a_repeated_registration_answers_its_decision_after_the_run_ended(scene: Scene) -> None:
    task, session = scene.session()
    sealed = scene.copy(task, session)
    body = scene.ops.request(session, "test.run")
    body["workspace_copy"] = {"object_id": sealed.object_id, "memory_mib": 8192}
    assert scene.ops.register(body).json() == {"state": "accepted", "handed_to": scene.room.id}
    operation = str(body["operation_id"])
    assert [status for _seq, status, _error in scene.finish(operation, session, scene.room)] == ["ok", "ok", "ok"]
    assert scene.released(sealed.object_id)  # `runs.ended` released it
    again = scene.ops.register(body)
    assert again.status_code == 200, again.text
    assert again.json() == {"state": "accepted", "handed_to": scene.room.id, "replayed": True}


def test_a_refused_copy_stores_no_operation(scene: Scene) -> None:
    """The copy is checked after the insert of a new operation: its refusal rolls the insert back."""
    _task, session = scene.session()
    other_task, other = scene.session()
    body = scene.ops.request(session, "test.run")
    body["workspace_copy"] = {"object_id": scene.copy(other_task, other).object_id, "memory_mib": 8192}
    assert scene.ops.register(body).status_code == 400
    assert scene.desk.rows("SELECT 1 FROM hub.operation WHERE id = %s", str(body["operation_id"])) == []


# -- the target reports, writes events and stores the log -------------------------------------------------------------


def test_only_the_session_device_and_the_target_report(scene: Scene) -> None:
    task, session = scene.session()
    operation, _answer = scene.run(session, scene.copy(task, session))
    third = scene.device()
    assert scene.step(operation, "executing", third)[0][1:] == ("rejected", "forbidden")
    assert scene.step(operation, "executing", scene.room)[0][1] == "ok"
    assert scene.step(operation, "executing", scene.short)[0][1] == "ok"  # the same state again changes nothing
    assert [status for _seq, status, _error in scene.finish(operation, session, scene.room)][-1] == "ok"
    assert scene.ops.state(operation) == "succeeded"
    assert scene.step(operation, "executing", third)[0][1:] == ("rejected", "forbidden")  # also after the end


def test_the_target_writes_the_run_events_while_it_runs(scene: Scene) -> None:
    task, session = scene.session()
    operation, _answer = scene.run(session, scene.copy(task, session))
    third = scene.device()

    def event(device: Actor) -> str:
        seq = scene.outbox.position(device) + 1
        found = scene.desk.scene.wg_event(device, "test.run", task=task, session=session, ref=operation)
        return scene.outbox.statuses(scene.outbox.event(seq, found), device=device)[0][1]

    assert event(scene.room) == "ok"
    assert event(third) == "rejected"
    scene.finish(operation, session, scene.room)
    assert event(scene.room) == "rejected"  # the run ended


def test_the_target_stores_the_log_for_the_session(scene: Scene) -> None:
    task, session = scene.session()
    operation, _answer = scene.run(session, scene.copy(task, session))
    logged = scene.objects.logged(task, session, device=scene.room)
    assert scene.exists(logged.object_id)
    scene.finish(operation, session, scene.room)
    late = scene.objects.seal_log(task, session, device=scene.room)
    assert scene.objects.put(late.object_id, 0, session, late.chunks[0], scene.room, kind="log").status_code == 403


# -- CI checks --------------------------------------------------------------------------------------------------------


def test_ci_check_is_handed_reported_and_cancelled(scene: Scene) -> None:
    task, session = scene.session()
    sealed = scene.copy(task, session)
    handover, answer = scene.check(session, sealed)
    assert answer == {"target": scene.room.id, "replayed": False}
    listed = scene.state(scene.room)["ci_handovers"]
    assert listed == [
        {
            "handover_id": handover,
            "session_id": session,
            "task_id": task,
            "wg_id": scene.desk.wg,
            "org_id": scene.desk.org,
            "object_id": sealed.object_id,
            "state": "booked",
        }
    ]
    assert scene.state(scene.short)["ci_handovers_out"] == [
        {"handover_id": handover, "target_id": scene.room.id, "state": "booked", "result": None}
    ]
    with scene.desk.hub.pool.connection() as connection:
        assert target.booked_mib(connection, scene.room.id) == 8192
    assert scene.fleet.client(scene.room).get(f"/v1/device/contexts/{sealed.object_id}").status_code == 200
    assert scene.report(handover, {"state": "running"}).status_code == 200
    assert scene.report(handover, {"state": "running"}).status_code == 200  # again: no change
    with scene.desk.hub.pool.connection() as connection:
        assert target.booked_mib(connection, scene.room.id) == 8192  # its VM is in no capacity sample of B yet
    _sampled(scene, scene.room, target.SAMPLE)
    with scene.desk.hub.pool.connection() as connection:
        assert target.booked_mib(connection, scene.room.id) == 0
    assert scene.objects.logged(task, session, device=scene.room)  # the check's log for the owner's task
    assert scene.cancel(handover).status_code == 200
    assert scene.cancel(handover, "closed").status_code == 200  # the first reason wins
    assert scene.state(scene.room)["ci_handovers"][0]["cancel"] == "superseded"
    ended = {**RESULT, "state": "cancelled", "exit_code": None, "reason": "superseded"}
    assert scene.report(handover, {"state": "ended", "result": ended}).status_code == 200
    assert scene.state(scene.short)["ci_handovers_out"][0] == {
        "handover_id": handover,
        "target_id": scene.room.id,
        "state": "ended",
        "result": ended,
        "started_at": scene.outbox.now(),
    }
    assert "ci_handovers" not in scene.state(scene.room)
    assert scene.released(sealed.object_id)
    assert scene.fleet.client(scene.room).get(f"/v1/device/contexts/{sealed.object_id}").status_code == 404
    assert scene.cancel(handover).status_code == 200  # an ended check keeps its result
    assert scene.report(handover, {"state": "running"}).status_code == 409
    assert scene.report(handover, {"state": "gone"}).status_code == 409


def test_a_ci_check_goes_only_to_a_device_that_announced_a_ci_area(scene: Scene) -> None:
    """A device without `ci.checks` would bounce a handed check at once (the runner reports it `gone`): the hint, the
    room request and the handover leave it out, while a test run is still handed to it."""
    scene.desk.execute("UPDATE hub.device SET features = '{}' WHERE id = %s", scene.room.id)
    task, session = scene.session()
    assert "handover_room" not in scene.state(scene.short)
    body = {"session_id": session, "memory_mib": 8192}
    assert scene.fleet.client(scene.short).post("/v1/device/ci-handovers/room", json=body).json() == {"room": False}
    sealed = scene.copy(task, session)
    assert scene.check(session, sealed)[1] == {"target": None, "replayed": False}
    assert scene.released(sealed.object_id)
    assert scene.run(session, scene.copy(task, session))[1]["handed_to"] == scene.room.id  # a test run needs no area
    scene.desk.execute("UPDATE hub.device SET features = %s WHERE id = %s", [CI_CHECKS], scene.room.id)
    assert scene.check(session, scene.copy(task, session))[1]["target"] == scene.room.id


def test_ci_handover_refusals(scene: Scene) -> None:
    task, session = scene.session()
    handover, _answer = scene.check(session, scene.copy(task, session))
    assert scene.report(handover, {"state": "running"}, device=scene.short).status_code == 403
    assert scene.cancel(handover, device=scene.room).status_code == 403
    third = scene.device()
    assert scene.report(handover, {"state": "running"}, device=third).status_code == 404
    assert scene.report(new_id(), {"state": "running"}).status_code == 404
    assert scene.cancel("not-an-id").status_code == 404
    missing = scene.report(handover, {"state": "ended"})
    assert missing.status_code == 400
    assert missing.json()["detail"]["pointers"] == ["/result"]
    assert scene.report(handover, {"state": "gone"}).status_code == 200
    assert scene.state(scene.short)["ci_handovers_out"][0]["state"] == "gone"


def test_ci_handover_replay_and_conflict(scene: Scene) -> None:
    task, session = scene.session()
    sealed = scene.copy(task, session)
    body = {"handover_id": new_id(), "session_id": session, "object_id": sealed.object_id, "memory_mib": 8192}
    assert scene.hand(body).json() == {"target": scene.room.id, "replayed": False}
    assert scene.hand(body).json() == {"target": scene.room.id, "replayed": True}
    assert scene.hand({**body, "memory_mib": 4096}).status_code == 409


def test_ci_handover_kept_by_the_source(scene: Scene) -> None:
    gate(scene.desk, False)
    task, session = scene.session()
    sealed = scene.copy(task, session)
    assert scene.check(session, sealed)[1] == {"target": None, "replayed": False}
    assert scene.released(sealed.object_id)
    assert "ci_handovers_out" not in scene.state(scene.short)


def test_ci_handover_checks_the_session_and_the_object(scene: Scene) -> None:
    task, session = scene.session()
    sealed = scene.copy(task, session)
    body = {"handover_id": new_id(), "session_id": session, "object_id": sealed.object_id, "memory_mib": 8192}
    assert scene.hand(body, device=scene.room).status_code == 403
    assert scene.hand({**body, "session_id": new_id()}).status_code == 404
    refused = scene.hand({**body, "object_id": new_id()})
    assert refused.status_code == 400
    assert refused.json()["detail"]["pointers"] == ["/object_id"]


def test_expire_ends_untaken_checks_and_keeps_old_ones_unlisted(scene: Scene) -> None:
    """KONZEPT E-66: a check that ended stays stored with its outcome; `ci_handovers_out` lists it only for
    `checks.KEEP`, an open one always."""
    task, session = scene.session()
    untaken_sealed = scene.copy(task, session)
    untaken, _answer = scene.check(session, untaken_sealed)
    ended_sealed = scene.copy(task, session)
    ended, _answer = scene.check(session, ended_sealed)
    assert scene.report(ended, {"state": "ended", "result": RESULT}).status_code == 200
    context = scene.desk.hub.app.state.hub
    assert jobs.expire(context) == 0
    old = scene.now() - checks.KEEP - timedelta(minutes=1)
    scene.desk.execute("UPDATE hub.ci_handover SET updated_at = %s", old)
    # both old: the ended one is no longer listed, the booked one still is (an open check is always listed)
    assert [item["handover_id"] for item in scene.state(scene.short)["ci_handovers_out"]] == [untaken]
    assert jobs.expire(context) == 1  # the untaken one ends gone; nothing is removed
    assert sorted(scene.desk.rows("SELECT id::text, state, outcome FROM hub.ci_handover")) == sorted(
        [(untaken, "gone", None), (ended, "ended", RESULT)]
    )
    assert scene.released(untaken_sealed.object_id)
    assert scene.released(ended_sealed.object_id)
    assert [(item["handover_id"], item["state"]) for item in scene.state(scene.short)["ci_handovers_out"]] == [
        (untaken, "gone")  # it just ended: listed for `KEEP`
    ]
    assert jobs.JOBS[0].name == "handover.expire"


def test_a_handed_run_is_listed_to_end_when_its_task_closes_or_its_session_ends(scene: Scene) -> None:
    task, session = scene.session()
    operation, _answer = scene.run(session, scene.copy(task, session))
    assert scene.step(operation, "executing", scene.room)[0][1] == "ok"
    assert "handed_runs" not in scene.state(scene.room)  # it runs: nothing to tell
    scene.desk.execute("UPDATE hub.session SET state = 'stopped' WHERE id = %s", session)
    [listed] = scene.state(scene.room)["handed_runs"]
    assert (listed["operation_id"], listed["cancel"]) == (operation, "session_ended")
    now = scene.now()
    scene.desk.execute(
        "UPDATE hub.task SET state = 'closed', closed_at = %s, status = 'completed' WHERE id = %s", now, task
    )
    [listed] = scene.state(scene.room)["handed_runs"]
    assert listed["cancel"] == "task_closed"


def test_a_handed_run_the_hub_ended_is_listed_to_end_on_the_target(scene: Scene) -> None:
    """The failover sweep ends the operation (`failed`, `device_failed`): the target still runs it and finds it with
    `cancel` for `OUT_KEEP` - `operation_ended` while the session and its task live, `session_ended` once the session
    ended, `task_closed` once its task closed; a run the target finished itself is never listed again."""
    task, session = scene.session()
    operation, _answer = scene.run(session, scene.copy(task, session))
    finished, _answer = scene.run(session, scene.copy(task, session), memory_mib=4096)
    assert scene.step(operation, "executing", scene.room)[0][1] == "ok"
    assert [status for _seq, status, _error in scene.finish(finished, session, scene.room)] == ["ok", "ok", "ok"]
    assert "handed_runs" not in scene.state(scene.room)  # one runs, one ended on the target: nothing to tell
    with scene.desk.hub.pool.connection() as connection, connection.transaction():
        assert sweep.end_operations(connection, [UUID(session)], scene.now(), Effects()) == 1
    assert scene.ops.state(operation) == "failed"
    [listed] = scene.state(scene.room)["handed_runs"]
    assert (listed["operation_id"], listed["cancel"]) == (operation, "operation_ended")  # the session lives on
    scene.desk.execute("UPDATE hub.session SET state = 'failed' WHERE id = %s", session)
    [listed] = scene.state(scene.room)["handed_runs"]
    assert (listed["operation_id"], listed["cancel"]) == (operation, "session_ended")
    scene.desk.execute(
        "UPDATE hub.task SET state = 'closed', closed_at = %s, status = 'completed' WHERE id = %s", scene.now(), task
    )
    [listed] = scene.state(scene.room)["handed_runs"]
    assert (listed["operation_id"], listed["cancel"]) == (operation, "task_closed")
    with scene.desk.hub.pool.connection() as connection:
        assert runs.listing(connection, UUID(scene.room.id), scene.now() + runs.OUT_KEEP) == []  # listed an hour


def test_only_the_run_another_party_ended_is_listed_to_end(scene: Scene) -> None:
    """Three handed runs of one live session on the target: the hub expires one that has not started
    (`operations.jobs.expire`), the session's device ends one that runs (its wait for the result ran out), the third
    runs on. Each ended one is listed alone with `operation_ended`; the one that runs is not listed."""
    task, session = scene.session()
    going, _answer = scene.run(session, scene.copy(task, session))
    expired, _answer = scene.run(session, scene.copy(task, session), memory_mib=4096)
    lost, _answer = scene.run(session, scene.copy(task, session), memory_mib=2048)
    for operation in (going, lost):
        assert scene.step(operation, "executing", scene.room)[0][1] == "ok"
    assert [item["operation_id"] for item in scene.state(scene.room)["handed_runs"]] == [expired]  # not started
    old = scene.now() - operation_jobs.ACCEPTED_LIMIT - timedelta(minutes=1)
    scene.desk.execute("UPDATE hub.operation SET decided_at = %s WHERE id = %s", old, expired)
    assert operation_jobs.expire(scene.desk.hub.app.state.hub) == 1
    assert scene.ops.state(expired) == "expired"
    [listed] = scene.state(scene.room)["handed_runs"]
    assert (listed["operation_id"], listed["cancel"]) == (expired, "operation_ended")
    seq = scene.outbox.position(scene.short) + 1
    event = scene.desk.scene.wg_event(scene.short, "operation.result", ref=lost, task=task, session=session)
    ended = {"operation_id": lost, "state": "failed", "error_code": "timeout", "retryable": False}
    given = {**ended, "result_event_id": event["header"]["id"], "at": scene.outbox.now(-0.01)}
    statuses = scene.outbox.statuses(
        scene.outbox.event(seq, event), item(seq + 1, "operation_transition", given), device=scene.short
    )
    assert [status for _seq, status, _error in statuses] == ["ok", "ok"]
    assert scene.ops.state(lost) == "failed"
    listed_now = {item["operation_id"]: item["cancel"] for item in scene.state(scene.room)["handed_runs"]}
    assert listed_now == {expired: "operation_ended", lost: "operation_ended"}  # `going` runs on: not listed
    assert scene.ops.state(going) == "executing"


def test_the_source_learns_the_start_of_a_check_and_the_end_of_a_run(scene: Scene) -> None:
    task, session = scene.session()
    handover, _answer = scene.check(session, scene.copy(task, session))
    [item] = scene.state(scene.short)["ci_handovers_out"]
    assert "started_at" not in item  # not started there
    assert scene.report(handover, {"state": "running"}).status_code == 200
    [item] = scene.state(scene.short)["ci_handovers_out"]
    assert item["started_at"] == scene.outbox.now()
    operation, _answer = scene.run(session, scene.copy(task, session))
    assert "handed_runs_out" not in scene.state(scene.short)  # it has not ended
    with scene.desk.hub.pool.connection() as connection, connection.transaction():
        sweep.end_operations(connection, [UUID(session)], scene.now(), Effects())
    assert scene.state(scene.short)["handed_runs_out"] == [
        {"operation_id": operation, "state": "failed", "error_code": "device_failed", "result_event_id": None}
    ]


def test_the_room_hint_of_a_short_device(scene: Scene) -> None:
    assert scene.state(scene.short)["handover_room"] is True
    assert "handover_room" not in scene.state(scene.room)  # not short
    scene.queue(scene.short, kind="ci")
    assert scene.state(scene.short)["handover_room"] is True  # a CI start waits as well: short for a check
    with scene.desk.hub.pool.connection() as connection:
        assert not target.short(connection, scene.short.id, scene.now())  # not for a test run
    scene.desk.online(scene.room, SHORT)
    assert "handover_room" not in scene.state(scene.short)  # nobody has room
    scene.desk.online(scene.room, ROOM)
    gate(scene.desk, False)
    assert "handover_room" not in scene.state(scene.short)  # the gate is off


def test_the_room_hint_takes_the_inputs_of_the_handover(scene: Scene) -> None:
    """The hint agrees with `checks.hand`: the candidates of the source's workgroups, the bookings, the largest size."""
    world = scene.desk.scene.world
    outside = world.device()  # an org device with room that no workgroup of S has
    world.join(scene.desk.scene.draft, outside, wgs={})
    scene.desk.execute("UPDATE hub.device SET owner_org = %s WHERE id = %s", scene.desk.org, outside.id)
    scene.desk.online(outside, ROOM)
    scene.desk.online(scene.room, SHORT)
    assert "handover_room" not in scene.state(scene.short)  # no candidate of its workgroups has room
    task, session = scene.session()
    assert scene.check(session, scene.copy(task, session))[1]["target"] is None  # nor would the handover take it
    scene.desk.online(scene.room, {**ROOM, "memory_free_mib": 16384})
    assert "handover_room" not in scene.state(scene.short)  # no room for the largest VM (12 packages, 24576 MiB)
    scene.desk.online(scene.room, {**ROOM, "memory_free_mib": 30000})
    assert scene.state(scene.short)["handover_room"] is True
    scene.desk.execute("UPDATE hub.device SET kind = 'platform', owner_org = NULL WHERE id = %s", scene.room.id)
    assert "handover_room" not in scene.state(scene.short)  # S is an organization's own: only its devices count
    scene.desk.execute(
        "UPDATE hub.device SET kind = 'org', owner_org = %s WHERE id = %s", scene.desk.org, scene.room.id
    )
    assert scene.state(scene.short)["handover_room"] is True
    assert scene.check(session, scene.copy(task, session))[1]["target"] == scene.room.id  # 8192 of 30000 booked
    assert "handover_room" not in scene.state(scene.short)  # the booking leaves less than the largest size
    scene.desk.execute("UPDATE hub.ci_handover SET state = 'running'")  # it started: the booking ends
    assert scene.state(scene.short)["handover_room"] is True
    scene.desk.execute(
        "INSERT INTO hub.wg_placement (wg_id, device_id, set_by, set_at) VALUES (%s, %s, %s, %s)",
        scene.desk.wg,
        scene.short.id,
        scene.desk.scene.writer.id,
        scene.now(),
    )
    # a default device stored before rule E-78 is never applied: the workgroup's tasks still go elsewhere
    assert scene.state(scene.short)["handover_room"] is True
    # a platform device as the source: no organization's own devices to keep to, every other candidate counts
    scene.desk.execute("UPDATE hub.device SET kind = 'platform', owner_org = NULL WHERE id = %s", scene.short.id)
    assert scene.state(scene.short)["handover_room"] is True
    # ... and without any other candidate the source has no room to hand over to
    scene.desk.execute("UPDATE hub.wg_device SET unassigned_seq = 99 WHERE device_id = %s", scene.room.id)
    assert "handover_room" not in scene.state(scene.short)


def test_the_room_request_answers_like_the_handover_and_writes_nothing(scene: Scene) -> None:
    """`POST /v1/device/ci-handovers/room`: the plan of the handover for the owner's session, no write and no audit row
    of its own."""
    task, session = scene.session()

    def room(memory_mib: int = 8192, device: Actor | None = None, session_id: str = session) -> Any:
        body = {"session_id": session_id, "memory_mib": memory_mib}
        return scene.fleet.client(device or scene.short).post("/v1/device/ci-handovers/room", json=body)

    def audits() -> Any:
        return scene.desk.rows("SELECT action, result FROM hub.audit ORDER BY seq")

    before = audits()
    assert room().json() == {"room": True}
    assert room(40000).json() == {"room": True}
    assert room(40001).json() == {"room": False}  # more than B has free
    assert room(device=scene.room).status_code == 403  # the session runs on S
    assert room(session_id=new_id()).status_code == 404
    scene.desk.execute("UPDATE hub.task SET placement_device_id = %s WHERE id = %s", scene.short.id, task)
    assert room().json() == {"room": True}  # a stored choice binds nothing (an operator's: the test below)
    scene.desk.execute("UPDATE hub.task SET placement_device_id = NULL WHERE id = %s", task)
    scene.desk.execute("DELETE FROM hub.device_vm_queue WHERE device_id = %s", scene.short.id)
    assert room().json() == {"room": False}  # not short
    scene.queue(scene.short)
    gate(scene.desk, False)
    assert room().json() == {"room": False}  # the gate is off
    gate(scene.desk, True)
    # the route writes no row of its own; the pipeline's generic rows of ADR-063 are windowed: one `request.write` for
    # seven answers, one `request.refused` per refusal
    generic = [("request.write", "ok"), ("request.refused", "denied"), ("request.refused", "denied")]
    assert audits()[len(before) :] == generic
    assert not scene.desk.rows("SELECT 1 FROM hub.ci_handover")  # and nothing was booked
    sealed = scene.copy(task, session)  # the handover agrees with the last answer
    assert scene.check(session, sealed)[1]["target"] == scene.room.id


def test_a_task_placed_on_the_short_device_by_hand_is_handed_over_as_well(scene: Scene) -> None:
    """Rule E-78 point 6: a device an operator chose for the task binds none of its work; its test run goes to the
    device with room like every other."""
    task, session = scene.session()
    operator_choice(scene.desk, scene.fleet, task, scene.short.id)
    assert scene.state(scene.short)["handover_room"] is True
    sealed = scene.copy(task, session)
    assert scene.check(session, sealed)[1]["target"] == scene.room.id
