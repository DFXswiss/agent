"""A stopped placed work VM keeps its disk (ML-18, `agent_hub.workplace.store` "A stopped VM keeps its disk", the body
`{placement_id, action}` of `POST /v1/device/work-placements/cancel`; the job `workplace.kept`): the source stops the VM
and starts it again on the same device, never elsewhere and never with a new disk, until its time ran out or nobody
needs it any more.

The scene of `test_work_start_placed.py`: the work VMs of the full device `A` are placed on `B` and started through the
real routes.
"""

from __future__ import annotations

from datetime import datetime, timedelta
from types import SimpleNamespace
from typing import Any
from uuid import UUID, uuid4

import pytest

from agent_hub.crypto.encoding import format_time
from agent_hub.scheduler import diskroom, occupancy
from agent_hub.workplace import jobs, routes, store
from agent_hub.workplace.store import ATTEMPT_LEASE, EXPIRED, REASON_LOST, SOURCE_FORGOT, SWITCHED_OFF, TARGET_OFFLINE
from tests.platform.hub.capacity.test_moves import Moves
from tests.platform.hub.capacity.test_placements_held import held, later
from tests.platform.hub.capacity.test_work_start_placed import (
    CANCEL,
    FULL,
    ROOMY,
    STATE,
    placements,
    poll,
    report,
    scene,
    switched_off,
    switches,
)
from tests.platform.hub.capacity.test_work_start_placed_switched_off import OFF, ON, _context, _placed, _running
from tests.platform.hub.orgs.support import Actor

__all__ = ["scene", "switches"]

DAY = timedelta(hours=24)
LEASE_S = int(ATTEMPT_LEASE.total_seconds())


def asked(scene: Moves, action: str, placement: str, device: Actor | None = None) -> Any:
    client = scene.fleet.client(device or scene.short)
    return client.post(CANCEL, json={"placement_id": placement, "action": action})


def act(scene: Moves, action: str, placement: str) -> tuple[str, str | None, str | None]:
    """The answer of a stop or a resume: state, `kept_until` and reason."""
    response = asked(scene, action, placement)
    assert response.status_code == 200, response.text
    answer = response.json()
    assert sorted(answer) == ["kept_until", "reason", "state"]
    return answer["state"], answer["kept_until"], answer["reason"]


def stopped(scene: Moves) -> tuple[str, str, str]:
    """A session whose placed VM is stopped: the session, the placement and until when the disk is kept."""
    session, placement = _running(scene)
    state, kept_until, reason = act(scene, "stop", placement)
    assert (state, reason) == ("stopped", None)
    assert kept_until is not None
    return session, placement, kept_until


def online(scene: Moves, seconds: float = 0) -> None:
    """`seconds` later both devices are online."""
    scene.desk.hub.clock.advance(seconds)
    scene.desk.online(scene.short, FULL)
    scene.desk.online(scene.room, ROOMY)


def orders(scene: Moves) -> list[tuple[str, str, str | None]]:
    listed = scene.fleet.client(scene.room).get(STATE).json()["work_placements"]
    return [(item["placement_id"], item["state"], item.get("kept_until")) for item in listed]


def polled(scene: Moves, session: str) -> tuple[str, str | None]:
    answer = poll(scene, session)
    return answer["placement_state"], answer["reason"]


def row(scene: Moves, placement: str, columns: str) -> tuple[Any, ...]:
    [found] = scene.desk.rows(f"SELECT {columns} FROM hub.work_placement WHERE id = %s", placement)
    return tuple(found)


def end_session(scene: Moves, session: str) -> None:
    scene.desk.execute("UPDATE hub.session SET state = 'stopping' WHERE id = %s", session)


def close_task(scene: Moves, session: str) -> None:
    scene.desk.execute(
        "UPDATE hub.task SET state = 'closed', closed_at = %s"
        " WHERE id = (SELECT task_id FROM hub.session WHERE id = %s)",
        scene.now(),
        session,
    )


GONE = {"task_closed": close_task, "session_ended": end_session}


