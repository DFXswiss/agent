"""U-HUB-supervision-coordination: the supervision of ADR-1490 and the guard of open pull requests of ADR-1517 never
wake a session twice for one head (the owner's decision of 2026-12-17, option A), against a real PostgreSQL.

The owner's words: "Keep both mechanisms and switches. Ensure ADR-1517 skips a PR head already woken or escalated by
pull_supervision, including concurrent checks. Preserve independent behavior when disabled and eligibility of new
heads."

The scene is the incident of `test_supervision`: two pull requests the task changed for the person's instruction
(app #2184, backend #7026) and the obsolete draft #7024 it created before, which the supervision never names and the
guard decides as on develop.
"""

from __future__ import annotations

from collections.abc import Iterator
from datetime import timedelta
from types import SimpleNamespace
from typing import Any
from uuid import UUID

import pytest
from psycopg.types.json import Jsonb

from agent_hub import features
from agent_hub.crypto.ids import uuid7
from agent_hub.jobs.turns import REFUSED, WAITS_MS
from agent_hub.openpulls import jobs as guard_jobs
from agent_hub.openpulls import store as guard
from agent_hub.sessions.effects import Effects
from agent_hub.sessions.taskstate import ROW_LOCK
from agent_hub.supervision import store
from agent_hub.supervision.facts import pull_lock
from tests.platform.hub.operations.support import Ops
from tests.platform.hub.supervision.test_supervision import (
    BACKEND,
    HEAD_APP,
    HEAD_BACKEND,
    Scene,
    _advance,
    _incident,
    _link,
    _now,
    _push,
    _rows,
    _sweep,
)

BOTH = features.Switches("stg", frozenset({features.OPEN_PULL_GUARD, features.PULL_SUPERVISION}))
GUARD_ONLY = features.Switches("stg", frozenset({features.OPEN_PULL_GUARD}))
SUPERVISION_ONLY = features.Switches("stg", frozenset({features.PULL_SUPERVISION}))
NONE = features.Switches("stg")
LATER = guard.GUARD_AFTER.total_seconds() + 60


@pytest.fixture(autouse=True)
def _first_pass() -> Iterator[None]:
    """Every test starts the guard's sweep at the first pull request (the position is the process's own)."""
    guard_jobs._after[0] = guard.FIRST
    yield
    guard_jobs._after[0] = guard.FIRST


def _context(ops: Ops, switches: features.Switches) -> Any:
    online = ops.hub.app.state.hub.config.device_online_seconds
    config = SimpleNamespace(features=switches, device_online_seconds=online)
    now = _now(ops)
    return SimpleNamespace(pool=ops.hub.pool, clock=lambda: now, config=config)


def _guard(ops: Ops, switches: features.Switches) -> dict[str, int]:
    return guard_jobs.sweep(_context(ops, switches))


def _orders(ops: Ops) -> list[tuple[Any, ...]]:
    found: list[tuple[Any, ...]] = ops.desk.rows(
        "SELECT number, kind, head_sha FROM hub.core_pull_order WHERE org_id = %s ORDER BY number, ordered_at",
        ops.desk.org,
    )
    return found


def _pull_id(ops: Ops, number: int) -> str:
    sql = "SELECT id::text FROM hub.core_pull WHERE org_id = %s AND number = %s"
    [(found,)] = ops.desk.rows(sql, ops.desk.org, number)
    return str(found)


def _supervised(ops: Ops, scene: Scene, event: str, heads: list[tuple[int, str]]) -> None:
    """A row of the supervision naming the pull requests `heads` (number, head), as `store.append` writes it."""
    named = [{"id": _pull_id(ops, number), "head": head, "review1": None, "review2": None} for number, head in heads]
    ops.desk.execute(
        "INSERT INTO hub.task_supervision (id, org_id, task_id, session_id, event, key, person_at, heads, reason, at)"
        " VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s)",
        str(uuid7()),
        ops.desk.org,
        scene.task,
        scene.session,
        event,
        "0" * 64,
        scene.person,
        Jsonb(named),
        "no_progress" if event == "escalated" else None,
        _now(ops),
    )


