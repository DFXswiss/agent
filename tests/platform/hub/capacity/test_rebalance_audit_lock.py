"""U-HUB-capacity (ADR-1191, rule E-87; ML-14 of ADR-2020): the job `capacity.rebalance` waits for no audit lock.

Every step of the job takes the global audit lock (`AUDIT_LOCK`) only with a try that answers at once
(`marks.audit_lock`). While another transaction holds it, the step is rolled back (`marks.AuditHeld`), its pass ends and
the round asks nothing of it; the next round without a holder does the work. Each test holds the lock in a transaction
of its own for a whole round, through the hub's real code and the scenes of `test_moves`, `test_stuck` and
`test_balance_moves`: a round that waited for the lock would hang here instead of returning.
"""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager

import pytest

from agent_hub.audit.chain import AUDIT_LOCK
from agent_hub.capacity import marks, rebalance
from tests.platform.hub.capacity.test_balance_moves import calm, marked, tasks
from tests.platform.hub.capacity.test_moves import ROOM, SHORT, Moves
from tests.platform.hub.capacity.test_stuck import STUCK, Rule, waits
from tests.platform.hub.device.support import Fleet, org_device_scene
from tests.platform.hub.orgs.support import World
from tests.platform.hub.tasks.support import Desk


@pytest.fixture
def scene(world: World, fleet: Fleet) -> Rule:
    """The scene of `test_moves` (`S` short, `B` with room); `run` is a whole round of the job, `Rule.run` the
    clearing of overdue marks and the queue rule of ADR-953 alone."""
    desk = Desk(org_device_scene(world))
    desk.online(desk.scene.device, SHORT)
    desk.online(desk.scene.other_device, ROOM)
    return Rule(desk, fleet)


@contextmanager
def audit_held(moves: Moves) -> Iterator[None]:
    """Another transaction holds the global audit lock while the block runs, as every audited write does until its
    commit."""
    with moves.desk.hub.pool.connection() as holder, holder.transaction():
        holder.execute("SELECT pg_catalog.pg_advisory_xact_lock(%s)", (AUDIT_LOCK,))
        yield


def test_the_lock_is_taken_without_waiting_and_again_by_its_holder(scene: Rule) -> None:
    """`marks.audit_lock` raises `AuditHeld` at once while another transaction holds the lock; a transaction that
    holds it already takes it again."""
    with (
        audit_held(scene),
        scene.desk.hub.pool.connection() as connection,
        connection.transaction(),
        pytest.raises(marks.AuditHeld),
    ):
        marks.audit_lock(connection)
    with scene.desk.hub.pool.connection() as connection, connection.transaction():
        marks.audit_lock(connection)
        marks.audit_lock(connection)


def test_a_short_device_is_asked_in_the_next_round_after_a_held_lock(scene: Rule) -> None:
    """The releases of ADR-631 (`rebalance._locked`): two tasks on the short device, the lock held - the round asks
    nothing and ends its pass at the first one; without a holder the next round asks both."""
    _task, session = scene.task()
    _other, other_session = scene.task()
    scene.make_short()
    with audit_held(scene):
        assert rebalance.run(scene.context) == 0
    assert (scene.mark(session).open, scene.mark(other_session).open) == (False, False)
    assert rebalance.run(scene.context) == 2
    assert (scene.mark(session).target, scene.mark(other_session).target) == (scene.room.id, scene.room.id)


def test_an_overdue_mark_is_cleared_in_the_next_round_after_a_held_lock(scene: Rule) -> None:
    """`marks.expire`: the mark nobody answered stays open while the lock is held, and the next round clears it."""
    _task, session = scene.task()
    scene.make_short()
    assert rebalance.run(scene.context) == 1
    scene.desk.hub.clock.advance(marks.RELEASE_TIMEOUT + marks.DELIVERY_WINDOW + 1)
    scene.desk.online(scene.short, SHORT)
    with audit_held(scene):
        rebalance.expire_overdue(scene.context)
    assert scene.mark(session).open
    rebalance.expire_overdue(scene.context)
    assert not scene.mark(session).open


def test_a_stuck_start_moves_in_the_next_round_after_a_held_lock(scene: Rule) -> None:
    """The queue rule of ADR-953 (`stuck.consider` through `rebalance.consider`): no request and no `task.queue_wait`
    row while the lock is held; the next round asks the release and records `moving`."""
    task, session = scene.task()
    scene.queue(scene.short, task, waited=STUCK)
    with audit_held(scene):
        assert scene.run() == 0
    assert (scene.mark(session).requested_at, waits(scene, task)) == (None, [])
    assert scene.run() == 1
    assert [detail["outcome"] for detail in waits(scene, task)] == ["moving"]


def test_a_stuck_start_without_room_says_so_in_the_next_round_after_a_held_lock(scene: Rule) -> None:
    """`stuck.record` reads the once-per-cooldown rows under the audit lock: while it is held, no row and no wait;
    the next round records `no_room` once."""
    task, session = scene.task()
    scene.desk.online(scene.room, SHORT)
    scene.queue(scene.short, task, waited=STUCK)
    with audit_held(scene):
        assert scene.run() == 0
    assert waits(scene, task) == []
    assert scene.run() == 0
    assert scene.mark(session).requested_at is None
    assert [detail["outcome"] for detail in waits(scene, task)] == ["no_room"]


def test_a_balancing_move_is_asked_in_the_next_round_after_a_held_lock(scene: Rule) -> None:
    """The balancing moves of ADR-1452 (`balance.consider` through `rebalance._locked`): `S` is not short, three idle
    sessions there, none on `B`; nothing is asked while the lock is held, one in the next round."""
    found = tasks(scene, 3)
    calm(scene)
    with audit_held(scene):
        assert rebalance.run(scene.context) == 0
    assert marked(scene, found) == []
    assert rebalance.run(scene.context) == 1
    assert len(marked(scene, found)) == 1
