"""U-HUB-coordinator-step-job (ADR-3487 point 5): the end of a merge request and the stop of a link reach the
coordinator's step without the job `coordinator.sweep`, and a finished head the step leaves alone gets no closing
record. Against a real PostgreSQL; only `coordinator.step` runs after the event."""

from __future__ import annotations

import math
from collections.abc import Iterator
from datetime import timedelta
from uuid import UUID

import pytest

from agent_hub.automerge import hubdecide
from agent_hub.automerge import store as links
from agent_hub.coordinator import jobs, machine, noted, store
from agent_hub.merging import policy
from tests.platform.hub.coordinator.test_coordinator import (
    HEAD,
    NUMBER,
    REPO,
    _another,
    _driver,
    _now,
    _state,
    _sweep,
)
from tests.platform.hub.coordinator.test_finished import finished, linked, request, stopped
from tests.platform.hub.coordinator.test_step_job import _context, _ready
from tests.platform.hub.operations.support import Ops

pytestmark = pytest.mark.usefixtures("leads")
NEWER = "e" * 40
"""The head of the task's newer pull request `NUMBER + 1`."""


@pytest.fixture(autouse=True)
def alone(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    """The hub hands its merges to its executor, and no note or wait of another test is left."""
    monkeypatch.setattr(noted, "NOTED", noted.Noted())
    monkeypatch.setattr(jobs, "_stepped", {})
    monkeypatch.setattr(jobs, "_waiting", {})
    monkeypatch.setattr(jobs, "_alarm", [math.inf])
    monkeypatch.setattr(jobs, "_unread", [0])
    policy.set_hand_over(True)
    yield
    policy.set_hand_over(False)


def records(ops: Ops) -> list[tuple[int, str]]:
    """The closing records of the hub: the number and the head of each."""
    return list(ops.desk.rows("SELECT number, head_sha FROM hub.pull_record WHERE kind = 'closing' ORDER BY number"))


def test_a_persons_cancel_reaches_the_step_without_a_sweep(ops: Ops) -> None:
    """No link tells the hub of the end. Red before: `merge_pending` until the next sweep."""
    now = _now(ops)
    task, _session_id, _repo = finished(ops)
    request(ops, "queued", None, now, "owner")
    _sweep(ops, now)
    assert _state(ops, task).wait_reason == "merge_pending"
    assert noted.NOTED.take()[0] == []  # nothing ended yet
    [(ident,)] = ops.desk.rows("SELECT id::text FROM hub.merge_request")
    path = f"/v1/workgroups/{ops.desk.wg}/merge-requests/{ident}/cancel"
    answer = ops.scene.admin.browser.post(path, json={})
    assert (answer.status_code, answer.json()["state"]) == (200, "cancelled")
    jobs.step_noted(_context(ops, now))
    assert _state(ops, task).wait_reason == "person_merge"


def test_a_stopped_link_reaches_the_step_without_a_sweep(ops: Ops) -> None:
    """Red before: the job `merge_stopped` came with the next sweep."""
    now = _now(ops)
    task, _session_id, repo = linked(ops)
    _sweep(ops, now)
    noted.NOTED.take()
    request(ops, "refused", "head_checks", now)
    stopped(ops)
    assert not hubdecide.note_end((UUID(repo), NUMBER), ["waiting"])  # no end: nothing is due
    assert jobs.step_noted(_context(ops, now)) == 0
    assert hubdecide.note_end((UUID(repo), NUMBER), [links.STOPPED])
    assert jobs.step_noted(_context(ops, now)) == 1
    order = _state(ops, task).order
    assert order is not None
    assert (order.kind, order.reason) == ("ask", "merge_stopped")


def _unseen(ops: Ops, task: str, repo: str) -> None:
    """The step has decided nothing yet, and the task has a newer pull request beside the finished one."""
    ops.desk.execute("UPDATE hub.task_mode SET driver_state = '{}' WHERE task_id = %s", task)
    _another(ops, task, repo, NUMBER + 1, NEWER)


def test_an_older_finished_head_gets_its_closing_record_without_a_job(ops: Ops) -> None:
    """Beside the task's newest pull request, which has none."""
    now = _now(ops)
    task, _session_id, repo = finished(ops)
    _unseen(ops, task, repo)
    for later in (timedelta(), timedelta(minutes=1)):  # the second pass adds no second record
        _sweep(ops, now + later)
        newest = _state(ops, task)
        assert (newest.number, newest.closed_head) == (NUMBER + 1, False)
        older = machine.State.of(_driver(ops, task)[store.OTHERS][store.key_of(REPO, NUMBER)])
        assert (older.step, older.order, older.closed_head) == ("done", None, True)
        assert records(ops) == [(NUMBER, HEAD)]


@pytest.mark.parametrize("older", [False, True], ids=["the newest", "an older one"])
def test_a_finished_head_the_step_leaves_alone_gets_no_closing_record(ops: Ops, older: bool) -> None:
    """The hub just recorded its own Ready of the head: the step decides nothing of it, so it closes nothing either;
    the sweep does both."""
    now = _now(ops)
    task, _session_id, repo = finished(ops)
    if older:
        _unseen(ops, task, repo)
    else:
        ops.desk.execute("UPDATE hub.task_mode SET driver_state = '{}' WHERE task_id = %s", task)
    _ready(ops, repo, NUMBER, HEAD, now - timedelta(seconds=1))
    noted.note_task(UUID(task))
    jobs.step_noted(_context(ops, now))
    assert (_state(ops, task).number == NUMBER + 1) is older  # the other pull request was decided
    assert records(ops) == []
    _sweep(ops, now + timedelta(seconds=1))
    assert records(ops) == [(NUMBER, HEAD)]
