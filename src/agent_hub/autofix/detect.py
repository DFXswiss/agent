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
  waits.

Nothing runs while the feature is off or no central state is bound (`pulls.bound`, I-7).
"""

from __future__ import annotations

from collections.abc import Iterable
from datetime import datetime, timedelta
from typing import cast
from uuid import UUID

from agent_hub.audit.chain import AUDIT_LOCK
from agent_hub.features import Switches
from agent_hub.sessions.effects import Effects

from . import blocked, store, wake
from . import pulls as port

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
    known = state.pulls(connection, wanted)
    tasks = state.tasks_of(connection, list(known))
    for pull_id in wanted:
        pull = known.get(pull_id)
        if pull is None:
            continue
        found = tasks.get(pull_id, [])
        store.decide(decision, pull, found, installed=blocked.installed(connection, state, pull))
    return decision.events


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


def _forgotten(decision: store.Decision, known: dict[UUID, port.Pull], wanted: list[UUID]) -> None:
    """An order whose pull request the central state no longer knows ends `outdated` (it can never be decided)."""
    for pull_id in wanted:
        if pull_id in known:
            continue
        found = store.orders(decision.connection, pull_id)  # a candidate it does not know has an order (`_candidates`)
        if not store.hold(decision.connection, pull_id, found[0].org_id):
            continue
        decision.connection.execute(
            "UPDATE hub.pr_fix_state SET decided_at = %s WHERE pull_id = %s", (decision.now, pull_id)
        )
        store.end(decision, store.orders(decision.connection, pull_id, lock=True), store.OPEN, store.OUTDATED)


def _waiting(connection: store.Connection) -> list[store.Order]:
    """The `ordered` orders to look at for a wake, the one looked at longest ago (or never) first (`checked_at`)."""
    rows = connection.execute(
        f"SELECT {store.COLUMNS} FROM hub.pr_fix WHERE state = 'ordered'"
        " ORDER BY checked_at NULLS FIRST, ordered_at, id LIMIT %s",
        (SWEEP_LIMIT,),
    ).fetchall()
    return [store.Order(*row) for row in rows]


def _checked(connection: store.Connection, order: store.Order, now: datetime) -> None:
    connection.execute("UPDATE hub.pr_fix SET checked_at = %s WHERE id = %s", (now, order.id))


def _held(decision: store.Decision, order: store.Order) -> store.Order | None:
    """The order again under its pull request's decision row, None when another transaction holds that row."""
    if not store.hold(decision.connection, order.pull_id, order.org_id):
        return None
    return store.order_of(decision.connection, order.id, lock=True)


def sweep_pass(
    connection: store.Connection, *, switches: Switches, now: datetime, online_seconds: int, effects: Effects
) -> list[str] | None:
    """One pass of the job (module docstring): the events audited, None when the audit lock is held elsewhere (the pass
    then ends at once and the next one, a minute later, runs) or nothing is to be done."""
    state = port.bound() if store.enabled(switches) else None
    if state is None:
        return None
    taken = connection.execute("SELECT pg_try_advisory_xact_lock(%s)", (AUDIT_LOCK,)).fetchone()
    if not cast(tuple[bool], taken)[0]:
        return None
    wanted = _candidates(connection, state, now)
    decision = store.Decision(connection, now, switches, effects)
    known = state.pulls(connection, wanted)
    _forgotten(decision, known, wanted)
    decision.events.extend(decide_pulls(connection, list(known), switches=switches, now=now, effects=effects))
    for order in _waiting(connection):
        held = _held(decision, order)
        if held is not None:
            wake.wake(decision, held, online_seconds=online_seconds)
            _checked(connection, held, now)
    taken_rows = [held for order in blocked.taken_orders(connection, SWEEP_LIMIT) if (held := _held(decision, order))]
    blocked.refusals(decision, state, taken_rows)
    return decision.events
