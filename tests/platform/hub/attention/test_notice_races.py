"""U-HUB-attention (notifications that race, ADR-4783 section 2): a signal that arrives after its task went on tells
nothing, the rest that follows is told once, two hub processes that tell the same thing at once write one notice, and a
rule whose wait for a lock was refused runs again."""

from __future__ import annotations

import threading
import time
from collections.abc import Callable, Iterator
from datetime import timedelta
from typing import Any
from uuid import UUID

import pytest

from agent_hub import signals as hub_signals
from agent_hub.attention import signals as attention_signals
from agent_hub.attention import store
from agent_hub.audit.chain import wait_audit_lock
from agent_hub.notifications import rules, signals
from agent_hub.sessions.effects import Effects
from agent_hub.sessions.taskstate import HUB, lock_task, settle
from agent_hub.sessions.work import RETRY_STARTS
from tests.platform.hub.attention.support import Situation
from tests.platform.hub.lock_waits import LIMIT, STEP, until_waiting
from tests.platform.hub.operations.support import open_step
from tests.platform.hub.operations.test_person_request import _worker
from tests.platform.hub.operations.test_task_delivered import checked

pytestmark = pytest.mark.usefixtures("bound")


@pytest.fixture
def late(situation: Situation) -> Iterator[Callable[[], None]]:
    """Holds the notification worker when called first and lets it go when called again: what was queued in between is
    delivered late."""
    go = threading.Event()
    held: list[bool] = []

    def hold(_context: Any) -> None:
        go.wait(3 * LIMIT)

    def toggle() -> None:
        if held:
            go.set()
            signals.wait()
            return
        signals.wait()
        held.append(True)
        signals.queue(hold)

    yield toggle
    go.set()


def _told(situation: Situation, kind: str) -> list[str]:
    """The tasks of the notices of `kind`, each as often as it was told."""
    signals.wait()
    return [
        str(row[0])
        for row in situation.desk.rows(
            "SELECT task_id::text FROM hub.notification WHERE kind = %s ORDER BY created_at, id", kind
        )
    ]


def _state(situation: Situation, task: str) -> str:
    return str(situation.desk.rows("SELECT state FROM hub.task WHERE id = %s", task)[0][0])


def _held_back(situation: Situation) -> tuple[str, str]:
    """A turn of 30 s that ended in the wait for its continuation, so nobody was told of its end."""
    task, session = situation.working()
    until = situation.hub.clock() + timedelta(minutes=20)
    situation.desk.execute("UPDATE hub.session SET retry_wait_until = %s WHERE id = %s", until, session)
    situation.hub.clock.advance(30)
    situation.step(session, "idle")
    assert situation.kind(task) == ("blocked", "model_retry")
    assert _told(situation, rules.TASK_IDLE) == []
    return task, session


def _at_rest(situation: Situation) -> str:
    """The same task once its wait is over: its end is still to be told."""
    task, session = _held_back(situation)
    situation.desk.execute("UPDATE hub.task_attention SET category = 'done', reason = 'idle' WHERE task_id = %s", task)
    situation.desk.execute("UPDATE hub.session SET retry_wait_until = NULL WHERE id = %s", session)
    return task


def test_a_wait_an_open_step_hides_is_not_told_as_rest(situation: Situation) -> None:
    """Red before: the record of an open step names its person and nothing of the continuation to come, so a late signal
    of an earlier rest told the owner that the task rests. Its end is told once nothing continues it."""
    _asking, session = situation.ops.session()
    task = open_step(situation.ops, session, situation.scene.writer.id)
    worker = _worker(situation.ops, task)
    situation.step(worker, "working")
    until = situation.hub.clock() + timedelta(minutes=20)
    situation.desk.execute("UPDATE hub.session SET retry_wait_until = %s WHERE id = %s", until, worker)
    situation.hub.clock.advance(30)
    situation.step(worker, "idle")
    shown = (
        "SELECT t.state, t.state_reason, a.reason, a.need FROM hub.task t"
        " JOIN hub.task_attention a ON a.task_id = t.id WHERE t.id = %s"
    )
    assert situation.desk.rows(shown, task) == [("pending", "model_retry", "assigned", None)]
    hub_signals.emit("task.state", task_id=UUID(task), state="idle")
    hub_signals.emit(store.RESTED, task_id=UUID(task))
    assert _told(situation, rules.TASK_IDLE) == []
    situation.hub.clock.advance(20 * 60 + RETRY_STARTS.total_seconds())
    _settle(situation, task)
    assert _state(situation, task) == "idle"
    assert _told(situation, rules.TASK_IDLE) == [task]


def _settle(situation: Situation, task: str) -> None:
    """The row of the task follows what is, as the jobs of the hub settle it."""
    effects = Effects()
    with situation.hub.pool.connection() as connection, connection.transaction():
        wait_audit_lock(connection)
        settle(connection, task, situation.hub.clock(), HUB, effects)
    effects.flush()


