"""No stopped placed work VM stays (ADR-5898 step 3, rule E-112 point 2, `agent_hub.workplace.store` "No stopped VM
stays", the body `{placement_id, action}` of `POST /v1/device/work-placements/cancel`; the job `workplace.kept`): a stop
ends the placement, the target's orders name it no more, so the target deletes the VM with its disk. What a hub before
that change left `stopped`, or was resuming, ends as well, whoever speaks first - also when nobody does.

The scene of `test_work_start_placed.py`: the work VMs of the full device `A` are placed on `B` and started through the
real routes. The rows of the former hub are written by the test (`left`): the hub of today makes none.
"""

from __future__ import annotations

from collections.abc import Callable, Iterator
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from datetime import datetime, timedelta
from types import SimpleNamespace
from typing import Any
from uuid import UUID

import pytest

from agent_hub.crypto.encoding import format_time
from agent_hub.db.pool import transaction
from agent_hub.device.runner_version import KEPT_DISK_VERSION
from agent_hub.scheduler import diskroom, occupancy
from agent_hub.workplace import jobs, routes
from agent_hub.workplace.store import (
    ATTEMPT_LEASE,
    EXPIRED,
    REASON_LOST,
    RESUME_WITHIN,
    SOURCE_FORGOT,
    START_TIMEOUT,
    SWITCHED_OFF,
    TARGET_OUTDATED,
)
from tests.platform.hub.capacity.test_moves import Moves, _examined
from tests.platform.hub.capacity.test_placements_held import held, later, standing
from tests.platform.hub.capacity.test_work_start_placed import (
    CANCEL,
    FULL,
    REPORT,
    ROOMY,
    STATE,
    placements,
    poll,
    runs,
    scene,
    switched_off,
    switches,
)
from tests.platform.hub.capacity.test_work_start_placed_switched_off import OFF, ON, _context, _placed, _running
from tests.platform.hub.capacity.test_work_start_placed_timing import _first_rows, _waiting
from tests.platform.hub.orgs.support import Actor

__all__ = ["scene", "switches"]

DAY = timedelta(hours=24)
LEASE_S = int(ATTEMPT_LEASE.total_seconds())
WITHIN_S = int(RESUME_WITHIN.total_seconds())
ANSWERED_S = 20
"""Ends a test whose request waits for a lock the test holds: no bound of the request's time."""


def attempt(scene: Moves, placement: str) -> str | None:
    """The newest attempt, as both devices learn it: `resumed_at` of the placement."""
    [found] = row(scene, placement, "resumed_at")
    return None if found is None else format_time(found)


def asked(
    scene: Moves, action: str, placement: str, device: Actor | None = None, *, resumed_at: str | None = None
) -> Any:
    client = scene.fleet.client(device or scene.short)
    return client.post(CANCEL, json={"placement_id": placement, "action": action, "resumed_at": resumed_at})


def act(scene: Moves, action: str, placement: str) -> tuple[str, str | None]:
    """The answer of a stop or a resume of the newest attempt: state and reason."""
    return late(scene, action, placement, attempt(scene, placement))


def late(scene: Moves, action: str, placement: str, resumed_at: str | None) -> tuple[str, str | None]:
    """The answer of a stop or a resume that names the attempt `resumed_at`."""
    response = asked(scene, action, placement, resumed_at=resumed_at)
    assert response.status_code == 200, response.text
    answer = response.json()
    assert sorted(answer) == ["kept_until", "reason", "resumed_at", "state"]
    assert answer["resumed_at"] == attempt(scene, placement)
    return answer["state"], answer["reason"]


def report(scene: Moves, device: Actor, placement: str, event: str, reason: str | None = None) -> Any:
    """The target's report of the newest attempt."""
    return reported(scene, device, placement, event, attempt(scene, placement), reason=reason)


def reported(
    scene: Moves, device: Actor, placement: str, event: str, resumed_at: str | None, *, reason: str | None = None
) -> Any:
    body = {"placement_id": placement, "event": event, "reason": reason, "resumed_at": resumed_at}
    return scene.fleet.client(device).post(REPORT, json=body)


