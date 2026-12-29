"""The job `workplace.switched_off` (ML-18, `agent_hub.workplace.jobs`): while the switch `work_vm_anywhere` is off, the
hub ends every running placement of a work VM, which no session can call any more, and every unstarted one whose source
fell silent; while it is on, the job runs no statement.

The scene of `test_work_start_placed.py` (two certified platform devices that announced `work.placed`, the session's
device full) on the suite's hub, whose switch is on: the work VMs are placed and reported through the real routes, then
the job runs as the switched-off hub's job would (`_context`).
"""

from __future__ import annotations

import threading
from collections import Counter
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import timedelta
from types import SimpleNamespace
from typing import Any

import pytest

from agent_hub.capacity import starts
from agent_hub.db.pool import transaction
from agent_hub.features import WORK_VM_ANYWHERE, WORK_VM_ONE_CORE_ALL, Switches
from agent_hub.jobs.runner import Job
from agent_hub.workplace import jobs
from agent_hub.workplace.store import ATTEMPT_LEASE, REASON_LOST
from tests.platform import feature_switches
from tests.platform.hub.capacity.test_moves import Moves
from tests.platform.hub.capacity.test_work_start import PATH, waits
from tests.platform.hub.capacity.test_work_start_disk import child, sized
from tests.platform.hub.capacity.test_work_start_placed import (
    CANCEL,
    FULL,
    ROOMY,
    STATE,
    placed_unoffered,
    placements,
    poll,
    report,
    scene,
    switched_off,
    switches,
)

__all__ = ["scene", "switches"]

OFF = feature_switches.without(WORK_VM_ONE_CORE_ALL, WORK_VM_ANYWHERE)
ON = feature_switches.without(WORK_VM_ONE_CORE_ALL)


def _context(scene: Moves, switches: Switches) -> Any:
    hub = scene.desk.hub
    return SimpleNamespace(pool=hub.pool, clock=hub.clock, config=SimpleNamespace(features=switches))


def _ticket(scene: Moves, session: str) -> list[tuple[Any, ...]]:
    return scene.desk.rows(
        "SELECT closed_at IS NOT NULL, target::text FROM hub.work_start WHERE session_id = %s", session
    )


def _placed(scene: Moves) -> tuple[str, str]:
    """A new session of the full device `A` whose work VM is placed on `B`: the session and the placement."""
    scene.desk.online(scene.short, ROOMY)  # the session itself starts on `A`, full only for its work VM
    _, session = scene.task(state="working")
    scene.desk.online(scene.short, FULL)
    answer = poll(scene, session)
    assert (answer["state"], answer["device_id"]) == ("placed", scene.room.id), answer
    return session, str(answer["placement_id"])


def _running(scene: Moves) -> tuple[str, str]:
    """As `_placed`, and `B` started the VM."""
    session, placement = _placed(scene)
    assert report(scene, scene.room, placement, "accepted").json() == {"state": "accepted"}
    assert report(scene, scene.room, placement, "started").json() == {"state": "running"}
    return session, placement


def _silent(scene: Moves, session: str, since: timedelta) -> None:
    """The source polled the session's ticket for the last time so long ago that its time lapsed `since` ago."""
    scene.desk.execute(
        "UPDATE hub.work_start SET expires_at = %s WHERE session_id = %s", scene.desk.hub.clock() - since, session
    )


def test_each_job_is_registered_once() -> None:
    assert all(isinstance(job, Job) for job in jobs.JOBS)
    assert [(job.name, job.interval_seconds, job.run) for job in jobs.JOBS] == [
        ("workplace.switched_off", jobs.INTERVAL_SECONDS, jobs.switched_off),
        ("workplace.kept", jobs.INTERVAL_SECONDS, jobs.kept),
    ]


def test_the_job_runs_no_statement_while_the_switch_is_on() -> None:
    context = SimpleNamespace(pool=None, clock=None, config=SimpleNamespace(features=ON))
    assert jobs.switched_off(context) == 0


