"""U-HUB-capacity (ADR-1191, rule E-87; ML-14 of ADR-2020): the job `capacity.rebalance` waits for no lock.

Every step of the job takes the global audit lock (`AUDIT_LOCK`) only with a try that answers at once
(`audit.chain.try_audit_lock`) and every task and session row `SKIP LOCKED`. While another transaction holds the audit
lock, the step is rolled back (`AuditHeld`) and tried again in a new transaction within the round's retry time
(`agent_hub.capacity.steps`); a step that still finds it held is skipped and counted, and the round goes on with the
next item. The tests below hold a lock in a transaction of their own, in the test's thread, through the hub's real code
and the scenes of `test_moves`, `test_stuck` and `test_balance_moves`: a round that waited for that lock would never
return (the test's timeout ends it). For those rounds the retry times are short (`short_retries`); one test lets the
holder go while the step is retried.
"""

from __future__ import annotations

import threading
from collections import Counter
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import timedelta

import pytest

from agent_hub.audit.chain import AUDIT_LOCK, AuditHeld, try_audit_lock
from agent_hub.capacity import marks, rebalance, steps
from tests.platform.hub.capacity.test_balance_moves import calm, marked, tasks
from tests.platform.hub.capacity.test_moves import ROOM, SHORT, Moves
from tests.platform.hub.capacity.test_stuck import STUCK, Rule, flag, waits
from tests.platform.hub.device.support import Fleet, org_device_scene
from tests.platform.hub.orgs.support import World
from tests.platform.hub.tasks.support import Desk

pytestmark = pytest.mark.timeout(120)


@pytest.fixture
def scene(world: World, fleet: Fleet) -> Rule:
    """The scene of `test_moves` (`S` short, `B` with room); `rebalance.run` is a whole round of the job, `Rule.run`
    the clearing of overdue marks and the queue rule of ADR-953 alone."""
    desk = Desk(org_device_scene(world))
    desk.online(desk.scene.device, SHORT)
    desk.online(desk.scene.other_device, ROOM)
    return Rule(desk, fleet)


@pytest.fixture
def short_retries(monkeypatch: pytest.MonkeyPatch) -> None:
    """Retry times of a few tries, for rounds that run while the test holds the audit lock throughout."""
    monkeypatch.setattr(steps, "STEP_RETRY_SECONDS", 0.05)
    monkeypatch.setattr(steps, "ROUND_RETRY_SECONDS", 0.5)


@contextmanager
def audit_held(moves: Moves) -> Iterator[None]:
    """Another transaction holds the global audit lock while the block runs, as every audited write does until its
    commit."""
    with moves.desk.hub.pool.connection() as holder, holder.transaction():
        holder.execute("SELECT pg_catalog.pg_advisory_xact_lock(%s)", (AUDIT_LOCK,))
        yield


@contextmanager
def skipped() -> Iterator[Counter[str]]:
    """The steps skipped while the block runs, per kind (`steps.SKIPPED`)."""
    before = Counter(steps.SKIPPED)
    found: Counter[str] = Counter()
    yield found
    found.update(steps.SKIPPED - before)


def test_the_lock_is_tried_without_waiting_and_again_by_its_holder(scene: Rule) -> None:
    """`try_audit_lock` raises `AuditHeld` at once while another transaction holds the lock; a transaction that holds
    it already takes it again."""
    with (
        audit_held(scene),
        scene.desk.hub.pool.connection() as connection,
        connection.transaction(),
        pytest.raises(AuditHeld),
    ):
        try_audit_lock(connection)
    with scene.desk.hub.pool.connection() as connection, connection.transaction():
        try_audit_lock(connection)
        try_audit_lock(connection)


@pytest.mark.usefixtures("short_retries")
def test_every_release_of_a_short_device_is_tried_and_skipped_while_the_lock_stays_held(scene: Rule) -> None:
    """The releases of ADR-631 (`rebalance._locked`): two tasks on the short device, the lock held for the whole round
    - each step is tried again, then skipped and counted, and the round goes on with the next one instead of ending;
    without a holder the next round asks both."""
    _task, session = scene.task()
    _other, other_session = scene.task()
    scene.make_short()
    with skipped() as found, audit_held(scene):
        assert rebalance.run(scene.context) == 0
    assert found == Counter({"release": 2})
    assert (scene.mark(session).open, scene.mark(other_session).open) == (False, False)
    assert rebalance.run(scene.context) == 2
    assert (scene.mark(session).target, scene.mark(other_session).target) == (scene.room.id, scene.room.id)


def test_a_step_is_done_in_the_same_round_once_the_holder_lets_go(scene: Rule) -> None:
    """A hold shorter than the step's retry time costs the step no round: the holder lets go after 150 ms, while the
    round tries the release again, and the same round asks it; nothing is skipped."""
    _task, session = scene.task()
    scene.make_short()
    taken, done = threading.Event(), threading.Event()

    def hold() -> None:
        with scene.desk.hub.pool.connection() as holder, holder.transaction():
            holder.execute("SELECT pg_catalog.pg_advisory_xact_lock(%s)", (AUDIT_LOCK,))
            taken.set()
            done.wait(0.15)

    thread = threading.Thread(target=hold, name="audit-holder")
    thread.start()
    assert taken.wait(10)
    try:
        with skipped() as found:
            assert rebalance.run(scene.context) == 1
    finally:
        done.set()
        thread.join(10)
    assert found == Counter()
    assert scene.mark(session).target == scene.room.id