def test_a_stop_ends_the_vm_and_keeps_its_disk_for_24_hours(scene: Moves, monkeypatch: pytest.MonkeyPatch) -> None:
    """The placement stays on its target with `kept_until`: both devices see it stopped, and a target that still
    reports the VM alive is told so. A repeated stop does not renew the time."""
    session, placement = _running(scene)
    hinted: list[tuple[UUID, str]] = []
    monkeypatch.setattr(routes, "hint", lambda device, kind: hinted.append((device, kind)))
    until = format_time(scene.now() + DAY)
    assert act(scene, "stop", placement) == ("stopped", until, None)
    assert hinted == [(UUID(scene.room.id), "reconcile")]
    assert orders(scene) == [(placement, "stopped", until)]
    assert polled(scene, session) == ("stopped", None)
    assert report(scene, scene.room, placement, "alive").json() == {"state": "stopped"}
    online(scene, 3600)
    assert act(scene, "stop", placement) == ("stopped", until, None)
    assert placements(scene, session) == [(scene.room.id, "stopped", None)]


def test_the_decision_of_the_target_sets_how_long_the_disk_is_kept(scene: Moves) -> None:
    """As for a stopped VM of the device itself: `idle.workvm_keep_stopped_s` of the device that has the disk."""
    _session, placement = _running(scene)
    for device, seconds in ((scene.room, 7200), (scene.short, 600)):
        scene.desk.execute(
            "INSERT INTO hub.device_decision (id, device_id, field, value, updated_at) VALUES (%s, %s, %s, %s, %s)",
            uuid4(),
            device.id,
            store.KEEP_FIELD,
            str(seconds),
            scene.now(),
        )
    assert act(scene, "stop", placement)[1] == format_time(scene.now() + timedelta(seconds=7200))


def test_a_resume_starts_the_kept_disk_on_the_same_device(scene: Moves) -> None:
    """Hours later, longer than any lease: the target gets the placement back with `kept_until`, the mark of a resume,
    until the VM runs. The next stop begins a new time; the overwritten values stay in the history (rule E-66)."""
    session, placement, until = stopped(scene)
    began = row(scene, placement, "accepted_at, started_at")
    online(scene, 5 * 3600)
    assert act(scene, "resume", placement) == ("placed", until, None)
    assert act(scene, "resume", placement) == ("placed", until, None)  # asked twice: one resume
    assert orders(scene) == [(placement, "placed", until)]
    assert polled(scene, session) == ("placed", None)
    assert report(scene, scene.room, placement, "accepted").json() == {"state": "accepted"}
    assert orders(scene) == [(placement, "accepted", until)]
    assert report(scene, scene.room, placement, "started").json() == {"state": "running"}
    assert orders(scene) == [(placement, "running", None)]
    assert polled(scene, session) == ("running", None)
    assert act(scene, "resume", placement) == ("running", None, None)
    assert row(scene, placement, "accepted_at, started_at") == began
    assert row(scene, placement, "resumed_at") == (scene.now(),)
    assert placements(scene, session) == [(scene.room.id, "running", None)]
    assert act(scene, "stop", placement)[1] == format_time(scene.now() + DAY)
    history = (
        "SELECT (old_values ->> 'kept_until')::timestamptz FROM hub.row_history WHERE table_name = 'work_placement'"
        " AND row_key ->> 'id' = %s AND old_values ->> 'kept_until' IS NOT NULL"
    )
    assert [format_time(found[0]) for found in scene.desk.rows(history, placement)] == [until]