def _ordered(ops: Ops, scene: Scene, heads: list[tuple[int, str]]) -> None:
    """A notice of the guard for the pull requests `heads` (number, head), as `openpulls.store._order` writes it."""
    for number, head in heads:
        ops.desk.execute(
            "INSERT INTO hub.core_pull_order (id, org_id, repo_id, number, head_sha, task_id, kind, session_id,"
            " ordered_at) SELECT %s, org_id, repo_id, number, %s, %s, 'notice', %s, %s FROM hub.core_pull"
            " WHERE org_id = %s AND number = %s",
            str(uuid7()),
            head,
            scene.task,
            scene.session,
            _now(ops),
            ops.desk.org,
            number,
        )


def _woken_heads(ops: Ops, scene: Scene) -> list[set[str]]:
    found = ops.desk.rows(
        "SELECT heads FROM hub.task_supervision WHERE task_id = %s AND event = 'woken' ORDER BY at, id", scene.task
    )
    return [{head["head"] for head in row[0]} for row in found]


def _due(ops: Ops) -> Scene:
    """The incident when both are due: the turn ended longer than the guard's `GUARD_AFTER` ago."""
    scene = _incident(ops)
    _advance(ops, LATER)
    return scene


def test_both_on_the_guard_skips_the_heads_the_supervision_woke(ops: Ops) -> None:
    """Duplicate suppression: the supervision woke the session for #2184 and #7026; the guard orders nothing for those
    heads, and decides the obsolete draft #7024, which the supervision never named, as on develop."""
    scene = _due(ops)
    assert _sweep(ops, BOTH) == 1
    assert _woken_heads(ops, scene) == [{HEAD_APP, HEAD_BACKEND}]
    assert _guard(ops, BOTH) == {"left": 2, "notice": 1}
    assert [row[:2] for row in _orders(ops)] == [(7024, "notice")]
    assert _guard(ops, BOTH) == {"left": 2, "told": 1}  # on every later pass too


def test_both_on_the_supervision_does_not_wake_heads_the_guard_ordered(ops: Ops) -> None:
    """The converse: the guard told the session of #2184 and #7026 first (for example while the supervision waited for
    the reader); the supervision takes no case for those heads and wakes nobody."""
    scene = _due(ops)
    assert _guard(ops, BOTH) == {"notice": 3}
    assert _sweep(ops, BOTH) == 0
    assert _rows(ops, scene.task) == []
    assert _guard(ops, BOTH) == {"told": 3}  # and the guard orders nothing twice


@pytest.mark.parametrize("event", ["woken", "escalated"])
def test_the_guard_skips_a_head_the_supervision_woke_or_escalated_whatever_its_newest_row(ops: Ops, event: str) -> None:
    """Escalation: a `woken` or `escalated` row naming the head is enough, also when a later row (`cleared`,
    `resolved`, `delivered`) is the task's newest; a row naming another head of the pull request is not."""
    scene = _due(ops)
    _supervised(ops, scene, event, [(2184, HEAD_APP), (7026, HEAD_BACKEND)])
    _supervised(ops, scene, "cleared" if event == "escalated" else "resolved", [])
    _supervised(ops, scene, event, [(7024, "f" * 40)])  # #7024 at another head
    assert _guard(ops, BOTH) == {"left": 2, "notice": 1}
    assert [row[:2] for row in _orders(ops)] == [(7024, "notice")]


def test_a_new_head_is_eligible_for_the_guard_again(ops: Ops) -> None:
    """New heads: the skip is per head. After the supervision woke the session for #2184 at its head, the session
    pushes a new head; the guard decides it - unless the supervision woke or escalated that head too."""
    scene = _due(ops)
    assert _sweep(ops, BOTH) == 1
    _push(ops, 2184, "e" * 40)
    assert _guard(ops, BOTH) == {"left": 1, "notice": 2}
    assert [row[:3] for row in _orders(ops) if row[0] == 2184] == [(2184, "notice", "e" * 40)]
    _push(ops, 7026, "9" * 40)
    _supervised(ops, scene, "woken", [(7026, "9" * 40)])
    assert _guard(ops, BOTH) == {"left": 1, "told": 2}
    assert [row[0] for row in _orders(ops)].count(7026) == 0


def test_only_the_guard_on_acts_as_on_develop_with_old_supervision_rows(ops: Ops) -> None:
    """Switch combination: with `pull_supervision` off the guard reads no supervision row, whatever rows exist."""
    scene = _due(ops)
    _supervised(ops, scene, "woken", [(2184, HEAD_APP), (7026, HEAD_BACKEND)])
    _supervised(ops, scene, "escalated", [(2184, HEAD_APP), (7026, HEAD_BACKEND)])
    assert _guard(ops, GUARD_ONLY) == {"notice": 3}
    assert sorted(row[0] for row in _orders(ops)) == [2184, 7024, 7026]