def left(scene: Moves, state: str = "stopped") -> tuple[str, str, str]:
    """A placement as the hub before ADR-5898 step 3 left it: `stopped` with its disk kept for a day, or `placed` or
    `accepted` as the resume of that disk, begun now. The session, the placement and its `kept_until`."""
    session, placement = _running(scene)
    now = scene.now()
    resumed = None if state == "stopped" else now
    scene.desk.execute(
        "UPDATE hub.work_placement SET state = %s, kept_until = %s, resumed_at = %s, expires_at = %s WHERE id = %s",
        state,
        now + DAY,
        resumed,
        now + ATTEMPT_LEASE,
        placement,
    )
    return session, placement, format_time(now + DAY)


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


def hints(monkeypatch: pytest.MonkeyPatch, module: Any) -> list[tuple[UUID, str]]:
    found: list[tuple[UUID, str]] = []
    monkeypatch.setattr(module, "hint", lambda device, kind: found.append((device, kind)))
    return found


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


# -- a stop ends the placement -----------------------------------------------------------------------------------------


def test_a_stop_ends_the_placement_and_its_target_deletes_the_vm(scene: Moves, monkeypatch: pytest.MonkeyPatch) -> None:
    """The target is told at once and its orders name the placement no more, which is its word to delete the VM with
    the disk; a target that still reports the VM alive learns the same. A repeated stop answers the same end."""
    session, placement = _running(scene)
    hinted = hints(monkeypatch, routes)
    assert act(scene, "stop", placement) == ("cancelled", "stopped")
    assert hinted == [(UUID(scene.room.id), "reconcile")]
    assert orders(scene) == []
    assert polled(scene, session) == ("cancelled", "stopped")
    assert report(scene, scene.room, placement, "alive").json() == {"state": "cancelled"}
    assert act(scene, "stop", placement) == ("cancelled", "stopped")
    assert row(scene, placement, "kept_until, ended_at") == (None, scene.now())
    assert placements(scene, session) == [(scene.room.id, "cancelled", "stopped")]


def test_a_target_that_was_offline_at_the_stop_finds_the_placement_gone(scene: Moves) -> None:
    _session, placement = _running(scene)
    scene.desk.offline(scene.room)
    assert act(scene, "stop", placement) == ("cancelled", "stopped")
    online(scene, 3600)
    assert orders(scene) == []
    assert report(scene, scene.room, placement, "ended").json() == {"state": "cancelled"}


def test_the_next_command_after_a_stop_is_a_new_start(scene: Moves) -> None:
    """A new ticket of the same session gets a new placement: nothing of the stopped VM is taken up again."""
    session, placement = _running(scene)
    assert act(scene, "stop", placement)[0] == "cancelled"
    online(scene)
    answer = poll(scene, session, 2)
    assert (answer["state"], answer["placement_state"]) == ("placed", "placed")
    assert answer["placement_id"] != placement
    assert orders(scene) == [(answer["placement_id"], "placed", None)]


@pytest.mark.parametrize("gone", list(GONE))
def test_a_stop_for_a_session_that_ended_names_that_end(scene: Moves, gone: str) -> None:
    session, placement = _running(scene)
    GONE[gone](scene, session)
    assert act(scene, "stop", placement) == ("cancelled", gone)


def test_a_vm_lost_before_its_stop_is_lost(scene: Moves) -> None:
    _session, placement = _running(scene)
    later(scene, LEASE_S + 1)
    assert act(scene, "stop", placement) == ("lost", REASON_LOST)


@pytest.mark.parametrize("action", ["stop", "resume"])
def test_only_the_source_stops_and_resumes_a_vm_that_ran(scene: Moves, action: str) -> None:
    _session, placement = _running(scene)
    assert asked(scene, action, placement, scene.room).status_code == 404
    release = {"placement_id": placement, "reason": "released"}
    assert scene.fleet.client(scene.short).post(CANCEL, json=release).json() == {"state": "cancelled"}
    assert act(scene, action, placement) == ("cancelled", "released")
    session, unstarted = _placed(scene)
    refused = asked(scene, action, unstarted)
    assert (refused.status_code, refused.json()["error"]) == (400, "request_invalid")
    assert [found[1] for found in placements(scene, session)] == ["placed"]


def test_a_resume_of_a_running_vm_changes_nothing(scene: Moves) -> None:
    _session, placement = _running(scene)
    assert act(scene, "resume", placement) == ("running", None)
    assert orders(scene) == [(placement, "running", None)]


# -- the target asks for the end ---------------------------------------------------------------------------------------