def test_a_running_work_vm_ends_on_both_devices_once_the_switch_is_off(scene: Moves) -> None:
    """The running placement ends `cancelled` with the reason `switched_off`, and both devices learn it on the paths
    they use anyway: the source's poll of its closed ticket and its late cancel, the target's orders and its next
    report. A placement that ended before keeps its reason; a second pass finds nothing."""
    ended, released = _running(scene)
    release = {"placement_id": released, "reason": "released"}
    assert scene.fleet.client(scene.short).post(CANCEL, json=release).json() == {"state": "cancelled"}
    session, placement = _running(scene)
    assert jobs.switched_off(_context(scene, ON)) == 0
    assert placements(scene, session) == [(scene.room.id, "running", None)]
    with switched_off(scene):
        assert jobs.switched_off(_context(scene, OFF)) == 1
        assert placements(scene, session) == [(scene.room.id, "cancelled", jobs.REASON)]
        assert placements(scene, ended) == [(scene.room.id, "cancelled", "released")]
        assert _ticket(scene, session) == [(True, None)]
        assert poll(scene, session) == {
            "state": "placed",
            "placement_id": placement,
            "device_id": scene.room.id,
            "placement_state": "cancelled",
            "reason": jobs.REASON,
        }
        late = {"placement_id": placement, "reason": "stopped"}
        assert scene.fleet.client(scene.short).post(CANCEL, json=late).json() == {"state": "cancelled"}
        assert scene.fleet.client(scene.room).get(STATE).json()["work_placements"] == []
        assert report(scene, scene.room, placement, "alive").json() == {"state": "cancelled"}
        assert jobs.switched_off(_context(scene, OFF)) == 0
        assert placements(scene, session) == [(scene.room.id, "cancelled", jobs.REASON)]


@pytest.mark.parametrize("state", ["placed", "accepted"])
def test_an_unstarted_work_vm_ends_only_when_its_source_fell_silent(scene: Moves, state: str) -> None:
    """While the source's ticket lives, and until `SILENT` after its time lapsed, the placement stays for the source's
    next poll to withdraw, whether its target accepted it or not. After that the job ends it: the ticket holds no grant
    and stays open, so a source that comes back is judged at once on the path of today's answers (a subagent, whose
    work VMs start only on its own full device, waits for its disk)."""
    scene.desk.online(scene.short, ROOMY)
    task, main = scene.task(state="working")
    session = child(scene, task, main)
    scene.desk.online(scene.short, FULL)
    answer = poll(scene, session)
    assert (answer["state"], answer["device_id"]) == ("placed", scene.room.id), answer
    if state == "accepted":  # the target's word gives the ticket's grant back
        assert report(scene, scene.room, answer["placement_id"], state).json() == {"state": state}
    with switched_off(scene):
        assert jobs.switched_off(_context(scene, OFF)) == 0
        _silent(scene, session, jobs.SILENT - timedelta(seconds=1))
        assert jobs.switched_off(_context(scene, OFF)) == 0
        assert placements(scene, session) == [(scene.room.id, state, None)]
        assert _ticket(scene, session) == [(False, scene.room.id if state == "placed" else None)]
        _silent(scene, session, jobs.SILENT)
        assert jobs.switched_off(_context(scene, OFF)) == 1
        assert placements(scene, session) == [(scene.room.id, "cancelled", jobs.REASON)]
        assert _ticket(scene, session) == [(False, None)]
        assert waits(poll(scene, session)) == ("waiting", "disk")
        assert placements(scene, session) == [(scene.room.id, "cancelled", jobs.REASON)]


def test_a_late_poll_of_a_size_only_another_class_offers_is_settled_after_the_job(scene: Moves) -> None:
    """The job runs first, then the source polls: the unstarted placement of 16 cores, a size the source's own class
    does not offer, ended `switched_off` while the source was silent, and its ticket stayed open. The late poll gets the
    final answer `impossible` (reason `disk`) and the ticket closes; the placement keeps the job's reason. A poll of 16
    cores on a ticket opened with another size stays refused and changes nothing."""
    session = placed_unoffered(scene)
    client = scene.fleet.client(scene.short)
    with switched_off(scene):
        _silent(scene, session, jobs.SILENT)
        assert jobs.switched_off(_context(scene, OFF)) == 1
        assert placements(scene, session) == [(scene.room.id, "cancelled", jobs.REASON)]
        assert _ticket(scene, session) == [(False, None)]
        resize = "UPDATE hub.work_start SET cpus = %s WHERE session_id = %s"
        scene.desk.execute(resize, 12, session)
        refused = client.post(PATH, json=sized(session, 7, 16))
        assert (refused.status_code, refused.json()["error"]) == (400, "request_invalid")
        assert _ticket(scene, session) == [(False, None)]
        scene.desk.execute(resize, 16, session)
        answer = client.post(PATH, json=sized(session, 7, 16)).json()
        assert (answer["state"], answer["reason"]) == (starts.IMPOSSIBLE, starts.DISK)
        assert _ticket(scene, session) == [(True, None)]
        assert placements(scene, session) == [(scene.room.id, "cancelled", jobs.REASON)]
        assert client.post(PATH, json=sized(session, 7, 16)).json() == {"state": "closed"}