@pytest.mark.parametrize("seconds", [0, 30])
def test_a_wait_that_ended_before_the_work_went_on_is_not_told_as_rest(
    situation: Situation, late: Callable[[], None], seconds: int
) -> None:
    """Red before: the record of a task that works holds nothing back, so the late `attention.rested` told its owner
    that the task waits. The rest after that work is told once, whether the work was short or long."""
    task, session = _held_back(situation)
    assert checked(situation.ops, session) == "ok"
    situation.hub.clock.advance(20 * 60 + RETRY_STARTS.total_seconds())
    late()
    assert attention_signals.follow_times(situation.hub.app.state.hub) == 1
    assert situation.kind(task) == ("done", "idle")  # `attention.rested` is queued
    situation.step(session, "working")
    assert _state(situation, task) == "working"
    late()
    assert _told(situation, rules.TASK_IDLE) == []
    situation.hub.clock.advance(seconds)
    situation.step(session, "idle")
    assert _state(situation, task) == "idle"
    assert _told(situation, rules.TASK_IDLE) == [task]
    hub_signals.emit(store.RESTED, task_id=UUID(task))  # the same rest again
    hub_signals.emit("task.state", task_id=UUID(task), state="idle")
    assert _told(situation, rules.TASK_IDLE) == [task]


def test_a_wait_that_ended_without_a_turn_is_told_before_the_row_of_its_task_follows(situation: Situation) -> None:
    """Red without `stands_still` in the rule: the job of the times settles the row with the record, but another refresh
    that comes first lets only the record follow. It says that the task rests, while its row still is `pending`, and
    the notice waited for the row. The settling tells nothing again."""
    task, session = _held_back(situation)
    assert checked(situation.ops, session) == "ok"
    situation.hub.clock.advance(20 * 60 + RETRY_STARTS.total_seconds())
    assert situation.refresh(task)
    assert situation.kind(task) == ("done", "idle")
    row = situation.desk.rows("SELECT state, state_reason FROM hub.task WHERE id = %s", task)[0]
    assert row == ("pending", "model_retry")
    assert _told(situation, rules.TASK_IDLE) == [task]
    _settle(situation, task)
    assert _state(situation, task) == "idle"
    assert _told(situation, rules.TASK_IDLE) == [task]


def test_a_failure_the_task_left_behind_is_not_told(situation: Situation, late: Callable[[], None]) -> None:
    """Red before: the late `task.state` of the failure told it of a task that starts again."""
    task, session = situation.working()
    late()
    situation.step(session, "failed", "oom")
    assert _state(situation, task) == "failed"
    situation.desk.execute("UPDATE hub.task SET state = 'scheduling', state_reason = NULL WHERE id = %s", task)
    late()
    assert _told(situation, rules.TASK_FAILED) == []


def test_the_end_of_a_task_its_agent_closed_is_still_told(situation: Situation) -> None:
    """The close comes in the transaction that ends the turn, so the signal always finds the task closed."""
    task = _at_rest(situation)
    now = situation.hub.clock()
    situation.desk.execute("UPDATE hub.task SET state = 'closed', closed_at = %s WHERE id = %s", now, task)
    situation.desk.execute("UPDATE hub.task_attention SET reason = 'closed' WHERE task_id = %s", task)
    hub_signals.emit("task.state", task_id=UUID(task), state="idle")
    assert _told(situation, rules.TASK_IDLE) == [task]


def _at_once(
    situation: Situation, monkeypatch: pytest.MonkeyPatch, rule: str, emits: list[Callable[[], None]], piece: int = 0
) -> None:
    """Run the work two signals queue in two transactions at once, as two hub processes do: the first one decided and
    wrote and has not committed when the second one begins, and it commits once the second one waits for it. Both must
    decide to the end: the first one writes one row, the second one sees it and writes none. `piece`: which piece of
    work of the signal runs `rule`."""
    context = situation.hub.app.state.hub
    queued: list[signals.Work] = []
    decided: list[int] = []  # the rows of each decision that was not refused, in the order of their ends
    failures: list[BaseException] = []
    wrote, commit = threading.Event(), threading.Event()
    real = getattr(rules, rule)

    def keep(work: signals.Work, _lane: str = signals.NOTIFICATIONS) -> bool:
        queued.append(work)
        return True

    def open_after(*args: Any) -> list[rules.Notification]:
        rows: list[rules.Notification] = real(*args)
        if not wrote.is_set():
            assert len(rows) == 1
            wrote.set()
            assert commit.wait(3 * LIMIT)
        decided.append(len(rows))
        return rows

    def drain(works: list[signals.Work]) -> None:  # a refused wait queues the work again
        try:
            while works:
                works.pop(0)(context)
        except BaseException as error:  # a thread ends without a word, and the test would pass without its decision
            failures.append(error)

    signals.wait()
    with monkeypatch.context() as patch:
        patch.setattr(signals, "_queue", keep)
        patch.setattr(rules, rule, open_after)
        works = []
        for emit in emits:
            emit()
            works.append(queued[piece])
            queued.clear()
        queued.append(works[1])
        first = threading.Thread(target=drain, args=([works[0]],))
        second = threading.Thread(target=drain, args=(queued,))
        first.start()
        try:
            assert wrote.wait(LIMIT), failures
            second.start()
            until_waiting(situation.hub.pool, what="the second decision")
        finally:
            commit.set()
            first.join(LIMIT)
        second.join(LIMIT)
        assert not first.is_alive()
        assert not second.is_alive()
    assert failures == []
    assert decided == [1, 0]