@pytest.mark.parametrize(("event", "reason"), [("ending", "idle"), ("ending", "restart"), ("stopped", "restart")])
def test_a_vm_its_target_serves_no_more_ends_by_its_report(
    scene: Moves, monkeypatch: pytest.MonkeyPatch, event: str, reason: str
) -> None:
    """An idle VM, one a restart left, and the report `stopped` of an older runner: the hub ends the placement, the
    source is told, and a stop or a resume that comes later finds it ended."""
    session, placement = _running(scene)
    hinted = hints(monkeypatch, routes)
    assert report(scene, scene.short, placement, event, reason).status_code == 404
    assert report(scene, scene.room, placement, event, reason).json() == {"state": "ended"}
    assert hinted == [(UUID(scene.short.id), "reconcile")]
    for again in (event, "ended"):  # the answer was lost, and then the disk is gone
        assert report(scene, scene.room, placement, again, "idle").json() == {"state": "ended"}
    for action in ("stop", "resume"):
        assert act(scene, action, placement) == ("ended", reason)
    assert orders(scene) == []
    assert placements(scene, session) == [(scene.room.id, "ended", reason)]


@pytest.mark.parametrize("event", ["stopped", "ending"])
@pytest.mark.parametrize("gone", list(GONE))
def test_the_end_asked_for_a_session_that_ended_names_that_end(scene: Moves, gone: str, event: str) -> None:
    session, placement = _running(scene)
    GONE[gone](scene, session)
    assert report(scene, scene.room, placement, event, "restart").json() == {"state": "cancelled"}
    assert placements(scene, session) == [(scene.room.id, "cancelled", gone)]


@pytest.mark.parametrize("state", ["placed", "accepted"])
@pytest.mark.parametrize("resumed", [False, True], ids=["first-start", "resume"])
def test_a_start_that_goes_on_is_neither_stopped_nor_ended_by_its_target(
    scene: Moves, state: str, resumed: bool
) -> None:
    """A start that does not succeed is `refused`; to `ending` the hub says that no VM ran."""
    if resumed:
        session, placement, _until = left(scene, state)
    else:
        session, placement = _placed(scene)
        if state == "accepted":
            assert report(scene, scene.room, placement, "accepted").json() == {"state": "accepted"}
    before = row(scene, placement, "state, reason, kept_until, expires_at, ended_at")
    refused = report(scene, scene.room, placement, "stopped", "restart")
    assert (refused.status_code, refused.json()["error"]) == (400, "request_invalid")
    assert report(scene, scene.short, placement, "stopped", "restart").status_code == 404
    assert report(scene, scene.room, placement, "ending", "restart").json() == {"state": state}
    assert row(scene, placement, "state, reason, kept_until, expires_at, ended_at") == before
    assert placements(scene, session) == [(scene.room.id, state, None)]


# -- what the hub before left stopped ----------------------------------------------------------------------------------


@pytest.mark.parametrize("switch", [ON, OFF], ids=["on", "off"])
def test_the_job_ends_every_placement_that_is_still_stopped(
    scene: Moves, monkeypatch: pytest.MonkeyPatch, switch: Any
) -> None:
    """At its first pass, long before the time of the disk, also on a target that is offline: it finds the placement
    gone from its orders when it comes back. While the switch is off the other job does it."""
    session, placement, until = left(scene)
    assert orders(scene) == [(placement, "stopped", until)]
    scene.desk.offline(scene.room)
    hinted = hints(monkeypatch, jobs)
    passes, reason = (jobs.kept, EXPIRED) if switch is ON else (jobs.switched_off, SWITCHED_OFF)
    assert passes(_context(scene, switch)) == 1
    assert hinted == [(UUID(scene.room.id), "reconcile")]
    assert placements(scene, session) == [(scene.room.id, "cancelled", reason)]
    assert passes(_context(scene, switch)) == 0
    online(scene)
    assert orders(scene) == []
    assert report(scene, scene.room, placement, "alive").json() == {"state": "cancelled"}
    assert polled(scene, session) == ("cancelled", reason)


def test_the_job_of_the_stopped_placements_runs_no_statement_while_the_switch_is_off() -> None:
    assert jobs.kept(SimpleNamespace(pool=None, clock=None, config=SimpleNamespace(features=OFF))) == 0


