"""A stopped placed work VM keeps its disk (ML-18, `agent_hub.workplace.store` "A stopped VM keeps its disk", the body
`{placement_id, action}` of `POST /v1/device/work-placements/cancel`; the job `workplace.kept`): the source stops the VM
and starts it again on the same device, never elsewhere and never with a new disk, until its time ran out or nobody
needs it any more. A resume has a time of its own, and what belongs to an older one changes nothing, however late.

The scene of `test_work_start_placed.py`: the work VMs of the full device `A` are placed on `B` and started through the
real routes.
"""

from __future__ import annotations

from collections.abc import Callable, Iterator
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from datetime import datetime, timedelta
from types import SimpleNamespace
from typing import Any
from uuid import UUID, uuid4

import pytest

from agent_hub.crypto.encoding import format_time
from agent_hub.db.pool import transaction
from agent_hub.device.runner_version import KEPT_DISK_VERSION
from agent_hub.scheduler import diskroom, occupancy
from agent_hub.workplace import jobs, routes, store
from agent_hub.workplace.store import (
    ATTEMPT_LEASE,
    EXPIRED,
    REASON_LOST,
    RESUME_WITHIN,
    SOURCE_FORGOT,
    START_TIMEOUT,
    SWITCHED_OFF,
    TARGET_OFFLINE,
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


def act(scene: Moves, action: str, placement: str) -> tuple[str, str | None, str | None]:
    """The answer of a stop or a resume of the newest attempt: state, `kept_until` and reason."""
    return late(scene, action, placement, attempt(scene, placement))


def late(scene: Moves, action: str, placement: str, resumed_at: str | None) -> tuple[str, str | None, str | None]:
    """The answer of a stop or a resume that names the attempt `resumed_at`."""
    response = asked(scene, action, placement, resumed_at=resumed_at)
    assert response.status_code == 200, response.text
    answer = response.json()
    assert sorted(answer) == ["kept_until", "reason", "resumed_at", "state"]
    assert answer["resumed_at"] == attempt(scene, placement)
    return answer["state"], answer["kept_until"], answer["reason"]


def report(scene: Moves, device: Actor, placement: str, event: str, reason: str | None = None) -> Any:
    """The target's report of the newest attempt."""
    return reported(scene, device, placement, event, attempt(scene, placement), reason=reason)


def reported(
    scene: Moves, device: Actor, placement: str, event: str, resumed_at: str | None, *, reason: str | None = None
) -> Any:
    body = {"placement_id": placement, "event": event, "reason": reason, "resumed_at": resumed_at}
    return scene.fleet.client(device).post(REPORT, json=body)


def stopped(scene: Moves) -> tuple[str, str, str]:
    """A session whose placed VM is stopped: the session, the placement and until when the disk is kept."""
    session, placement = _running(scene)
    state, kept_until, reason = act(scene, "stop", placement)
    assert (state, reason) == ("stopped", None)
    assert kept_until is not None
    return session, placement, kept_until


def kept(until: str) -> dict[str, str]:
    """The answer to a report of a VM that must not run: the target keeps its disk until then."""
    return {"state": "stopped", "kept_until": until}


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
    assert report(scene, scene.room, placement, "alive").json() == kept(until)
    online(scene, 3600)
    assert act(scene, "stop", placement) == ("stopped", until, None)
    assert report(scene, scene.room, placement, "alive").json() == kept(until)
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
    assert report(scene, scene.room, placement, "refused", "no_room").json() == kept(until)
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
        assert report(scene, scene.room, placement, "started").json() == kept(until)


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


@pytest.mark.parametrize("version", [KEPT_DISK_VERSION - 1, None])
def test_a_disk_on_an_old_runner_is_resumed_after_the_update(scene: Moves, version: int | None) -> None:
    """The target's runner was rolled back below the version that keeps such disks: the placement stays listed as
    `stopped`, so the disk is kept, and a resume begins only once the runner is of `KEPT_DISK_VERSION`."""
    _session, placement, until = stopped(scene)
    runs(scene, scene.room, version)
    assert act(scene, "resume", placement) == ("stopped", until, TARGET_OUTDATED)
    assert orders(scene) == [(placement, "stopped", until)]
    runs(scene, scene.room, KEPT_DISK_VERSION)
    assert act(scene, "resume", placement) == ("placed", until, None)


def resuming(scene: Moves, state: str) -> tuple[str, str, str]:
    """`stopped`, whose resume is `placed` or `accepted`."""
    session, placement, until = stopped(scene)
    online(scene, 60)
    assert act(scene, "resume", placement)[0] == "placed"
    if state == "accepted":
        assert report(scene, scene.room, placement, "accepted").json() == {"state": "accepted"}
    return session, placement, until


@pytest.mark.parametrize("version", [KEPT_DISK_VERSION - 1, None])
@pytest.mark.parametrize("state", ["placed", "accepted"])
def test_a_resume_on_a_device_that_is_rolled_back_is_stopped_again(
    scene: Moves, state: str, version: int | None
) -> None:
    """The target falls below the version before it receives the resume, or after it accepted it: its list names the
    placement `stopped` at once, the source's next poll says so with the reason, and the disk keeps its first time.
    After the update the same disk is resumed."""
    session, placement, until = resuming(scene, state)
    runs(scene, scene.room, version)
    assert orders(scene) == [(placement, "stopped", until)]
    assert polled(scene, session) == ("stopped", TARGET_OUTDATED)
    assert row(scene, placement, "state, reason, ended_at") == ("stopped", TARGET_OUTDATED, None)
    assert orders(scene) == [(placement, "stopped", until)]
    assert act(scene, "resume", placement) == ("stopped", until, TARGET_OUTDATED)
    runs(scene, scene.room, KEPT_DISK_VERSION)
    assert act(scene, "resume", placement) == ("placed", until, None)
    assert orders(scene) == [(placement, "placed", until)]


@pytest.mark.parametrize("version", [KEPT_DISK_VERSION - 1, None])
@pytest.mark.parametrize("event", ["accepted", "refused", "alive", "started", "stopped", "ending"])
@pytest.mark.parametrize("state", ["placed", "accepted"])
def test_a_late_report_of_a_resume_on_a_device_that_is_rolled_back_starts_nothing(
    scene: Moves, state: str, event: str, version: int | None
) -> None:
    """The target received the resume at `KEPT_DISK_VERSION` and falls below it before its report, also of a VM that
    booted: the answer is `stopped` with the first time, so it stops that VM and keeps the disk."""
    session, placement, until = resuming(scene, state)
    runs(scene, scene.room, version)
    for _ in range(2):  # the answer may be lost
        assert report(scene, scene.room, placement, event, "no_room").json() == kept(until)
        assert placements(scene, session) == [(scene.room.id, "stopped", TARGET_OUTDATED)]
    assert orders(scene) == [(placement, "stopped", until)]


def test_a_disk_a_rolled_back_device_lost_during_the_resume_ends_the_placement(scene: Moves) -> None:
    session, placement, _until = resuming(scene, "accepted")
    runs(scene, scene.room, KEPT_DISK_VERSION - 1)
    assert report(scene, scene.room, placement, "ended", "volume_lost").json() == {"state": "ended"}
    assert placements(scene, session) == [(scene.room.id, "ended", "volume_lost")]


@pytest.mark.parametrize("state", ["placed", "accepted"])
def test_a_device_updated_again_before_anyone_asked_goes_on_with_the_resume(scene: Moves, state: str) -> None:
    session, placement, until = resuming(scene, state)
    runs(scene, scene.room, KEPT_DISK_VERSION - 1)
    assert orders(scene) == [(placement, "stopped", until)]
    runs(scene, scene.room, KEPT_DISK_VERSION)
    assert orders(scene) == [(placement, state, until)]
    assert report(scene, scene.room, placement, "accepted").json() == {"state": "accepted"}
    assert report(scene, scene.room, placement, "started").json() == {"state": "running"}
    assert polled(scene, session) == ("running", None)


@pytest.mark.parametrize("why", ["old runner", "unknown version", "work.placed withdrawn"])
def test_a_target_that_may_get_no_work_vm_is_answered_at_once(scene: Moves, why: str) -> None:
    """The same conditions as for a new placement: no wait for a target that would not start the disk."""
    session, placement, until = stopped(scene)
    change = "runner_version = %s"
    value: str | int | None = KEPT_DISK_VERSION - 1 if why == "old runner" else None
    if why == "work.placed withdrawn":
        change, value = "features = array_remove(features, %s)", "work.placed"
    scene.desk.execute(f"UPDATE hub.device SET {change} WHERE id = %s", value, scene.room.id)
    assert act(scene, "resume", placement) == ("stopped", until, TARGET_OUTDATED)
    assert row(scene, placement, "state, reason, resumed_at") == ("stopped", None, None)
    scene.desk.offline(scene.room)  # not reachable goes first: that is what the source can wait for
    assert act(scene, "resume", placement) == ("stopped", until, TARGET_OFFLINE)
    assert placements(scene, session) == [(scene.room.id, "stopped", None)]


@pytest.mark.parametrize("state", ["placed", "accepted"])
def test_a_resume_that_only_reports_ends_after_its_time(scene: Moves, state: str) -> None:
    """The source crashed after its resume and never polls; the target waits for a VM or hangs at its boot and reports
    `alive` all the time. The reports hold the lease, never the time from `resumed_at` on."""
    session, placement, until = stopped(scene)
    assert act(scene, "resume", placement)[0] == "placed"
    if state == "accepted":
        assert report(scene, scene.room, placement, "accepted").json() == {"state": "accepted"}
    for _ in range(WITHIN_S // 60 - 1):
        later(scene, 60)
        assert report(scene, scene.room, placement, "alive").json() == {"state": state}
    later(scene, 59)
    assert report(scene, scene.room, placement, "alive").json() == {"state": state}
    later(scene, 1)
    assert report(scene, scene.room, placement, "alive").json() == kept(until)
    assert placements(scene, session) == [(scene.room.id, "stopped", START_TIMEOUT)]
    assert orders(scene) == [(placement, "stopped", until)]


@pytest.mark.parametrize("event", ["accepted", "alive"])
def test_a_target_that_comes_back_hours_later_boots_no_vm(scene: Moves, event: str) -> None:
    """The target went away right after the resume and nobody polled: its first word finds the resume over."""
    session, placement, until = stopped(scene)
    assert act(scene, "resume", placement)[0] == "placed"
    online(scene, 5 * 3600)
    assert orders(scene)[0][1] == "placed"  # neither a request nor the job has judged it yet
    assert report(scene, scene.room, placement, event).json() == kept(until)
    assert placements(scene, session)[0][1] == "stopped"


@pytest.mark.parametrize(("seconds", "reason"), [(2 * LEASE_S, REASON_LOST), (WITHIN_S, START_TIMEOUT)])
def test_the_job_stops_a_resume_nobody_asks_about(
    scene: Moves, monkeypatch: pytest.MonkeyPatch, seconds: int, reason: str
) -> None:
    """Before the target comes back, so its orders ask for no VM any more; not one second earlier. The disk stays."""
    session, placement, until = stopped(scene)
    assert act(scene, "resume", placement)[0] == "placed"
    later(scene, seconds - 1)
    if reason == START_TIMEOUT:  # the target reported a moment ago
        scene.desk.execute(
            "UPDATE hub.work_placement SET expires_at = %s WHERE id = %s", scene.now() + ATTEMPT_LEASE, placement
        )
    hinted: list[tuple[UUID, str]] = []
    monkeypatch.setattr(jobs, "hint", lambda device, kind: hinted.append((device, kind)))
    assert jobs.kept(_context(scene, ON)) == 0
    later(scene, 1)
    assert jobs.kept(_context(scene, ON)) == 1
    assert hinted == [(UUID(scene.room.id), "reconcile")]
    assert placements(scene, session) == [(scene.room.id, "stopped", reason)]
    assert row(scene, placement, "ended_at") == (None,)
    assert orders(scene) == [(placement, "stopped", until)]
    assert jobs.kept(_context(scene, ON)) == 0


def test_a_resume_asked_again_after_its_lease_begins_anew(scene: Moves) -> None:
    """Not the answer of the old one, for which no target works any more; a VM lost meanwhile is answered as lost."""
    session, placement, until = stopped(scene)
    assert act(scene, "resume", placement)[0] == "placed"
    first = attempt(scene, placement)
    online(scene, LEASE_S + 1)
    assert act(scene, "resume", placement) == ("placed", until, None)
    assert attempt(scene, placement) == format_time(scene.now()) != first
    assert report(scene, scene.room, placement, "accepted").json() == {"state": "accepted"}
    assert report(scene, scene.room, placement, "started").json() == {"state": "running"}
    later(scene, LEASE_S + 1)
    assert act(scene, "resume", placement) == ("lost", None, REASON_LOST)
    assert placements(scene, session) == [(scene.room.id, "lost", REASON_LOST)]


def test_every_resume_is_an_attempt_of_its_own(scene: Moves) -> None:
    """The orders name it, also while the VM runs; two in the same millisecond differ all the same."""

    def ordered() -> Any:
        [item] = scene.fleet.client(scene.room).get(STATE).json()["work_placements"]
        return item.get("resumed_at")

    _session, placement, _until = stopped(scene)
    assert ordered() is None
    assert act(scene, "resume", placement)[0] == "placed"
    first = attempt(scene, placement)
    assert ordered() == first == format_time(scene.now())
    assert act(scene, "stop", placement)[0] == "stopped"
    assert ordered() == first
    assert act(scene, "resume", placement)[0] == "placed"
    assert ordered() == attempt(scene, placement) == format_time(scene.now() + timedelta(milliseconds=1))
    assert report(scene, scene.room, placement, "accepted").json() == {"state": "accepted"}
    assert report(scene, scene.room, placement, "started").json() == {"state": "running"}
    assert ordered() == attempt(scene, placement)


def test_a_late_request_of_an_older_attempt_changes_nothing(scene: Moves) -> None:
    """A resume delivered again after the stop starts no VM, a stop delivered again after a resume stops none: both
    answer the placement as it is, with the attempt the source did not know."""
    session, placement, until = stopped(scene)
    assert act(scene, "resume", placement)[0] == "placed"
    first = attempt(scene, placement)
    assert late(scene, "resume", placement, None) == ("placed", until, None)  # its answer was lost: it learns `first`
    assert late(scene, "stop", placement, None) == ("placed", until, None)
    assert late(scene, "stop", placement, first) == ("stopped", until, None)
    assert late(scene, "resume", placement, None) == ("stopped", until, None)
    assert attempt(scene, placement) == first
    assert late(scene, "resume", placement, first) == ("placed", until, None)
    assert late(scene, "stop", placement, first) == ("placed", until, None)
    assert placements(scene, session) == [(scene.room.id, "placed", None)]


@pytest.mark.parametrize("repeated", [True, False], ids=["repeated", "source-restarted"])
@pytest.mark.parametrize("before", [False, True], ids=["first-resume", "after-a-resume"])
def test_a_resume_given_up_while_its_target_is_offline_starts_nothing_later(
    scene: Moves, before: bool, repeated: bool
) -> None:
    """The first resume is on its way. The repeated one finds the target offline - a source that restarted no longer
    knows of it and repeats none - and the stop gives both up, so the first one starts nothing once the target is back.
    The next resume does, under a name of its own."""
    session, placement, until = stopped(scene)
    if before:
        assert act(scene, "resume", placement)[0] == "placed"
        assert act(scene, "stop", placement)[0] == "stopped"
    known = attempt(scene, placement)
    scene.desk.offline(scene.room)
    if repeated:
        assert late(scene, "resume", placement, known) == ("stopped", until, TARGET_OFFLINE)
        assert attempt(scene, placement) == known
    assert late(scene, "stop", placement, known) == ("stopped", until, None)
    given_up = attempt(scene, placement)
    assert given_up not in {None, known}
    online(scene, 60)
    assert late(scene, "resume", placement, known) == ("stopped", until, None)
    assert orders(scene) == [(placement, "stopped", until)]
    assert placements(scene, session) == [(scene.room.id, "stopped", None)]
    assert late(scene, "resume", placement, given_up) == ("placed", until, None)
    assert attempt(scene, placement) not in {None, known, given_up}


def test_a_resume_that_arrives_just_before_its_stop_is_stopped_by_its_own_name(scene: Moves) -> None:
    """The other order of the same two: the repeated resume found the target offline, the target came back, and the
    first resume starts the disk before the stop. The stop learns that attempt and ends it, and a third delivery of the
    resume starts nothing."""
    _session, placement, until = stopped(scene)
    scene.desk.offline(scene.room)
    assert late(scene, "resume", placement, None) == ("stopped", until, TARGET_OFFLINE)
    online(scene, 1)
    assert late(scene, "resume", placement, None) == ("placed", until, None)
    started = attempt(scene, placement)
    assert late(scene, "stop", placement, None) == ("placed", until, None)
    assert late(scene, "stop", placement, started) == ("stopped", until, None)
    assert late(scene, "resume", placement, None) == ("stopped", until, None)
    assert reported(scene, scene.room, placement, "accepted", started).json() == kept(until)


def test_a_target_that_had_stopped_the_vm_itself_says_so(scene: Moves, monkeypatch: pytest.MonkeyPatch) -> None:
    """After a restart of its runner (`agent_runner.workvm.placed_target`): the disk is kept as after a stop of the
    source, from the report on, a repeated report renews nothing, and the source resumes it."""
    session, placement = _running(scene)
    hinted: list[tuple[UUID, str]] = []
    monkeypatch.setattr(routes, "hint", lambda device, kind: hinted.append((device, kind)))
    until = format_time(scene.now() + DAY)
    assert report(scene, scene.room, placement, "stopped", "restart").json() == kept(until)
    assert hinted == [(UUID(scene.short.id), "reconcile")]
    assert orders(scene) == [(placement, "stopped", until)]
    assert polled(scene, session) == ("stopped", "restart")
    online(scene, 3600)
    assert report(scene, scene.room, placement, "stopped", "restart").json() == kept(until)
    assert orders(scene) == [(placement, "stopped", until)]
    assert act(scene, "stop", placement)[:2] == ("stopped", until)  # the source follows
    assert act(scene, "resume", placement) == ("placed", until, None)


@pytest.mark.parametrize("state", ["placed", "accepted"])
@pytest.mark.parametrize("resumed", [False, True], ids=["first-start", "resume"])
def test_only_a_vm_that_runs_is_reported_stopped(scene: Moves, state: str, resumed: bool) -> None:
    """A start that does not succeed is `refused`; only the target reports at all."""
    if resumed:
        _session, placement, _until = stopped(scene)
        assert act(scene, "resume", placement)[0] == "placed"
    else:
        _session, placement = _placed(scene)
    if state == "accepted":
        assert report(scene, scene.room, placement, "accepted").json() == {"state": "accepted"}
    refused = report(scene, scene.room, placement, "stopped", "restart")
    assert (refused.status_code, refused.json()["error"]) == (400, "request_invalid")
    assert report(scene, scene.short, placement, "stopped", "restart").status_code == 404
    assert row(scene, placement, "state") == (state,)


@pytest.mark.parametrize("event", ["stopped", "ending"])
@pytest.mark.parametrize("gone", list(GONE))
def test_a_vm_reported_stopped_for_a_session_that_ended_is_not_kept(scene: Moves, gone: str, event: str) -> None:
    session, placement = _running(scene)
    GONE[gone](scene, session)
    assert report(scene, scene.room, placement, event, "restart").json() == {"state": "cancelled"}
    assert placements(scene, session) == [(scene.room.id, "cancelled", gone)]


def test_the_end_a_target_asks_for_is_decided_before_a_later_stop(
    scene: Moves, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A target that serves the running VM no more asks for its end before it deletes the disk: the hub ends the
    placement, so a stop and a resume that come later find it ended, and the source is told."""
    session, placement = _running(scene)
    hinted: list[tuple[UUID, str]] = []
    monkeypatch.setattr(routes, "hint", lambda device, kind: hinted.append((device, kind)))
    assert report(scene, scene.short, placement, "ending", "restart").status_code == 404
    assert report(scene, scene.room, placement, "ending", "restart").json() == {"state": "ended"}
    assert hinted == [(UUID(scene.short.id), "reconcile")]
    for event in ("ending", "ended"):  # the answer was lost, and the disk is gone
        assert report(scene, scene.room, placement, event, "idle").json() == {"state": "ended"}
    for action in ("stop", "resume"):
        assert act(scene, action, placement) == ("ended", None, "restart")
    assert orders(scene) == []
    assert placements(scene, session) == [(scene.room.id, "ended", "restart")]


@pytest.mark.parametrize("resumed", [False, True], ids=["stop", "stop-and-resume"])
def test_a_stop_before_the_end_its_target_asks_for_keeps_the_disk(scene: Moves, resumed: bool) -> None:
    """Review 2 of #3629: the target heard `running`, and the source stopped the VM, and resumed it, before the target
    asked. The answer is `stopped` with the time of the disk, and the placement stays as the source left it."""
    session, placement = _running(scene)
    assert report(scene, scene.room, placement, "alive").json() == {"state": "running"}
    _state, until, _reason = act(scene, "stop", placement)
    assert until is not None
    state = "stopped"
    if resumed:
        state = "placed"
        assert act(scene, "resume", placement)[0] == state
    before = row(scene, placement, "state, reason, kept_until, resumed_at, expires_at, ended_at")
    assert reported(scene, scene.room, placement, "ending", None, reason="restart").json() == kept(until)
    assert row(scene, placement, "state, reason, kept_until, resumed_at, expires_at, ended_at") == before
    assert orders(scene) == [(placement, state, until)]
    assert placements(scene, session) == [(scene.room.id, state, None)]


@pytest.mark.parametrize("state", ["placed", "accepted"])
@pytest.mark.parametrize("resumed", [False, True], ids=["first-start", "resume"])
def test_an_end_asked_for_a_start_that_goes_on_only_names_its_state(scene: Moves, state: str, resumed: bool) -> None:
    """The target asks before it deletes what a former daemon left of the start: the hub says that no VM ran."""
    if resumed:
        session, placement, _until = stopped(scene)
        assert act(scene, "resume", placement)[0] == "placed"
    else:
        session, placement = _placed(scene)
    if state == "accepted":
        assert report(scene, scene.room, placement, "accepted").json() == {"state": "accepted"}
    before = row(scene, placement, "state, reason, kept_until, expires_at, ended_at")
    assert report(scene, scene.room, placement, "ending", "restart").json() == {"state": state}
    assert row(scene, placement, "state, reason, kept_until, expires_at, ended_at") == before
    assert placements(scene, session) == [(scene.room.id, state, None)]


@pytest.mark.parametrize("event", ["accepted", "refused", "alive", "started", "stopped", "ending", "ended"])
@pytest.mark.parametrize("state", ["placed", "accepted", "running"])
def test_a_late_report_of_an_older_attempt_changes_nothing(scene: Moves, state: str, event: str) -> None:
    """Of the first start and of a resume that was stopped: `stopped`, so the target ends that VM, while the newer
    attempt goes on - also after a stop and a resume so quick that the target never saw the stop. Once the newer one
    runs, no time of the disk is named."""
    session, placement, until = stopped(scene)
    assert act(scene, "resume", placement)[0] == "placed"
    first = attempt(scene, placement)
    assert act(scene, "stop", placement)[0] == "stopped"
    assert act(scene, "resume", placement)[0] == "placed"
    for step in ("accepted", "started")[: ("placed", "accepted", "running").index(state)]:
        assert report(scene, scene.room, placement, step).status_code == 200
    before = row(scene, placement, "state, reason, kept_until, resumed_at, expires_at, ended_at")
    later(scene, 1)
    answer = {"state": "stopped"} if state == "running" else kept(until)
    for older in (None, first):
        assert reported(scene, scene.room, placement, event, older, reason="no_room").json() == answer
        assert row(scene, placement, "state, reason, kept_until, resumed_at, expires_at, ended_at") == before
    assert report(scene, scene.room, placement, "alive").json() == {"state": state}
    release = {"placement_id": placement, "reason": "released"}
    assert scene.fleet.client(scene.short).post(CANCEL, json=release).json() == {"state": "cancelled"}
    assert reported(scene, scene.room, placement, event, first).json() == {"state": "cancelled"}
    assert placements(scene, session) == [(scene.room.id, "cancelled", "released")]


def test_a_stop_of_a_resume_keeps_the_first_time(scene: Moves) -> None:
    session, placement, until = stopped(scene)
    online(scene, 3600)
    assert act(scene, "resume", placement)[0] == "placed"
    assert act(scene, "stop", placement) == ("stopped", until, None)
    assert polled(scene, session) == ("stopped", None)


def test_no_stop_resume_or_report_waits_for_the_lock_of_the_placements_or_the_audit(scene: Moves) -> None:
    """A stop, a resume, their repeats, the stop of a resume, the same while the target's runner is outdated and the
    target's reports of them are answered while another transaction holds the global audit lock and the placement lock
    (`occupancy.lock`), each as the first call of its write log key: that row is stored to wait for its place. Each
    answer is read before the locks are given back, so a call that waited for either would not answer (`ANSWERED_S`)."""
    hub = scene.desk.hub
    _session, placement = _running(scene)

    def answered[T](ask: Callable[[], T]) -> T:
        _first_rows(hub.app.state.hub.read_log)
        with ThreadPoolExecutor(max_workers=1) as asks, hub.pool.connection() as holder, holder.transaction():
            occupancy.lock(holder)
            stored = _waiting(hub)
            answer = asks.submit(ask).result(timeout=ANSWERED_S)
            assert _waiting(hub) == stored + 1
        return answer

    def acted(action: str) -> tuple[str, str | None, str | None]:
        return answered(lambda: act(scene, action, placement))

    def told(event: str) -> Any:
        return answered(lambda: report(scene, scene.room, placement, event, "restart")).json()

    def outdated_resume() -> None:
        runs(scene, scene.room, KEPT_DISK_VERSION)
        assert act(scene, "resume", placement)[0] == "placed"
        runs(scene, scene.room, KEPT_DISK_VERSION - 1)

    def runs_again() -> None:
        assert act(scene, "resume", placement)[0] == "placed"
        for event, state in (("accepted", "accepted"), ("started", "running")):
            assert report(scene, scene.room, placement, event).json() == {"state": state}

    until = format_time(scene.now() + DAY)
    assert acted("stop") == ("stopped", until, None)
    assert acted("stop") == ("stopped", until, None)
    assert acted("resume") == ("placed", until, None)
    assert acted("resume") == ("placed", until, None)
    assert acted("stop") == ("stopped", until, None)
    runs(scene, scene.room, KEPT_DISK_VERSION - 1)
    assert acted("resume") == ("stopped", until, TARGET_OUTDATED)
    outdated_resume()
    assert acted("stop")[0] == "stopped"
    outdated_resume()
    assert told("accepted") == kept(until)
    assert row(scene, placement, "state, reason") == ("stopped", TARGET_OUTDATED)
    runs(scene, scene.room, KEPT_DISK_VERSION)
    runs_again()
    assert told("stopped") == kept(until)
    runs_again()
    assert told("ending") == {"state": "ended"}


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
    other_session, other, until = stopped(scene)
    assert orders(scene) == [(other, "stopped", until)]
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


@pytest.mark.parametrize("resumed", [False, True], ids=["ended", "stopped-again"])
def test_a_pass_of_the_job_takes_every_kept_disk_and_ends_with_the_step_that_finds_none(
    scene: Moves, monkeypatch: pytest.MonkeyPatch, resumed: bool
) -> None:
    """One transaction per step of `STEP` tickets and one more that finds nothing left, whether the kept disks end or
    their resumes are stopped again."""
    found = [stopped(scene)[:2] for _ in range(3)]
    if resumed:
        for _session, placement in found:
            assert act(scene, "resume", placement)[0] == "placed"
        later(scene, 2 * LEASE_S)
    else:
        later(scene, DAY.total_seconds())
    steps: list[Any] = []

    @contextmanager
    def counted(pool: Any) -> Iterator[Any]:
        steps.append(pool)
        with transaction(pool) as opened:
            yield opened

    monkeypatch.setattr(jobs, "transaction", counted)
    monkeypatch.setattr(jobs, "STEP", 1)
    assert jobs.kept(_context(scene, ON)) == len(found)
    assert len(steps) == len(found) + 1
    states = [placements(scene, session)[0][1] for session, _placement in found]
    assert states == ["stopped" if resumed else "cancelled"] * len(found)


def test_the_job_reads_only_the_live_placements_and_their_tickets(scene: Moves) -> None:
    """`jobs.KEPT` reads `hub.work_placement` by a partial index of the live placements and `hub.work_start` by its
    primary key: of an estate's history of ended placements it examines no row (`_examined`)."""
    for _ in range(2):
        _session, gone, _until = stopped(scene)
        assert report(scene, scene.room, gone, "ended", "volume_lost").json() == {"state": "ended"}
    _running(scene)
    stopped(scene)
    values = jobs.kept_values(scene.now() + DAY)
    indexes, examined = _examined(scene, jobs.KEPT, values, "work_placement")
    assert indexes
    assert indexes <= {"work_placement_live", "work_placement_target"}
    assert examined == 2  # the running and the stopped one, not the two ended ones
    tickets, _rows = _examined(scene, jobs.KEPT, values, "work_start")
    assert tickets == {"work_start_pkey"}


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


@pytest.mark.parametrize("named", ["newest", "older"])
def test_a_repeated_stop_at_the_deadline_ends_the_placement(scene: Moves, named: str) -> None:
    """The job has not run yet: no answer says `stopped` with a time that passed, whichever attempt the request names.
    One second earlier the repeated stop changes nothing."""
    session, placement, until = stopped(scene)
    assert act(scene, "resume", placement)[0] == "placed"
    assert act(scene, "stop", placement) == ("stopped", until, None)
    resumed_at = attempt(scene, placement) if named == "newest" else None
    online(scene, DAY.total_seconds() - 1)
    assert late(scene, "stop", placement, resumed_at) == ("stopped", until, None)
    later(scene, 1)
    assert late(scene, "stop", placement, resumed_at) == ("cancelled", until, EXPIRED)
    assert row(scene, placement, "ended_at") == (scene.now(),)
    assert late(scene, "stop", placement, resumed_at) == ("cancelled", until, EXPIRED)
    assert placements(scene, session) == [(scene.room.id, "cancelled", EXPIRED)]
    assert orders(scene) == []


@pytest.mark.parametrize("given_up", [False, True], ids=["finishes", "stopped"])
def test_a_resume_past_the_deadline_finishes_unless_it_is_stopped(scene: Moves, given_up: bool) -> None:
    """The time runs out while the target starts the disk: a repeated resume and a late stop of an older attempt leave
    the start alone, and the VM runs; a stop of this attempt leaves no disk to keep."""
    session, placement, until = stopped(scene)
    online(scene, DAY.total_seconds() - 10)
    assert act(scene, "resume", placement)[0] == "placed"
    later(scene, 10)
    assert act(scene, "resume", placement) == ("placed", until, None)
    assert late(scene, "stop", placement, None) == ("placed", until, None)
    if given_up:
        assert act(scene, "stop", placement) == ("cancelled", until, EXPIRED)
        assert placements(scene, session) == [(scene.room.id, "cancelled", EXPIRED)]
        return
    assert report(scene, scene.room, placement, "accepted").json() == {"state": "accepted"}
    assert report(scene, scene.room, placement, "started").json() == {"state": "running"}
    assert act(scene, "stop", placement) == ("stopped", format_time(scene.now() + DAY), None)


@pytest.mark.parametrize("gone", list(GONE))
def test_a_stop_for_a_session_that_ended_keeps_nothing(scene: Moves, gone: str) -> None:
    session, placement = _running(scene)
    GONE[gone](scene, session)
    assert act(scene, "stop", placement) == ("cancelled", None, gone)


def test_a_hub_switched_off_ends_every_kept_disk(scene: Moves, monkeypatch: pytest.MonkeyPatch) -> None:
    """Stopped or being resumed, whose ticket's time says nothing; the target, which reports no stopped VM, is told once
    for both. The job of the kept disks runs no statement then."""
    hinted: list[tuple[UUID, str]] = []
    monkeypatch.setattr(jobs, "hint", lambda device, kind: hinted.append((device, kind)))
    still, _placement, _until = stopped(scene)
    resumed, placement, _until = stopped(scene)
    assert act(scene, "resume", placement)[0] == "placed"
    assert jobs.kept(SimpleNamespace(pool=None, clock=None, config=SimpleNamespace(features=OFF))) == 0
    with switched_off(scene):
        assert jobs.switched_off(_context(scene, OFF)) == 2
        assert hinted == [(UUID(scene.room.id), "reconcile")]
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
    does not. Later the measurement holds the disk; a resume promises both anew until the next measurement, and counts
    as one VM of its target from `placed` on, until its lease ran out: its closed ticket holds no grant."""

    def promised(measured: datetime, lease: str = "1 hour") -> tuple[int, int, int]:
        scene.desk.execute(
            "UPDATE hub.device SET updated_at = %s, capacity = capacity - 'disk_measured_s' WHERE id = %s",
            measured,
            scene.room.id,
        )
        # `occupancy.COUNTS` compares the leases with the database's own time
        scene.desk.execute(
            "UPDATE hub.work_placement SET expires_at = now() + %s::interval WHERE id = %s", lease, placement
        )
        with scene.desk.hub.pool.connection() as connection, connection.transaction():
            found = diskroom.reservations(connection, [scene.room.id], scene.now())[scene.room.id]
            busy = occupancy.counts(connection, [scene.room.id], locked=False)[scene.room.id]
        # the requests compare it with the hub's clock again
        lasts = scene.now() + ATTEMPT_LEASE
        scene.desk.execute("UPDATE hub.work_placement SET expires_at = %s WHERE id = %s", lasts, placement)
        return found.work_mib, found.work_memory_mib, busy

    before = scene.now() - timedelta(seconds=30)
    _session, placement = _running(scene)
    disk, memory = row(scene, placement, "disk_mib, memory_mib")
    charged, memory = diskroom.start_mib(disk), diskroom.footprint_mib(memory)
    assert promised(before) == (charged, memory, 1)
    assert act(scene, "stop", placement)[0] == "stopped"
    assert promised(before) == (charged, 0, 0)
    online(scene, 1200)
    measured = scene.now() - timedelta(seconds=30)
    assert promised(measured) == (0, 0, 0)
    assert act(scene, "stop", placement)[0] == "stopped"  # repeated it names a new attempt and promises nothing
    assert promised(measured) == (0, 0, 0)
    assert act(scene, "resume", placement)[0] == "placed"
    assert promised(measured) == (charged, memory, 1)
    assert promised(measured, "-1 second")[2] == 0
    assert promised(measured) == (charged, memory, 1)
    assert report(scene, scene.room, placement, "accepted").json() == {"state": "accepted"}
    assert promised(measured) == (charged, memory, 1)


def test_the_list_answers_how_each_placement_stands_as_its_poll_does(scene: Moves) -> None:
    """A running, a stopped and an ended VM in one answer, each with the word of the poll of its closed ticket, and
    none of them for another source."""
    sessions = [_running(scene) for _ in range(3)]
    (_, runs), (_, stops), (_, ends) = sessions
    act(scene, "stop", stops)
    assert report(scene, scene.room, ends, "ended").json() == {"state": "ended"}
    found = standing(scene, runs, stops, ends)
    assert [found[placement][0] for placement in (runs, stops, ends)] == ["running", "stopped", "ended"]
    for session, placement in sessions:
        polled = poll(scene, session)
        assert (polled["placement_id"], polled["placement_state"], polled["reason"]) == (placement, *found[placement])
    assert standing(scene, runs, stops, ends, device=scene.room) == {}
    assert standing(scene) == {}


def test_the_list_leaves_out_what_a_poll_has_to_judge(scene: Moves) -> None:
    """A VM that did not start yet, one that resumes, one whose target fell silent past its lease and one whose session
    is over: the source polls these, and the poll judges them as before."""
    over, ended = _running(scene)
    session, silent = _running(scene)
    _session, resumes = _running(scene)
    act(scene, "stop", resumes)
    _session, starts = _placed(scene)
    assert set(standing(scene, starts, resumes, ended, silent)) == {resumes, ended, silent}
    assert report(scene, scene.room, starts, "accepted").json() == {"state": "accepted"}
    act(scene, "resume", resumes)
    assert set(standing(scene, starts, resumes, ended, silent)) == {ended, silent}
    scene.desk.execute("UPDATE hub.session SET state = 'stopped' WHERE id = %s", over)
    assert set(standing(scene, starts, resumes, ended, silent)) == {silent}
    later(scene, LEASE_S + 1)
    assert standing(scene, silent) == {}
    assert placements(scene, session) == [(scene.room.id, "running", None)]  # the list judges no lease
    assert poll(scene, session)["placement_state"] == "lost"
    assert standing(scene, silent) == {silent: ("lost", REASON_LOST)}