@pytest.mark.parametrize("order", ["state first", "rested first"])
def test_one_rest_told_by_two_processes_at_once_is_one_notice(
    situation: Situation, monkeypatch: pytest.MonkeyPatch, order: str
) -> None:
    """Red before: neither transaction saw the uncommitted row of the other, and both rows stayed."""
    task = _at_rest(situation)
    emits = [
        lambda: signals.on_task_state("task.state", {"task_id": UUID(task), "state": "idle"}),
        lambda: signals.on_rested(store.RESTED, {"task_id": UUID(task)}),
    ]
    _at_once(situation, monkeypatch, "task_rule", emits if order == "state first" else emits[::-1])
    assert _told(situation, rules.TASK_IDLE) == [task]


@pytest.mark.parametrize(
    ("rule", "piece", "kind"),
    [("attention_rule", 0, rules.TASK_ATTENTION), ("request_rule", 1, rules.DEVICE_NEEDED)],
)
def test_a_missing_computer_two_tasks_name_at_once_is_told_once(
    situation: Situation, monkeypatch: pytest.MonkeyPatch, rule: str, piece: int, kind: str
) -> None:
    """Red before: the cause concerns the workgroup, and each of its two tasks told it, to the owner and the admin."""
    wg, owner = situation.desk.wg, situation.scene.writer.id

    def occasion() -> Callable[[], None]:
        task = situation.insert_task(wg, owner, state="scheduling")
        situation.desk.execute("UPDATE hub.task SET state_reason = 'no_device' WHERE id = %s", task)
        situation.insert_record(task, wg, owner, ("needs_decision", "device_missing"), situation.hub.clock())
        ids = {"task_id": UUID(task), "category": "needs_decision", "reason": "device_missing", "seq": 1}
        return lambda: signals.on_task_attention("task.attention", {**ids, "task_state": "scheduling"})

    _at_once(situation, monkeypatch, rule, [occasion(), occasion()], piece)
    assert len(_told(situation, kind)) == 1


def test_a_task_that_goes_on_while_its_notice_waits_is_not_told(
    situation: Situation, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Red without the second look under the locks: the look before them found the end of a turn still to be told, and
    the writer the rule then waited for let the task go on."""
    task = _at_rest(situation)
    signals.wait()
    decided: list[int] = []
    real = rules.task_rule

    def counted(*args: Any) -> list[rules.Notification]:
        rows = real(*args)
        decided.append(len(rows))
        return rows

    monkeypatch.setattr(rules, "task_rule", counted)
    # one long wait: a refused one would begin again with the look before the locks
    monkeypatch.setattr(signals, "WAITS_MS", (int(LIMIT * 1000),))
    monkeypatch.setattr(signals, "HOLDING_MS", int(LIMIT * 1000))
    with situation.hub.pool.connection() as holder, holder.transaction():
        assert lock_task(holder, task) is not None
        hub_signals.emit(store.RESTED, task_id=UUID(task))
        until_waiting(situation.hub.pool, what="the notice")
        holder.execute("UPDATE hub.task SET state = 'working', state_reason = NULL WHERE id = %s", (task,))
    assert _told(situation, rules.TASK_IDLE) == []
    assert decided == [0]


def test_a_refused_wait_for_the_task_is_repeated_and_loses_no_notice(situation: Situation) -> None:
    """Red before: the rule took no lock. Another writer holds the task for longer than one wait of the worker."""
    task = _at_rest(situation)
    signals.wait()
    before = signals._queued[signals.NOTIFICATIONS]
    with situation.hub.pool.connection() as holder, holder.transaction():
        assert lock_task(holder, task) is not None
        hub_signals.emit(store.RESTED, task_id=UUID(task))
        deadline = time.monotonic() + LIMIT
        while signals._queued[signals.NOTIFICATIONS] < before + 2:  # the signal's piece, then its repetition
            assert time.monotonic() < deadline
            time.sleep(STEP)
    assert _told(situation, rules.TASK_IDLE) == [task]