@pytest.mark.parametrize("gone", list(GONE))
def test_the_job_ends_a_stopped_placement_without_its_session_or_task(scene: Moves, gone: str) -> None:
    session, _placement, _until = left(scene)
    other, _running_one = _running(scene)
    GONE[gone](scene, session)
    GONE[gone](scene, other)  # a running VM is ended by its target's next report (`source_gone`), not by this job
    assert jobs.kept(_context(scene, ON)) == 1
    assert placements(scene, session) == [(scene.room.id, "cancelled", gone)]
    assert placements(scene, other) == [(scene.room.id, "running", None)]


@pytest.mark.parametrize("action", ["stop", "resume"])
def test_a_request_of_the_source_ends_a_stopped_placement(scene: Moves, action: str) -> None:
    """An older source that needs the VM again takes the end and asks for a new one; no target gets an order."""
    session, placement, _until = left(scene)
    for _ in range(2):  # the answer may be lost
        assert act(scene, action, placement) == ("cancelled", EXPIRED)
    assert orders(scene) == []
    assert placements(scene, session) == [(scene.room.id, "cancelled", EXPIRED)]


@pytest.mark.parametrize("event", ["alive", "started", "accepted", "refused", "stopped", "ending"])
def test_a_report_of_the_target_ends_a_stopped_placement(scene: Moves, event: str) -> None:
    session, placement, _until = left(scene)
    assert report(scene, scene.room, placement, event, "restart").json() == {"state": "cancelled"}
    assert placements(scene, session) == [(scene.room.id, "cancelled", EXPIRED)]


def test_the_release_and_the_loss_of_the_disk_end_a_stopped_placement(scene: Moves) -> None:
    session, placement, _until = left(scene)
    release = {"placement_id": placement, "reason": "released"}
    assert scene.fleet.client(scene.short).post(CANCEL, json=release).json() == {"state": "cancelled"}
    other_session, other, _until = left(scene)
    assert report(scene, scene.room, other, "ended", "volume_lost").json() == {"state": "ended"}
    assert orders(scene) == []
    assert placements(scene, session) == [(scene.room.id, "cancelled", "released")]
    assert placements(scene, other_session) == [(scene.room.id, "ended", "volume_lost")]


def test_the_job_works_in_bounded_steps_and_skips_a_held_ticket(scene: Moves, monkeypatch: pytest.MonkeyPatch) -> None:
    sessions = [left(scene)[0] for _ in range(3)]
    monkeypatch.setattr(jobs, "STEP", 1)
    monkeypatch.setattr(jobs, "PASS_STEPS", 1)
    with scene.desk.hub.pool.connection() as other, other.transaction():
        other.execute("SELECT 1 FROM hub.work_start WHERE session_id = %s FOR UPDATE", (sessions[0],))
        assert jobs.kept(_context(scene, ON)) == 1
    assert [placements(scene, session)[0][1] for session in sessions] == ["stopped", "cancelled", "stopped"]
    monkeypatch.setattr(jobs, "PASS_STEPS", 5)
    steps: list[Any] = []

    @contextmanager
    def counted(pool: Any) -> Iterator[Any]:
        steps.append(pool)
        with transaction(pool) as opened:
            yield opened

    monkeypatch.setattr(jobs, "transaction", counted)
    assert jobs.kept(_context(scene, ON)) == 2
    assert len(steps) == 3  # the last one finds nothing left


def test_the_job_reads_only_the_live_placements_and_their_tickets(scene: Moves) -> None:
    """`jobs.KEPT` reads `hub.work_placement` by a partial index of the live placements and `hub.work_start` by its
    primary key: of an estate's history of ended placements it examines no row (`_examined`)."""
    for _ in range(2):
        _session, gone = _running(scene)
        assert report(scene, scene.room, gone, "ended", "volume_lost").json() == {"state": "ended"}
    _running(scene)
    left(scene)
    values = jobs.kept_values(scene.now())
    indexes, examined = _examined(scene, jobs.KEPT, values, "work_placement")
    assert indexes
    assert indexes <= {"work_placement_live", "work_placement_target"}
    assert examined == 2  # the running and the stopped one, not the two ended ones
    tickets, _rows = _examined(scene, jobs.KEPT, values, "work_start")
    assert tickets == {"work_start_pkey"}


# -- a resume the hub before began -------------------------------------------------------------------------------------