def test_only_the_supervision_on_acts_alone_with_old_guard_orders(ops: Ops) -> None:
    """Switch combination: with `open_pull_guard` off the guard's sweep does nothing and the supervision counts no
    order of the guard, whatever orders exist."""
    scene = _due(ops)
    _ordered(ops, scene, [(2184, HEAD_APP), (7026, HEAD_BACKEND)])
    assert _guard(ops, SUPERVISION_ONLY) == {}
    assert _sweep(ops, SUPERVISION_ONLY) == 1
    assert _woken_heads(ops, scene) == [{HEAD_APP, HEAD_BACKEND}]


def test_both_off_nothing_acts(ops: Ops) -> None:
    scene = _due(ops)
    assert _guard(ops, NONE) == {}
    assert _sweep(ops, NONE) == 0
    assert (_orders(ops), _rows(ops, scene.task)) == ([], [])


def _repo_id(ops: Ops, number: int) -> UUID:
    sql = "SELECT repo_id::text FROM hub.core_pull WHERE org_id = %s AND number = %s"
    [(found,)] = ops.desk.rows(sql, ops.desk.org, number)
    return UUID(found)


def _guard_step(connection: Any, ops: Ops, number: int) -> guard.Step:
    online = ops.hub.app.state.hub.config.device_online_seconds
    return guard.step(
        connection, _repo_id(ops, number), number, _now(ops), online_seconds=online, effects=Effects(), supervision=True
    )


def _refused(ops: Ops, number: int) -> None:
    """The guard's job decides the pull request while another transaction holds the global audit lock: it waits for its
    first short bound, and its step is refused and rolled back, so the job leaves it to its next pass
    (`agent_hub.jobs.turns`, ADR-4716)."""
    with pytest.raises(REFUSED):
        guard_jobs._decide(_context(ops, BOTH), _repo_id(ops, number), number, _now(ops), WAITS_MS[0])


def test_a_concurrent_decision_of_the_other_sweep_skips_the_task_and_decides_on_its_next_pass(ops: Ops) -> None:
    """Concurrency: both decide a task only under the global audit lock and its row. While the supervision's decision
    holds them (its wake not committed yet), the guard's job skips the task and on its next pass leaves the woken heads
    alone; while the guard's decision holds them, the supervision skips the task and then takes no case for the head
    the guard ordered for. The row alone makes the guard skip the task as well (`busy`). Nobody orders twice."""
    scene = _due(ops)
    task = UUID(scene.task)
    with ops.hub.pool.connection() as first, first.transaction():
        first.execute(f"SELECT 1 FROM hub.task WHERE id = %s {ROW_LOCK}", (task,))
        assert _decide(ops, 2184) == guard.Step("busy")
    with ops.hub.pool.connection() as first, first.transaction():
        stepped = store.step(first, task, _now(ops), Effects(), guard=True)
        assert stepped is not None
        assert stepped.event == "woken"
        _refused(ops, 2184)
    assert _orders(ops) == []
    with ops.hub.pool.connection() as connection, connection.transaction():
        assert _guard_step(connection, ops, 2184) == guard.Step("left", why="supervision")
    assert _orders(ops) == []
    # the other way round, for a new head of #2184 nobody woke yet
    _push(ops, 2184, "e" * 40)
    with ops.hub.pool.connection() as first, first.transaction():
        assert _guard_step(first, ops, 2184).kind == "notice"
        with ops.hub.pool.connection() as second, second.transaction():
            assert store.step(second, task, _now(ops), Effects(), guard=True) is None  # skipped, nothing waits
    # #2184's new head is the guard's: the supervision's next case names #7026 alone (a changed set is a new case under
    # its own rules, as a new head is) and never the head the guard ordered for
    assert _sweep(ops, BOTH) == 1
    assert _woken_heads(ops, scene) == [{HEAD_APP, HEAD_BACKEND}, {HEAD_BACKEND}]
    assert [row[:3] for row in _orders(ops)] == [(2184, "notice", "e" * 40)]