@pytest.mark.usefixtures("short_retries")
def test_an_overdue_mark_is_cleared_in_the_next_round_after_a_held_lock(scene: Rule) -> None:
    """`marks.expire`: the mark nobody answered stays open while the lock is held (the step is skipped and counted),
    and the next round clears it."""
    _task, session = scene.task()
    scene.make_short()
    assert rebalance.run(scene.context) == 1
    scene.desk.hub.clock.advance(marks.RELEASE_TIMEOUT + marks.DELIVERY_WINDOW + 1)
    scene.desk.online(scene.short, SHORT)
    with skipped() as found, audit_held(scene):
        rebalance.expire_overdue(scene.context)
    assert found == Counter({"expire": 1})
    assert scene.mark(session).open
    rebalance.expire_overdue(scene.context)
    assert not scene.mark(session).open


@pytest.mark.usefixtures("short_retries")
def test_a_stuck_start_moves_in_the_next_round_after_a_held_lock(scene: Rule) -> None:
    """The queue rule of ADR-953 (`stuck.consider` through `rebalance.consider`): no request and no `task.queue_wait`
    row while the lock is held; the next round asks the release and records `moving`."""
    task, session = scene.task()
    scene.queue(scene.short, task, waited=STUCK)
    with skipped() as found, audit_held(scene):
        assert scene.run() == 0
    assert found == Counter({"stuck": 1})
    assert (scene.mark(session).requested_at, waits(scene, task)) == (None, [])
    assert scene.run() == 1
    assert [detail["outcome"] for detail in waits(scene, task)] == ["moving"]


@pytest.mark.usefixtures("short_retries")
def test_a_stuck_start_without_room_says_so_in_the_next_round_after_a_held_lock(scene: Rule) -> None:
    """`stuck.record` reads the once-per-cooldown rows under the audit lock: while it is held, no row and no wait;
    the next round records `no_room` once."""
    task, session = scene.task()
    scene.desk.online(scene.room, SHORT)
    scene.queue(scene.short, task, waited=STUCK)
    with skipped() as found, audit_held(scene):
        assert scene.run() == 0
    assert found == Counter({"stuck": 1})
    assert waits(scene, task) == []
    assert scene.run() == 0
    assert scene.mark(session).requested_at is None
    assert [detail["outcome"] for detail in waits(scene, task)] == ["no_room"]


def test_a_stale_flag_of_a_task_another_writer_holds_waits_for_no_row(scene: Rule) -> None:
    """Review 1 of 2a1821fe: the flag `move_after_turn` of an earlier turn is cleared only under the audit lock and
    with the task row `SKIP LOCKED` (`stuck.clear_stale`). While a task writer holds the row - as `taskstate.lock_tasks`
    does before it waits for the audit lock - the round skips the task at once, records nothing and leaves the flag;
    the next round clears it and moves the task."""
    task, session = scene.task()
    scene.desk.execute(
        "UPDATE hub.task SET move_after_turn = %s WHERE id = %s", scene.now() - timedelta(days=1), task
    )
    scene.queue(scene.short, task, waited=STUCK)
    with scene.desk.hub.pool.connection() as writer, writer.transaction():
        writer.execute("SELECT id FROM hub.task WHERE id = %s FOR NO KEY UPDATE", (task,))
        assert scene.run() == 0
    assert (flag(scene, task), waits(scene, task), scene.mark(session).requested_at) == (True, [], None)
    assert scene.run() == 1
    assert [detail["outcome"] for detail in waits(scene, task)] == ["moving"]
    assert flag(scene, task) is False  # cleared, and the request leaves it cleared (`marks.request`)


@pytest.mark.usefixtures("short_retries")
def test_a_balancing_move_is_asked_in_the_next_round_after_a_held_lock(scene: Rule) -> None:
    """The balancing moves of ADR-1452 (`balance.consider` through `rebalance._locked`): `S` is not short, three idle
    sessions there, none on `B`; nothing is asked while the lock is held, one in the next round."""
    found_tasks = tasks(scene, 3)
    calm(scene)
    with skipped() as found, audit_held(scene):
        assert rebalance.run(scene.context) == 0
    assert found["balance"] >= 1
    assert marked(scene, found_tasks) == []
    assert rebalance.run(scene.context) == 1
    assert len(marked(scene, found_tasks)) == 1


def test_a_skipped_step_is_counted_and_logged(scene: Rule, caplog: pytest.LogCaptureFixture) -> None:
    """`Steps.run` past the round's retry time: one try, then the step's default, the count of its kind in the round
    and in the process, and the log line of the metric."""
    found = steps.Steps(scene.desk.hub.pool, deadline=0.0)

    def held(_connection: object, _effects: object) -> bool:
        raise AuditHeld

    with caplog.at_level("INFO", logger="agent_hub.capacity"), skipped() as counted:
        assert found.run("probe", held, False) is False
    assert (found.skipped, counted) == (Counter({"probe": 1}), Counter({"probe": 1}))
    assert "metric agent_capacity_rebalance_skipped_total step=probe" in caplog.text