@pytest.mark.parametrize("state", ["placed", "accepted"])
def test_a_resume_under_way_gets_its_vm(scene: Moves, state: str) -> None:
    """It lives like every other placement from then on: the next stop ends it."""
    session, placement, until = left(scene, state)
    assert orders(scene) == [(placement, state, until)]
    assert polled(scene, session) == (state, None)
    online(scene, 60)
    assert report(scene, scene.room, placement, "alive").json() == {"state": state}
    assert report(scene, scene.room, placement, "accepted").json() == {"state": "accepted"}
    assert report(scene, scene.room, placement, "started").json() == {"state": "running"}
    assert orders(scene) == [(placement, "running", None)]
    assert act(scene, "stop", placement) == ("cancelled", "stopped")


@pytest.mark.parametrize("state", ["placed", "accepted"])
def test_a_refused_resume_keeps_no_disk(scene: Moves, monkeypatch: pytest.MonkeyPatch, state: str) -> None:
    session, placement, _until = left(scene, state)
    hinted = hints(monkeypatch, routes)
    assert report(scene, scene.room, placement, "refused", "no_room").json() == {"state": "cancelled"}
    assert hinted == [(UUID(scene.short.id), "reconcile")]
    assert orders(scene) == []
    assert polled(scene, session) == ("cancelled", "no_room")


@pytest.mark.parametrize("state", ["placed", "accepted"])
def test_a_resume_whose_target_falls_silent_ends(scene: Moves, state: str) -> None:
    session, placement, _until = left(scene, state)
    later(scene, LEASE_S + 1)
    assert polled(scene, session) == ("cancelled", REASON_LOST)
    assert orders(scene) == []
    assert report(scene, scene.room, placement, "started").json() == {"state": "cancelled"}  # it boots after all


