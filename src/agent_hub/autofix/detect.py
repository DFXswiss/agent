"""The decider of auto-fix on the central pull request state (ADR-1088 section 2, I-4, section 11).

- `decide_pulls`: decide pull requests of the central state: for each its current row (`pulls.PullState.pulls`, never
  a change's values), its task links (I-3) and, for a fork, whether the platform's App is installed on its owner (I-6),
  then `store.decide`. A pull request the state does not know is skipped.
- `sweep_pass` (the job `autofix.sweep`): first the pull requests the central state's change feed names after their
  last decision (`_signalled`, I-4: ADR-1137 has no in-process signal, its feed is `hub.core_pull_change`), then every
  consistent conflicting pull request of `conflicting()` and every pull request with an order that is not ended, the
  one decided longest ago first (`hub.pr_fix_state.decided_at`), at most `SWEEP_LIMIT` of each per pass; an order whose
  pull request the state no longer knows ends `outdated`. A decision
  moves `decided_at`, so the next pass takes the next ones: no row starves the others. Then the wakes (section 6a) and
  the refusals of taken orders (section 8). A person is told in the transaction that blocks the order (`store.notify`),
  so nothing is left for a later pass to tell. Every lock is tried and every row taken `SKIP LOCKED`; the pass never
  waits. Each pull request and each order is a transaction of its own, so the pass holds a pull request's lock only as
  long as one decision, and the global audit lock only from its step's append (or a wake's session start) to that
  step's commit (ADR-1191 section 3).

Nothing runs while the feature is off or no central state is bound (`pulls.bound`, I-7).
"""

from __future__ import annotations

from collections.abc import Callable, Iterable
from datetime import datetime, timedelta
from typing import Any, cast
from uuid import UUID

import psycopg
from psycopg_pool import ConnectionPool

from agent_hub.audit.chain import AuditHeld
from agent_hub.db.pool import transaction
from agent_hub.features import Switches
from agent_hub.sessions.effects import Effects

from . import blocked, store, wake
from . import pulls as port

Pool = ConnectionPool[psycopg.Connection[Any]]
SWEEP_LIMIT = 200
"""The pull requests (and, each, the orders to wake, the taken orders and the notices) one pass takes at most."""
FEED_WINDOW = timedelta(hours=1)
"""How far back one pass reads the central state's change feed (I-4); a pass runs every minute."""


def decide_pulls(
    connection: store.Connection, ids: Iterable[UUID], *, switches: Switches, now: datetime, effects: Effects
) -> list[str]:
    """Decide the pull requests `ids` (module docstring); the events audited."""
    state = port.bound() if store.enabled(switches) else None
    wanted = list(dict.fromkeys(ids))
    if state is None or not wanted:
        return []
    decision = store.Decision(connection, now, switches, effects)
    _decide(decision, state, wanted)
    return decision.events


def _decide(decision: store.Decision, state: port.PullState, wanted: list[UUID]) -> None:
    """`decide_pulls` with the transaction's decision (its held audit rows, the sweep's)."""
    connection = decision.connection
    known = state.pulls(connection, wanted)
    tasks = state.tasks_of(connection, list(known))
    for pull_id in wanted:
        pull = known.get(pull_id)
        if pull is None:
            continue
        found = tasks.get(pull_id, [])
        store.decide(decision, pull, found, installed=blocked.installed(connection, state, pull))


def _signalled(connection: store.Connection, state: port.PullState, now: datetime) -> list[UUID]:
    """The signal of I-4: the pull requests the central state's change feed names after their last decision (or that
    were never decided), within `FEED_WINDOW`, the oldest change first."""
    changed = state.changed(connection, since=now - FEED_WINDOW, limit=SWEEP_LIMIT)
    decided = dict(
        connection.execute(
            "SELECT pull_id, decided_at FROM hub.pr_fix_state WHERE pull_id = ANY(%s)", (list(changed),)
        ).fetchall()
    )
    return [pull_id for pull_id, at in changed.items() if pull_id not in decided or decided[pull_id] < at]


def _candidates(connection: store.Connection, state: port.PullState, now: datetime) -> list[UUID]:
    """The pull requests of one pass: those the change feed signals, then the conflicting ones and those with an open
    order; each list is read in the database the one decided longest ago first (`hub.pr_fix_state.decided_at`)."""
    signalled = _signalled(connection, state, now)
    conflicting = [pull.id for pull in state.conflicting(connection, limit=SWEEP_LIMIT)]
    rows = connection.execute(
        "SELECT f.pull_id FROM hub.pr_fix f LEFT JOIN hub.pr_fix_state s ON s.pull_id = f.pull_id"
        " WHERE f.state IN ('ordered', 'handed', 'taken') AND f.settled_at IS NULL GROUP BY f.pull_id"
        " ORDER BY min(s.decided_at) NULLS FIRST, f.pull_id LIMIT %s",
        (SWEEP_LIMIT,),
    ).fetchall()
    return list(dict.fromkeys([*signalled, *conflicting, *(cast(UUID, row[0]) for row in rows)]))