def test_the_supervision_still_wakes_a_new_head_the_guard_did_not_order_for(ops: Ops) -> None:
    """Eligibility of new heads on the supervision's side: the guard's order of an older head counts for that head
    only."""
    scene = _due(ops)
    _ordered(ops, scene, [(2184, HEAD_APP), (7026, HEAD_BACKEND)])
    assert _sweep(ops, BOTH) == 0
    _push(ops, 2184, "e" * 40)
    assert _sweep(ops, BOTH) == 1
    assert _woken_heads(ops, scene) == [{"e" * 40}]


def test_a_head_the_guard_ordered_for_is_left_out_of_the_supervisions_case(ops: Ops) -> None:
    """The guard told the session of #2184 only: the supervision's case names #7026 alone."""
    scene = _due(ops)
    _ordered(ops, scene, [(2184, HEAD_APP)])
    assert _sweep(ops, BOTH) == 1
    assert _woken_heads(ops, scene) == [{HEAD_BACKEND}]


# The creating task and the pushing task differ (the incident's setup: a task fixes the conflicts of another task's
# draft after a person's input). The guard orders for the responsible task (`pulls.tasks.responsible`: the newest
# `created` link of an open task), the supervision wakes the task that moved the head; the skip is per pull request
# and head, whatever the task.


def _creator(ops: Ops, pusher: Scene) -> Scene:
    """Task A, whose newest `created` link makes it the responsible task of #7026, while the incident's task B pushed
    its head after the person's input. A's session ended its turn when it was made; A moved no head after an input of
    a person, so the supervision never names a pull request for it."""
    task, session = ops.session()
    ops.desk.transition(session, "idle")
    at = pusher.person + timedelta(seconds=56)  # after B's own `created` link of #7026
    _link(ops, pusher.repos[BACKEND], 7026, task, role="created", at=at)
    return Scene(task, session, pusher.person, pusher.ended, pusher.repos)


def _two(ops: Ops) -> tuple[Scene, Scene]:
    """The creating task A and the pushing task B, both due for the guard; the guard answers #7026 to A."""
    pusher = _incident(ops)
    creator = _creator(ops, pusher)
    _advance(ops, LATER)
    with ops.hub.pool.connection() as connection:
        pull = guard.read_pull(connection, UUID(pusher.repos[BACKEND]), 7026)
    assert pull is not None
    assert str(pull.task_id) == creator.task
    return creator, pusher


def _order_tasks(ops: Ops) -> list[tuple[Any, ...]]:
    found: list[tuple[Any, ...]] = ops.desk.rows(
        "SELECT number, kind, head_sha, task_id::text FROM hub.core_pull_order WHERE org_id = %s"
        " ORDER BY number, ordered_at",
        ops.desk.org,
    )
    return found


def _decide(ops: Ops, number: int) -> guard.Step:
    with ops.hub.pool.connection() as connection, connection.transaction():
        return _guard_step(connection, ops, number)


def test_the_guard_skips_the_creators_order_for_a_head_the_supervision_woke_the_pusher_for(ops: Ops) -> None:
    """Supervision woke B at #7026's head: the guard orders nothing for A at that head."""
    creator, pusher = _two(ops)
    assert _sweep(ops, BOTH) == 1
    assert _woken_heads(ops, pusher) == [{HEAD_APP, HEAD_BACKEND}]
    assert _rows(ops, creator.task) == []
    assert _guard(ops, BOTH) == {"left": 2, "notice": 1}
    assert [row[:2] for row in _orders(ops)] == [(7024, "notice")]
    assert _decide(ops, 7026) == guard.Step("left", why="supervision")


def test_the_supervision_does_not_wake_the_pusher_for_a_head_the_guard_ordered_for_the_creator(ops: Ops) -> None:
    """The guard told A of #7026 at its head first: the supervision's case of B names #2184 alone."""
    creator, pusher = _two(ops)
    assert _decide(ops, 7026).kind == "notice"
    assert _order_tasks(ops) == [(7026, "notice", HEAD_BACKEND, creator.task)]
    assert _sweep(ops, BOTH) == 1
    assert _woken_heads(ops, pusher) == [{HEAD_APP}]


