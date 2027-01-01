"""The job `runplace.switched_off` (ADR-1776, `agent_hub.runplace.jobs`): while the switch `placed_test_runs` is off,
the hub ends every live attempt of a placed run and closes every open ticket of kind `run`, which no device can carry
any further then; while it is on, the job runs no statement.

The scene of `test_run_placement.py` (two certified platform devices that announced `run.placed`) on the suite's hub,
whose switch is on: the runs are placed, accepted and started through the real routes, then the job runs as the
switch-off hub's job would (`_context`).
"""

from __future__ import annotations

import threading
from types import SimpleNamespace
from typing import Any

import pytest

from agent_hub import signals
from agent_hub.features import PLACED_TEST_RUNS, WORK_VM_ONE_CORE_ALL, Switches
from agent_hub.jobs.runner import Job
from agent_hub.runplace import jobs
from tests.platform import feature_switches
from tests.platform.hub.capacity.test_moves import Moves
from tests.platform.hub.capacity.test_run_placement import CANCEL, REPORT, attempts, operation, placed, poll, scene

__all__ = ["scene"]

OFF = feature_switches.without(WORK_VM_ONE_CORE_ALL, PLACED_TEST_RUNS)
ON = feature_switches.without(WORK_VM_ONE_CORE_ALL)


def _context(scene: Moves, switches: Switches) -> Any:
    hub = scene.desk.hub
    return SimpleNamespace(pool=hub.pool, clock=hub.clock, config=SimpleNamespace(features=switches))


def _tickets(scene: Moves, session: str) -> list[tuple[Any, ...]]:
    return scene.desk.rows(
        "SELECT closed_at IS NOT NULL, target::text FROM hub.work_start WHERE session_id = %s AND kind = 'run'", session
    )


def _report(scene: Moves, answer: dict[str, Any], event: str, **extra: Any) -> dict[str, Any]:
    target = scene.short if answer["device_id"] == scene.short.id else scene.room
    body = {"placement_id": answer["placement_id"], "event": event, **extra}
    found = scene.fleet.client(target).post(REPORT, json=body)
    assert found.status_code == 200, found.text
    return dict(found.json())


def _runs(scene: Moves) -> dict[str, str]:
    """Four runs of four sessions, by what each holds: `cancelled` (its source cancelled it before), `running` (its
    attempt started, its ticket closed at the start), `placed` (its attempt lives, its ticket granted) and `waiting`
    (an open ticket without an attempt: no device had announced `run.placed` at its poll, so it waits `ineligible`)."""
    found: dict[str, str] = {}
    for name in ("cancelled", "running", "placed", "waiting"):
        _, found[name] = scene.task(state="working")
    answers = {}
    for name in ("cancelled", "running", "placed", "waiting"):
        if name == "waiting":
            scene.desk.execute("UPDATE hub.device SET features = array_remove(features, 'run.placed')")
        answers[name] = poll(scene, found[name], operation(scene, found[name])).json()
        if name == "waiting":
            placed(scene, scene.short, scene.room)
        if name == "cancelled":
            cancel = {"placement_id": answers[name]["placement_id"], "reason": "operation_ended"}
            assert scene.fleet.client(scene.short).post(CANCEL, json=cancel).json()["state"] == "cancelled"
        if name == "running":
            assert _report(scene, answers[name], "accepted")["state"] == "accepted"
            assert _report(scene, answers[name], "started", token="c" * 32) == {"state": "running", "go": True}
    assert [answers[name]["state"] for name in ("running", "placed")] == ["placed", "placed"]
    assert (answers["waiting"]["state"], answers["waiting"]["reason"]) == ("unplaced", "ineligible"), answers["waiting"]
    return found


def test_the_job_is_registered_once() -> None:
    (job,) = jobs.JOBS
    assert isinstance(job, Job)
    assert (job.name, job.interval_seconds) == ("runplace.switched_off", jobs.INTERVAL_SECONDS)
    assert job.run is jobs.switched_off