def _pull(decision: store.Decision, state: port.PullState, pull_id: UUID) -> None:
    """Decide one candidate (`decide_pulls`); an order whose pull request the central state no longer knows ends
    `outdated` (it can never be decided)."""
    connection = decision.connection
    if state.pulls(connection, [pull_id]):
        _decide(decision, state, [pull_id])
        return
    found = store.orders(connection, pull_id)  # a candidate it does not know has an order (`_candidates`)
    if not found or not store.hold(connection, pull_id, found[0].org_id):
        return
    connection.execute("UPDATE hub.pr_fix_state SET decided_at = %s WHERE pull_id = %s", (decision.now, pull_id))
    store.end(decision, store.orders(connection, pull_id, lock=True), store.OPEN, store.OUTDATED)


def _waiting(connection: store.Connection) -> list[store.Order]:
    """The `ordered` orders to look at for a wake, the one looked at longest ago (or never) first (`checked_at`)."""
    rows = connection.execute(
        f"SELECT {store.COLUMNS} FROM hub.pr_fix WHERE state = 'ordered'"
        " ORDER BY checked_at NULLS FIRST, ordered_at, id LIMIT %s",
        (SWEEP_LIMIT,),
    ).fetchall()
    return [store.Order(*row) for row in rows]


def _held(decision: store.Decision, order: store.Order) -> store.Order | None:
    """The order again under its pull request's decision row, None when another transaction holds that row."""
    if not store.hold(decision.connection, order.pull_id, order.org_id):
        return None
    return store.order_of(decision.connection, order.id, lock=True)


def _wake(decision: store.Decision, order: store.Order, online_seconds: int) -> None:
    held = _held(decision, order)
    if held is not None:
        wake.wake(decision, held, online_seconds=online_seconds)
        decision.connection.execute("UPDATE hub.pr_fix SET checked_at = %s WHERE id = %s", (decision.now, held.id))


def _refusal(decision: store.Decision, state: port.PullState, order: store.Order) -> None:
    held = _held(decision, order)
    if held is not None and held.state == store.TAKEN:  # still taken: no outcome or decision moved it since the read
        blocked.refusals(decision, state, [held])


def sweep_pass(pool: Pool, *, switches: Switches, now: datetime, online_seconds: int) -> list[str]:
    """One pass of the job (module docstring): the events audited, each step's counted after its own commit.

    Every step is a transaction of its own - the read of a phase's candidates, then one per pull request or order - so
    no lock a request needs is held longer than one pull request's decision (ADR-1191 section 3). A step holds its audit
    rows (`store.Decision.held`) and appends them last, so it takes the global audit lock only from its append to its
    commit; a wake takes it right before the new session is created and audited (`wake.wake`), after its reads. The
    audit lock is only tried (`audit.chain.try_audit_lock`): when another transaction holds it, the step's transaction
    is rolled back, the pass ends at once and the next one, a minute later, goes on (the oldest first, so nothing
    starves). Each step sends its effects after its commit."""
    found = port.bound() if store.enabled(switches) else None
    events: list[str] = []
    if found is None:
        return events
    state: port.PullState = found

    def phase(read: Callable[[store.Connection], list[Any]], step: Callable[[store.Decision, Any], None]) -> bool:
        """Read the phase's items, then one transaction per item; False when the audit lock was held elsewhere."""
        with transaction(pool) as connection:
            items = read(connection)
        for item in items:
            effects = Effects()
            try:
                with transaction(pool) as connection:
                    decision = store.Decision(connection, now, switches, effects, held=[], try_lock=True)
                    step(decision, item)
                    decision.flush()
            except AuditHeld:
                return False  # rolled back: nothing of the step is kept, the next pass takes it again
            for event in decision.events:
                store.count(event)
            events.extend(decision.events)
        return True

    phases: tuple[tuple[Callable[[store.Connection], list[Any]], Callable[[store.Decision, Any], None]], ...] = (
        (lambda connection: _candidates(connection, state, now), lambda d, pull_id: _pull(d, state, pull_id)),
        (_waiting, lambda d, order: _wake(d, order, online_seconds)),
        (lambda connection: blocked.taken_orders(connection, SWEEP_LIMIT), lambda d, order: _refusal(d, state, order)),
    )
    for read, step in phases:
        if not phase(read, step):
            break
    return events