@pytest.mark.parametrize("state", ["placed", "accepted"])
def test_a_refused_resume_leaves_the_disk_where_it_is(
    scene: Moves, monkeypatch: pytest.MonkeyPatch, state: str
) -> None:
    """The target has no room now: the VM stays stopped with the reason and its first time, the source learns it at
    once, and the start goes to no other device."""
    session, placement, until = stopped(scene)
    online(scene, 60)
    assert act(scene, "resume", placement)[0] == "placed"
    if state == "accepted":
        assert report(scene, scene.room, placement, "accepted").json() == {"state": "accepted"}
    hinted: list[tuple[UUID, str]] = []
    monkeypatch.setattr(routes, "hint", lambda device, kind: hinted.append((device, kind)))
    assert report(scene, scene.room, placement, "refused", "no_room").json() == {"state": "stopped"}
    assert hinted == [(UUID(scene.short.id), "reconcile")]
    assert polled(scene, session) == ("stopped", "no_room")
    assert orders(scene) == [(placement, "stopped", until)]
    assert placements(scene, session) == [(scene.room.id, "stopped", "no_room")]
    assert act(scene, "resume", placement) == ("placed", until, None)  # a later try


@pytest.mark.parametrize("state", ["placed", "accepted"])
def test_a_resume_whose_target_falls_silent_is_stopped_again(scene: Moves, state: str) -> None:
    session, placement, until = stopped(scene)
    assert act(scene, "resume", placement)[0] == "placed"
    if state == "accepted":
        assert report(scene, scene.room, placement, "accepted").json() == {"state": "accepted"}
    later(scene, LEASE_S + 1)
    assert polled(scene, session) == ("stopped", REASON_LOST)
    assert row(scene, placement, "ended_at") == (None,)
    assert orders(scene) == [(placement, "stopped", until)]
    if state == "accepted":  # its VM boots after all: it is told to stop it
        assert report(scene, scene.room, placement, "started").json() == {"state": "stopped"}


def test_a_resume_reports_on_past_the_time_of_its_ticket(scene: Moves) -> None:
    """The ticket closed at the first start and is not renewed, so its old time says nothing about a resume."""
    _session, placement, _until = stopped(scene)
    online(scene, 3600)
    assert act(scene, "resume", placement)[0] == "placed"
    assert report(scene, scene.room, placement, "alive").json() == {"state": "placed"}


def test_a_target_that_is_not_online_is_answered_at_once(scene: Moves) -> None:
    session, placement, until = stopped(scene)
    scene.desk.offline(scene.room)
    assert act(scene, "resume", placement) == ("stopped", until, TARGET_OFFLINE)
    assert placements(scene, session) == [(scene.room.id, "stopped", None)]
    online(scene, 3600)
    assert act(scene, "resume", placement) == ("placed", until, None)


def test_a_stop_of_a_resume_keeps_the_first_time(scene: Moves) -> None:
    session, placement, until = stopped(scene)
    online(scene, 3600)
    assert act(scene, "resume", placement)[0] == "placed"
    assert act(scene, "stop", placement) == ("stopped", until, None)
    assert polled(scene, session) == ("stopped", None)


def test_a_vm_lost_before_its_stop_is_lost(scene: Moves) -> None:
    _session, placement = _running(scene)
    later(scene, LEASE_S + 1)
    assert act(scene, "stop", placement) == ("lost", None, REASON_LOST)


@pytest.mark.parametrize("action", ["stop", "resume"])
def test_only_the_source_stops_and_resumes_a_vm_that_ran(scene: Moves, action: str) -> None:
    _session, placement = _running(scene)
    assert asked(scene, action, placement, scene.room).status_code == 404
    release = {"placement_id": placement, "reason": "released"}
    assert scene.fleet.client(scene.short).post(CANCEL, json=release).json() == {"state": "cancelled"}
    assert act(scene, action, placement) == ("cancelled", None, "released")
    session, unstarted = _placed(scene)
    refused = asked(scene, action, unstarted)
    assert (refused.status_code, refused.json()["error"]) == (400, "request_invalid")
    assert [found[1] for found in placements(scene, session)] == ["placed"]


def test_the_release_and_the_loss_of_the_disk_end_a_stopped_vm(scene: Moves) -> None:
    session, placement, _until = stopped(scene)
    release = {"placement_id": placement, "reason": "released"}
    assert scene.fleet.client(scene.short).post(CANCEL, json=release).json() == {"state": "cancelled"}
    other_session, other, _until = stopped(scene)
    assert orders(scene) == [(other, "stopped", _until)]
    assert report(scene, scene.room, other, "ended", "volume_lost").json() == {"state": "ended"}
    assert orders(scene) == []
    assert placements(scene, session) == [(scene.room.id, "cancelled", "released")]
    assert placements(scene, other_session) == [(scene.room.id, "ended", "volume_lost")]
    assert act(scene, "resume", other)[::2] == ("ended", "volume_lost")