def test_the_job_ends_every_live_run_once_the_switch_is_off(scene: Moves) -> None:
    """Every live attempt ends `cancelled` with the reason `switched_off`, a started one as well; every ticket of kind
    `run` is closed, the waiting one too; an attempt that ended before keeps its state and reason. A second pass finds
    nothing. While the switch is on, the job changes nothing."""
    runs = _runs(scene)
    before = {name: attempts(scene, session) for name, session in runs.items()}
    assert jobs.switched_off(_context(scene, ON)) == 0
    assert {name: attempts(scene, session) for name, session in runs.items()} == before
    assert _tickets(scene, runs["waiting"]) == [(False, None)]
    # two attempts ended (running, placed) and two tickets closed (placed, waiting); the running one's ticket closed at
    # its start and the cancelled one's by its cancel
    assert jobs.switched_off(_context(scene, OFF)) == 2 + 2
    assert attempts(scene, runs["cancelled"]) == [(before["cancelled"][0][0], "cancelled", "operation_ended")]
    for name in ("running", "placed"):
        assert attempts(scene, runs[name]) == [(before[name][0][0], "cancelled", jobs.REASON)], name
    assert attempts(scene, runs["waiting"]) == []
    for name, session in runs.items():
        assert _tickets(scene, session) == [(True, None)], name
    assert scene.desk.rows(
        "SELECT count(*) FROM hub.run_placement WHERE state IN ('placed', 'accepted', 'running')"
    ) == [(0,)]
    assert jobs.switched_off(_context(scene, OFF)) == 0


def test_the_job_names_the_task_of_each_attempt_it_ended_after_the_commit(
    scene: Moves, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The state of such a task follows the signal, never the comparison 30 seconds later (KONZEPT E-105)."""
    runs = _runs(scene)
    live = "SELECT count(*) FROM hub.run_placement WHERE task_id = %s AND state IN ('placed', 'accepted', 'running')"
    sent: list[tuple[str, str]] = []

    def noted(name: str, **ids: Any) -> int:
        assert scene.desk.rows(live, ids["task_id"]) == [(0,)]  # another connection sees the end: it is committed
        sent.append((name, str(ids["task_id"])))
        return 0

    monkeypatch.setattr(signals, "emit", noted)
    assert jobs.switched_off(_context(scene, ON)) == 0
    assert sent == []
    jobs.switched_off(_context(scene, OFF))
    ended = "SELECT task_id::text FROM hub.session WHERE id = ANY(%s::uuid[]) ORDER BY task_id"
    tasks = [row[0] for row in scene.desk.rows(ended, [runs["running"], runs["placed"]])]
    assert sent == [("run.placement", task) for task in tasks]
    sent.clear()
    jobs.switched_off(_context(scene, OFF))
    assert sent == []


def test_a_ticket_another_transaction_holds_is_skipped_and_ended_by_a_later_pass(scene: Moves) -> None:
    """The job takes the ticket's row first and skips one another transaction holds (the source's poll, a report or a
    cancel lock the ticket before the attempt): it never waits for a request, and a later pass ends the skipped run."""
    _, session = scene.task(state="working")
    answer = poll(scene, session, operation(scene, session)).json()
    assert answer["state"] == "placed"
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
        assert attempts(scene, session) == [(answer["device_id"], "placed", None)]
    finally:
        release.set()
        holder.join(30)
    assert jobs.switched_off(_context(scene, OFF)) == 2
    assert attempts(scene, session) == [(answer["device_id"], "cancelled", jobs.REASON)]


def test_a_pass_works_in_bounded_steps(scene: Moves, monkeypatch: pytest.MonkeyPatch) -> None:
    """At most `STEP` tickets a step and `PASS_STEPS` steps a pass: what is left is ended by the next pass."""
    runs = _runs(scene)
    monkeypatch.setattr(jobs, "STEP", 1)
    monkeypatch.setattr(jobs, "PASS_STEPS", 2)
    first = jobs.switched_off(_context(scene, OFF))
    second = jobs.switched_off(_context(scene, OFF))
    assert (first, second) == (1 + 2, 1), (first, second)  # running (its attempt), placed (attempt and ticket); waiting
    assert jobs.switched_off(_context(scene, OFF)) == 0
    for name, session in runs.items():
        assert _tickets(scene, session) == [(True, None)], name