@pytest.mark.parametrize("event", ["woken", "escalated"])
def test_a_wake_or_an_escalation_of_the_pusher_makes_the_guard_skip_the_creators_head(ops: Ops, event: str) -> None:
    creator, pusher = _two(ops)
    _supervised(ops, pusher, event, [(7026, HEAD_BACKEND)])
    assert _decide(ops, 7026) == guard.Step("left", why="supervision")
    _supervised(ops, creator, event, [(7026, "f" * 40)])  # a row of A at another head is none
    assert _order_tasks(ops) == []


def test_a_new_head_is_eligible_again_for_both_whatever_the_task(ops: Ops) -> None:
    """The guard's order for A at the old head leaves B's case without #7026; B's new head of #7026 is woken. Then that
    head is the supervision's for the guard, and a further head is the guard's again."""
    creator, pusher = _two(ops)
    _ordered(ops, creator, [(7026, HEAD_BACKEND)])
    assert _sweep(ops, BOTH) == 1
    _push(ops, 7026, "9" * 40)
    assert _sweep(ops, BOTH) == 1  # a new case under the same input: the second wake
    assert _woken_heads(ops, pusher) == [{HEAD_APP}, {HEAD_APP, "9" * 40}]
    assert _decide(ops, 7026) == guard.Step("left", why="supervision")
    _push(ops, 7026, "8" * 40)
    assert _decide(ops, 7026).kind == "notice"
    assert [row for row in _order_tasks(ops) if row[2] != HEAD_BACKEND] == [(7026, "notice", "8" * 40, creator.task)]


def test_the_switches_decide_alone_across_tasks(ops: Ops) -> None:
    """With `pull_supervision` off the guard orders for A whatever rows of B name the head; with `open_pull_guard` off
    the supervision wakes B whatever orders for A name it."""
    creator, pusher = _two(ops)
    _supervised(ops, pusher, "woken", [(7026, HEAD_BACKEND)])
    with ops.hub.pool.connection() as connection, connection.transaction():
        repo = UUID(pusher.repos[BACKEND])
        online = ops.hub.app.state.hub.config.device_online_seconds
        alone = guard.step(connection, repo, 7026, _now(ops), online_seconds=online, effects=Effects())
    assert alone.kind == "notice"
    assert _order_tasks(ops) == [(7026, "notice", HEAD_BACKEND, creator.task)]
    assert _sweep(ops, SUPERVISION_ONLY) == 1
    assert {HEAD_APP, HEAD_BACKEND} in _woken_heads(ops, pusher)


def test_two_sweeps_deciding_the_two_tasks_at_once_wake_once_per_head(ops: Ops) -> None:
    """Concurrency: the supervision decides B while the guard decides #7026 for A, two different task rows. The global
    audit lock makes the later one skip and decide on its next pass, after the other committed; one wake per head
    results, either way round. The lock of the pull request alone makes each of them skip as well (`busy`, None)."""
    creator, pusher = _two(ops)
    task = UUID(pusher.task)
    with ops.hub.pool.connection() as first, first.transaction():
        assert pull_lock(first, UUID(_pull_id(ops, 7026)))
        assert _decide(ops, 7026) == guard.Step("busy")  # A's row is free, the pull request is not
        with ops.hub.pool.connection() as second, second.transaction():
            assert store.step(second, task, _now(ops), Effects(), guard=True) is None  # nor for B
    assert (_order_tasks(ops), _rows(ops, pusher.task)) == ([], [])
    with ops.hub.pool.connection() as first, first.transaction():
        stepped = store.step(first, task, _now(ops), Effects(), guard=True)
        assert stepped is not None
        assert stepped.event == "woken"
        _refused(ops, 7026)
    assert _decide(ops, 7026) == guard.Step("left", why="supervision")
    assert _order_tasks(ops) == []
    # the other way round, for a new head of #7026 nobody woke yet
    _push(ops, 7026, "e" * 40)
    with ops.hub.pool.connection() as first, first.transaction():
        assert _guard_step(first, ops, 7026).kind == "notice"
        with ops.hub.pool.connection() as second, second.transaction():
            assert store.step(second, task, _now(ops), Effects(), guard=True) is None  # B's row is free, #7026 not
    assert _sweep(ops, BOTH) == 1
    assert _woken_heads(ops, pusher) == [{HEAD_APP, HEAD_BACKEND}, {HEAD_APP}]
    assert _order_tasks(ops) == [(7026, "notice", "e" * 40, creator.task)]
    assert _rows(ops, creator.task) == []