def test_a_placement_that_ended_before_the_job_keeps_its_end_in_the_answer(scene: Moves) -> None:
    """A closed ticket does not always answer `cancelled` with `switched_off`: a VM whose target fell silent ends `lost`
    at the source's poll, the job finds nothing left to end, and the next poll answers the same end."""
    session, placement = _running(scene)
    with switched_off(scene):
        scene.desk.hub.clock.advance(int(ATTEMPT_LEASE.total_seconds()) + 1)
        lost = {
            "state": "placed",
            "placement_id": placement,
            "device_id": scene.room.id,
            "placement_state": "lost",
            "reason": REASON_LOST,
        }
        assert poll(scene, session) == lost
        assert jobs.switched_off(_context(scene, OFF)) == 0
        assert poll(scene, session) == lost


def test_a_ticket_another_transaction_holds_is_skipped_and_ended_by_a_later_pass(scene: Moves) -> None:
    """The job takes the ticket's row first and skips one another transaction holds (a poll, a report or a cancel locks
    the ticket before the placement): it never waits for a request, and a later pass ends the skipped placement."""
    session, _placement = _running(scene)
    held, release = threading.Event(), threading.Event()

    def hold() -> None:
        with scene.desk.hub.pool.connection() as connection, connection.transaction():
            connection.execute("SELECT 1 FROM hub.work_start WHERE session_id = %s FOR UPDATE", (session,))
            held.set()
            release.wait(30)

    holder = threading.Thread(target=hold)
    holder.start()
    try:
        assert held.wait(30)
        assert jobs.switched_off(_context(scene, OFF)) == 0
        assert placements(scene, session) == [(scene.room.id, "running", None)]
    finally:
        release.set()
        holder.join(30)
    assert jobs.switched_off(_context(scene, OFF)) == 1
    assert placements(scene, session) == [(scene.room.id, "cancelled", jobs.REASON)]


def test_a_pass_works_in_bounded_steps(scene: Moves, monkeypatch: pytest.MonkeyPatch) -> None:
    """At most `STEP` tickets a step and `PASS_STEPS` steps a pass: what is left is ended by the next pass."""
    sessions = [_running(scene)[0] for _ in range(3)]
    monkeypatch.setattr(jobs, "STEP", 1)
    monkeypatch.setattr(jobs, "PASS_STEPS", 2)
    assert [jobs.switched_off(_context(scene, OFF)) for _ in range(3)] == [2, 1, 0]
    for session in sessions:
        assert placements(scene, session) == [(scene.room.id, "cancelled", jobs.REASON)]


def test_a_step_sends_each_of_its_statements_once_however_many_tickets_it_takes(
    scene: Moves, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Two full steps of two tickets each - three running placements and an unstarted one whose source fell silent -
    and the step that finds none left: the tickets are read once per step, and every full step ends its placements and
    gives the grants of its tickets back with one statement each (ADR-1191 section 3), never one per ticket."""
    sessions = [_running(scene)[0] for _ in range(3)]
    unstarted, _placement = _placed(scene)
    _silent(scene, unstarted, jobs.SILENT)
    assert _ticket(scene, unstarted) == [(False, scene.room.id)]
    steps: list[Counter[str]] = []

    @contextmanager
    def counted(pool: Any) -> Iterator[Any]:
        sent: Counter[str] = Counter()
        steps.append(sent)
        with transaction(pool) as opened:

            def execute(statement: str, values: Any) -> Any:
                sent[statement] += 1
                return opened.execute(statement, values)

            yield SimpleNamespace(execute=execute)

    monkeypatch.setattr(jobs, "transaction", counted)
    monkeypatch.setattr(jobs, "STEP", 2)
    assert jobs.switched_off(_context(scene, OFF)) == 4
    full = {jobs.TICKETS: 1, jobs.END_PLACEMENTS: 1, jobs.GIVE_BACK: 1}
    assert steps == [full, full, {jobs.TICKETS: 1}]
    for session in (*sessions, unstarted):
        assert placements(scene, session) == [(scene.room.id, "cancelled", jobs.REASON)]
    assert _ticket(scene, unstarted) == [(False, None)]  # open, without its grant