def test_the_job_ends_a_kept_disk_after_its_time_also_on_an_offline_target(
    scene: Moves, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Not one second earlier; the target, offline all the time, finds it gone from its orders when it comes back."""
    hinted: list[tuple[UUID, str]] = []
    monkeypatch.setattr(jobs, "hint", lambda device, kind: hinted.append((device, kind)))
    session, placement, _until = stopped(scene)
    scene.desk.offline(scene.room)
    later(scene, DAY.total_seconds() - 1)
    assert jobs.kept(_context(scene, ON)) == 0
    assert placements(scene, session) == [(scene.room.id, "stopped", None)]
    later(scene, 1)
    assert jobs.kept(_context(scene, ON)) == 1
    assert hinted == [(UUID(scene.room.id), "reconcile")]
    assert placements(scene, session) == [(scene.room.id, "cancelled", EXPIRED)]
    assert jobs.kept(_context(scene, ON)) == 0
    online(scene)
    assert orders(scene) == []
    assert report(scene, scene.room, placement, "alive").json() == {"state": "cancelled"}
    assert polled(scene, session) == ("cancelled", EXPIRED)


@pytest.mark.parametrize("gone", list(GONE))
def test_the_job_ends_a_kept_disk_nobody_needs(scene: Moves, gone: str) -> None:
    session, _placement, _until = stopped(scene)
    other, _running_one = _running(scene)
    GONE[gone](scene, session)
    GONE[gone](scene, other)  # a running VM is ended by its target's next report (`source_gone`), not by this job
    assert jobs.kept(_context(scene, ON)) == 1
    assert placements(scene, session) == [(scene.room.id, "cancelled", gone)]
    assert placements(scene, other) == [(scene.room.id, "running", None)]


def test_the_job_ends_a_resume_only_once_its_target_is_silent(scene: Moves) -> None:
    """The time runs out while the target starts the disk: the start goes on; with its lease gone for a whole lease the
    disk goes."""
    session, placement, _until = stopped(scene)
    online(scene, DAY.total_seconds() - 10)
    assert act(scene, "resume", placement)[0] == "placed"
    later(scene, 2 * LEASE_S - 1)
    assert jobs.kept(_context(scene, ON)) == 0
    later(scene, 1)
    assert jobs.kept(_context(scene, ON)) == 1
    assert placements(scene, session) == [(scene.room.id, "cancelled", EXPIRED)]


def test_the_job_works_in_bounded_steps_and_skips_a_held_ticket(scene: Moves, monkeypatch: pytest.MonkeyPatch) -> None:
    sessions = [stopped(scene)[0] for _ in range(3)]
    later(scene, DAY.total_seconds())
    monkeypatch.setattr(jobs, "STEP", 1)
    monkeypatch.setattr(jobs, "PASS_STEPS", 1)
    with scene.desk.hub.pool.connection() as other, other.transaction():
        other.execute("SELECT 1 FROM hub.work_start WHERE session_id = %s FOR UPDATE", (sessions[0],))
        assert jobs.kept(_context(scene, ON)) == 1
    assert [placements(scene, session)[0][1] for session in sessions] == ["stopped", "cancelled", "stopped"]
    monkeypatch.setattr(jobs, "PASS_STEPS", 5)
    assert jobs.kept(_context(scene, ON)) == 2


@pytest.mark.parametrize("why", [*GONE, EXPIRED, SWITCHED_OFF])
def test_a_resume_of_a_disk_kept_no_longer_ends_it(scene: Moves, why: str) -> None:
    """The source does not have to wait for the job, and gets no VM that would end at once."""
    session, placement, until = stopped(scene)
    if why in GONE:
        GONE[why](scene, session)
    if why == EXPIRED:
        online(scene, DAY.total_seconds())
    if why == SWITCHED_OFF:
        with switched_off(scene):
            assert act(scene, "resume", placement) == ("cancelled", until, why)
    assert act(scene, "resume", placement) == ("cancelled", until, why)
    assert placements(scene, session) == [(scene.room.id, "cancelled", why)]


@pytest.mark.parametrize("gone", list(GONE))
def test_a_stop_for_a_session_that_ended_keeps_nothing(scene: Moves, gone: str) -> None:
    session, placement = _running(scene)
    GONE[gone](scene, session)
    assert act(scene, "stop", placement) == ("cancelled", None, gone)


def test_a_hub_switched_off_ends_every_kept_disk(scene: Moves) -> None:
    """Stopped or being resumed, whose ticket's time says nothing; the job of the kept disks runs no statement then."""
    still, _placement, _until = stopped(scene)
    resumed, placement, _until = stopped(scene)
    assert act(scene, "resume", placement)[0] == "placed"
    assert jobs.kept(SimpleNamespace(pool=None, clock=None, config=SimpleNamespace(features=OFF))) == 0
    with switched_off(scene):
        assert jobs.switched_off(_context(scene, OFF)) == 2
        for session in (still, resumed):
            assert placements(scene, session) == [(scene.room.id, "cancelled", SWITCHED_OFF)]
        assert orders(scene) == []


def test_the_list_of_the_source_counts_a_kept_disk_like_a_running_vm(scene: Moves) -> None:
    """Named it stays; a stopped VM and one being resumed that two lists do not name end `source_forgot`."""
    named_session, named, _until = stopped(scene)
    session, forgotten, _until = stopped(scene)
    resumed_session, resumed, _until = stopped(scene)
    assert act(scene, "resume", resumed)[0] == "placed"
    assert held(scene, named) == []
    later(scene)
    assert sorted(held(scene, named)) == sorted([forgotten, resumed])
    assert placements(scene, named_session) == [(scene.room.id, "stopped", None)]
    for ended in (session, resumed_session):
        assert placements(scene, ended) == [(scene.room.id, "cancelled", SOURCE_FORGOT)]


def test_a_stopped_vm_takes_disk_but_no_ram_and_no_cpu(scene: Moves) -> None:
    """Right after its start its disk is in no measurement of the target yet: it stays promised over the stop, its RAM
    does not. Later the measurement holds the disk; a resume promises both anew until the next measurement."""

    def promised(measured: datetime) -> tuple[int, int, int]:
        scene.desk.execute(
            "UPDATE hub.device SET updated_at = %s, capacity = capacity - 'disk_measured_s' WHERE id = %s",
            measured,
            scene.room.id,
        )
        # `occupancy.COUNTS` compares the leases with the database's own time
        scene.desk.execute(
            "UPDATE hub.work_placement SET expires_at = now() + interval '1 hour' WHERE id = %s", placement
        )
        with scene.desk.hub.pool.connection() as connection, connection.transaction():
            found = diskroom.reservations(connection, [scene.room.id], scene.now())[scene.room.id]
            busy = occupancy.counts(connection, [scene.room.id], locked=False)[scene.room.id]
        return found.work_mib, found.work_memory_mib, busy

    before = scene.now() - timedelta(seconds=30)
    _session, placement = _running(scene)
    disk, memory = row(scene, placement, "disk_mib, memory_mib")
    charged = diskroom.start_mib(disk)
    assert promised(before) == (charged, memory, 1)
    assert act(scene, "stop", placement)[0] == "stopped"
    assert promised(before) == (charged, 0, 0)
    online(scene, 1200)
    measured = scene.now() - timedelta(seconds=30)
    assert promised(measured) == (0, 0, 0)
    assert act(scene, "resume", placement)[0] == "placed"
    assert promised(measured) == (charged, memory, 0)
    assert report(scene, scene.room, placement, "accepted").json() == {"state": "accepted"}
    assert promised(measured) == (charged, memory, 1)
