"""U-HUB-tasks (ADR-4581): the event path of the task states (`agent_hub.sessions.signals.follow_tasks`) holds the audit
lock for a short time however many tasks follow a device (`agent_hub.sessions.taskstate.settle_part`). Every task is
derived in the order of today, each part is announced after its own commit, a writer that waits gets the lock between
two parts, and a part that fails takes only the rest of its batch with it."""

from __future__ import annotations

import logging
import time
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from typing import Any
from uuid import UUID

import pytest

from agent_hub.audit import chain
from agent_hub.audit.chain import AUDIT_LOCK
from agent_hub.operations import jobs as operation_jobs
from agent_hub.sessions import signals as session_signals
from agent_hub.sessions import taskstate
from agent_hub.sessions.effects import Effects
from agent_hub.sessions.taskstate import settle_all
from tests.platform.hub.attention.support import Situation
from tests.platform.hub.attention.test_task_works_device import (
    SILENT,
    TASKS,
    WORKING,
    _lagging_lines,
    _offline_unseen,
    _resting,
    _states,
)

WAITING = (
    "SELECT count(*) FROM pg_catalog.pg_locks WHERE locktype = 'advisory' AND NOT granted AND classid = 0"
    " AND objid = %s::bigint::oid AND database = (SELECT oid FROM pg_catalog.pg_database"
    " WHERE datname = current_database())"
)


class Clock:
    """The clock of the parts in place of `time`: it goes on only by what a test adds."""

    def __init__(self) -> None:
        self.now = 0.0

    def monotonic(self) -> float:
        return self.now


def _timed(monkeypatch: pytest.MonkeyPatch, seconds: float, first: Callable[[str], None] | None = None) -> list[str]:
    """Each task takes `seconds` under the audit lock, and `first` is called with it before it is settled; the tasks in
    the order they were settled in."""
    clock = Clock()
    seen: list[str] = []

    def settled(connection: Any, tasks: Any, now: datetime, actor: Any, effects: Effects) -> list[UUID]:
        seen.extend(str(task) for task in tasks)
        clock.now += seconds
        if first is not None:
            first(seen[-1])
        return settle_all(connection, tasks, now, actor, effects)

    monkeypatch.setattr(taskstate, "time", clock)
    monkeypatch.setattr(taskstate, "settle_all", settled)
    return seen


@pytest.mark.parametrize(
    ("seconds", "batch", "ends"),
    [
        (0.001, 10, [5]),  # all fit into one hold
        (0.001, 2, [2, 4, 5]),  # no part has more tasks than a batch
        (0.02, 10, [2, 4, 5]),  # a third task would end after the bound
        (0.3, 10, [1, 2, 3, 4, 5]),  # a task longer than the bound is a part of its own
    ],
)
def test_the_event_path_holds_the_audit_lock_by_time_and_announces_each_part_after_its_commit(
    situation: Situation, monkeypatch: pytest.MonkeyPatch, *, seconds: float, batch: int, ends: list[int]
) -> None:
    monkeypatch.setattr(session_signals, "BATCH", batch)
    tasks = _resting(situation)
    _offline_unseen(situation)
    seen = _timed(monkeypatch, seconds)
    flushed: list[int] = []
    announced: list[str] = []

    class Flushed(Effects):
        def flush(self) -> None:
            with situation.hub.pool.connection() as other, other.transaction():
                chain.try_audit_lock(other)  # raises while the part holds the lock
            states = _states(situation, tasks)
            assert states == [SILENT] * len(seen) + [WORKING] * (TASKS - len(seen))
            flushed.append(len(seen))
            announced.extend(str(ids["task_id"]) for name, ids in self.signals if name == taskstate.SIGNAL)
            super().flush()

    monkeypatch.setattr(taskstate, "Effects", Flushed)
    context = situation.hub.app.state.hub
    assert session_signals.follow_device(context, UUID(situation.scene.device.id)) == TASKS
    assert seen == tasks
    assert flushed == ends
    assert announced == tasks


def test_a_writer_that_waits_gets_the_audit_lock_between_two_parts(
    situation: Situation, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The writer comes while the first part holds the lock. The next part queues behind it."""
    tasks = _resting(situation)
    _offline_unseen(situation)
    turns: list[int] = []

    def writer() -> None:
        with situation.hub.pool.connection() as connection, connection.transaction():
            chain.wait_audit_lock(connection)
            turns.append(len(seen))

    def first(task: str) -> None:
        if task != tasks[0]:
            return
        running.append(threads.submit(writer))
        until = time.monotonic() + 10
        while situation.desk.rows(WAITING, AUDIT_LOCK) == [(0,)]:
            assert time.monotonic() < until, "the writer never waited"
            time.sleep(0.01)

    running: list[Any] = []
    seen = _timed(monkeypatch, 0.3, first)
    with ThreadPoolExecutor(1) as threads:
        session_signals.follow_device(situation.hub.app.state.hub, UUID(situation.scene.device.id))
        running[0].result(timeout=10)
    assert turns == [1]
    assert seen == tasks
    assert _states(situation, tasks) == [SILENT] * TASKS


def test_a_part_that_fails_keeps_the_parts_before_it_and_the_batches_after_it(
    situation: Situation, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    """Batches of three, a part per task, the second task fails: it and the third are logged, and only they are left to
    the comparison."""
    monkeypatch.setattr(session_signals, "BATCH", 3)
    tasks = _resting(situation)
    _offline_unseen(situation)

    def first(task: str) -> None:
        if task == tasks[1] and seen.count(task) == 1:
            raise RuntimeError("part down")

    seen = _timed(monkeypatch, 0.3, first)
    context = situation.hub.app.state.hub
    device = situation.scene.device.id
    with caplog.at_level(logging.ERROR, logger="agent_hub.sessions"):
        assert session_signals.follow_device(context, UUID(device)) == TASKS
    assert seen == [tasks[0], tasks[1], tasks[3], tasks[4]]
    assert _states(situation, tasks) == [SILENT, WORKING, WORKING, SILENT, SILENT]
    failed = [record for record in caplog.records if "follow_device_failed" in record.getMessage()]
    assert [record.getMessage() for record in failed] == [
        f"sessions.follow_device_failed device={device} tasks={tasks[1]},{tasks[2]}"
    ]
    assert failed[0].exc_info is not None
    with caplog.at_level(logging.WARNING, logger="agent_hub.operations"):
        assert operation_jobs.settle_lagging(context) == 2
    assert _states(situation, tasks) == [SILENT] * TASKS
    assert _lagging_lines(caplog)