@pytest.mark.parametrize("state", ["placed", "accepted"])
def test_a_resume_that_only_reports_ends_after_its_time(scene: Moves, state: str) -> None:
    """Nobody polls, and the target reports `alive` all the time: the reports hold the lease, never the time from
    `resumed_at` on."""
    session, placement, _until = left(scene, state)
    for _ in range(WITHIN_S // 60 - 1):
        later(scene, 60)
        assert report(scene, scene.room, placement, "alive").json() == {"state": state}
    later(scene, 59)
    assert report(scene, scene.room, placement, "alive").json() == {"state": state}
    later(scene, 1)
    assert report(scene, scene.room, placement, "alive").json() == {"state": "cancelled"}
    assert placements(scene, session) == [(scene.room.id, "cancelled", START_TIMEOUT)]


@pytest.mark.parametrize(("seconds", "reason"), [(2 * LEASE_S, REASON_LOST), (WITHIN_S, START_TIMEOUT)])
def test_the_job_ends_a_resume_nobody_asks_about(
    scene: Moves, monkeypatch: pytest.MonkeyPatch, seconds: int, reason: str
) -> None:
    """Before the target comes back, so its orders ask for no VM any more; not one second earlier."""
    session, placement, _until = left(scene, "placed")
    later(scene, seconds - 1)
    if reason == START_TIMEOUT:  # the target reported a moment ago
        scene.desk.execute(
            "UPDATE hub.work_placement SET expires_at = %s WHERE id = %s", scene.now() + ATTEMPT_LEASE, placement
        )
    hinted = hints(monkeypatch, jobs)
    assert jobs.kept(_context(scene, ON)) == 0
    later(scene, 1)
    assert jobs.kept(_context(scene, ON)) == 1
    assert hinted == [(UUID(scene.room.id), "reconcile")]
    assert placements(scene, session) == [(scene.room.id, "cancelled", reason)]
    assert jobs.kept(_context(scene, ON)) == 0


@pytest.mark.parametrize("version", [KEPT_DISK_VERSION - 1, None])
@pytest.mark.parametrize("who", ["source", "accepted", "refused", "alive", "started", "stopped", "ending"])
@pytest.mark.parametrize("state", ["placed", "accepted"])
def test_a_resume_on_a_device_that_is_rolled_back_ends(scene: Moves, state: str, who: str, version: int | None) -> None:
    """Its orders name it `stopped` until someone speaks, so it starts nothing; the next word ends it."""
    session, placement, until = left(scene, state)
    runs(scene, scene.room, version)
    assert orders(scene) == [(placement, "stopped", until)]
    if who == "source":
        assert polled(scene, session) == ("cancelled", TARGET_OUTDATED)
    for event in ("alive" if who == "source" else who,) * 2:  # the answer may be lost
        assert report(scene, scene.room, placement, event, "no_room").json() == {"state": "cancelled"}
    assert placements(scene, session) == [(scene.room.id, "cancelled", TARGET_OUTDATED)]
    assert orders(scene) == []


def test_a_disk_a_rolled_back_device_lost_during_the_resume_ends_the_placement(scene: Moves) -> None:
    session, placement, _until = left(scene, "accepted")
    runs(scene, scene.room, KEPT_DISK_VERSION - 1)
    assert report(scene, scene.room, placement, "ended", "volume_lost").json() == {"state": "ended"}
    assert placements(scene, session) == [(scene.room.id, "ended", "volume_lost")]


def test_a_stop_of_a_resume_ends_it_and_one_of_an_older_attempt_does_not(scene: Moves) -> None:
    session, placement, _until = left(scene, "placed")
    for action in ("stop", "resume"):
        assert late(scene, action, placement, None) == ("placed", None)
    assert act(scene, "stop", placement) == ("cancelled", "stopped")
    assert placements(scene, session) == [(scene.room.id, "cancelled", "stopped")]


@pytest.mark.parametrize("event", ["accepted", "refused", "alive", "started", "stopped", "ending", "ended"])
@pytest.mark.parametrize("state", ["placed", "accepted", "running"])
def test_a_late_report_of_an_older_attempt_changes_nothing(scene: Moves, state: str, event: str) -> None:
    """`stopped`, so the target ends that VM, while the newer attempt goes on; once that one runs, no time of the disk
    is named."""
    session, placement, until = left(scene, "accepted" if state == "running" else state)
    if state == "running":
        assert report(scene, scene.room, placement, "started").json() == {"state": "running"}
    before = row(scene, placement, "state, reason, kept_until, resumed_at, expires_at, ended_at")
    later(scene, 1)
    answer = {"state": "stopped"} if state == "running" else {"state": "stopped", "kept_until": until}
    assert reported(scene, scene.room, placement, event, None, reason="no_room").json() == answer
    assert row(scene, placement, "state, reason, kept_until, resumed_at, expires_at, ended_at") == before
    assert report(scene, scene.room, placement, "alive").json() == {"state": state}
    release = {"placement_id": placement, "reason": "released"}
    assert scene.fleet.client(scene.short).post(CANCEL, json=release).json() == {"state": "cancelled"}
    assert reported(scene, scene.room, placement, event, None).json() == {"state": "cancelled"}
    assert placements(scene, session) == [(scene.room.id, "cancelled", "released")]


# -- the locks, the switch, the lists and the room ---------------------------------------------------------------------


def test_no_stop_resume_or_report_waits_for_the_lock_of_the_placements_or_the_audit(scene: Moves) -> None:
    """Each is answered while another transaction holds the global audit lock and the placement lock
    (`occupancy.lock`), each as the first call of its write log key: that row is stored to wait for its place. Each
    answer is read before the locks are given back, so a call that waited for either would not answer (`ANSWERED_S`)."""
    hub = scene.desk.hub

    def answered[T](ask: Callable[[], T]) -> T:
        _first_rows(hub.app.state.hub.read_log)
        with ThreadPoolExecutor(max_workers=1) as asks, hub.pool.connection() as holder, holder.transaction():
            occupancy.lock(holder)
            stored = _waiting(hub)
            answer = asks.submit(ask).result(timeout=ANSWERED_S)
            assert _waiting(hub) == stored + 1
        return answer

    def acted(action: str, placement: str) -> tuple[str, str | None]:
        return answered(lambda: act(scene, action, placement))

    def told(event: str, placement: str) -> Any:
        return answered(lambda: report(scene, scene.room, placement, event, "restart")).json()

    _session, runs_now = _running(scene)
    assert acted("resume", runs_now) == ("running", None)
    for _ in range(2):
        assert acted("stop", runs_now) == ("cancelled", "stopped")
    assert acted("resume", left(scene)[1]) == ("cancelled", EXPIRED)
    assert told("alive", left(scene)[1]) == {"state": "cancelled"}
    assert acted("stop", left(scene, "placed")[1]) == ("cancelled", "stopped")
    for event in ("stopped", "ending"):
        assert told(event, _running(scene)[1]) == {"state": "ended"}
    resumed = left(scene, "placed")[1]
    runs(scene, scene.room, KEPT_DISK_VERSION - 1)
    assert told("accepted", resumed) == {"state": "cancelled"}


def test_a_hub_switched_off_ends_what_is_stopped_or_resumed(scene: Moves, monkeypatch: pytest.MonkeyPatch) -> None:
    """The ticket's time says nothing of them; the target is told once for both."""
    hinted = hints(monkeypatch, jobs)
    sessions = [left(scene, state)[0] for state in ("stopped", "placed")]
    with switched_off(scene):
        assert jobs.switched_off(_context(scene, OFF)) == 2
        assert hinted == [(UUID(scene.room.id), "reconcile")]
        for session in sessions:
            assert placements(scene, session) == [(scene.room.id, "cancelled", SWITCHED_OFF)]
        assert orders(scene) == []


def test_the_list_of_the_source_counts_what_is_stopped_like_a_running_vm(scene: Moves) -> None:
    """Named it stays; a stopped VM and one being resumed that two lists do not name end `source_forgot`."""
    named_session, named, _until = left(scene)
    session, forgotten, _until = left(scene)
    resumed_session, resumed, _until = left(scene, "placed")
    assert held(scene, named) == []
    later(scene)
    assert sorted(held(scene, named)) == sorted([forgotten, resumed])
    assert placements(scene, named_session) == [(scene.room.id, "stopped", None)]
    for ended in (session, resumed_session):
        assert placements(scene, ended) == [(scene.room.id, "cancelled", SOURCE_FORGOT)]


def test_a_stopped_work_vm_holds_no_room_of_its_target_any_more(scene: Moves) -> None:
    """Right after its start its disk is in no measurement of the target yet, so the hub promises disk and RAM and
    counts one VM there; the stop gives all three back at once."""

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
        lasts = scene.now() + ATTEMPT_LEASE  # the requests compare it with the hub's clock again
        scene.desk.execute("UPDATE hub.work_placement SET expires_at = %s WHERE id = %s", lasts, placement)
        return found.work_mib, found.work_memory_mib, busy

    before = scene.now() - timedelta(seconds=30)
    _session, placement = _running(scene)
    disk, memory = row(scene, placement, "disk_mib, memory_mib")
    assert promised(before) == (diskroom.start_mib(disk), memory, 1)
    assert act(scene, "stop", placement)[0] == "cancelled"
    assert promised(before) == (0, 0, 0)


def test_the_list_answers_how_each_placement_stands_as_its_poll_does(scene: Moves) -> None:
    """A running VM, one a former hub left stopped, one the source stopped and one its target ended in one answer, each
    with the word of the poll of its closed ticket, and none of them for another source."""
    sessions = [_running(scene), left(scene)[:2], _running(scene), _running(scene)]
    (_, runs_on), (_, former), (_, stops), (_, ends) = sessions
    act(scene, "stop", stops)
    assert report(scene, scene.room, ends, "ended").json() == {"state": "ended"}
    named = (runs_on, former, stops, ends)
    found = standing(scene, *named)
    assert [found[placement][0] for placement in named] == ["running", "stopped", "cancelled", "ended"]
    for session, placement in sessions:
        answer = poll(scene, session)
        told = (answer["placement_id"], answer["placement_state"], answer["reason"])
        assert told == (placement, *found[placement])
    assert standing(scene, *named, device=scene.room) == {}
    assert standing(scene) == {}


def test_the_list_leaves_out_what_a_poll_has_to_judge(scene: Moves) -> None:
    """A VM that did not start yet, one that resumes, one whose target fell silent past its lease and one whose session
    is over: the source polls these, and the poll judges them as before."""
    over, ended = _running(scene)
    session, silent = _running(scene)
    _session, resumes, _until = left(scene, "placed")
    _session, starts = _placed(scene)
    assert set(standing(scene, starts, resumes, ended, silent)) == {ended, silent}
    assert report(scene, scene.room, starts, "accepted").json() == {"state": "accepted"}
    assert set(standing(scene, starts, resumes, ended, silent)) == {ended, silent}
    scene.desk.execute("UPDATE hub.session SET state = 'stopped' WHERE id = %s", over)
    assert set(standing(scene, starts, resumes, ended, silent)) == {silent}
    later(scene, LEASE_S + 1)
    assert standing(scene, silent) == {}
    assert placements(scene, session) == [(scene.room.id, "running", None)]  # the list judges no lease
    assert poll(scene, session)["placement_state"] == "lost"
    assert standing(scene, silent) == {silent: ("lost", REASON_LOST)}
