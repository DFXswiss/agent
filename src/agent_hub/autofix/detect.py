"""The decider of auto-fix on the central pull request state (ADR-1088 section 2, I-4, section 11).

- `decide_pulls`: decide the pull requests a change of the central state names (the signal of I-4, which the wiring pull
  request subscribes, ADR-1088 "How it lands"): for each the current row of the port (`pulls.PullState.pulls`, never
  the change's values), its links (I-3) and, for a fork, whether the platform's App is installed on its owner (I-6),
  then `store.decide`. A pull request the state does not know is skipped.
- `sweep_pass` (the job `autofix.sweep`): every consistent conflicting pull request of `conflicting()` and every pull
  request with an order that is not ended, the one decided longest ago first (`hub.pr_fix_state.decided_at`), at most
  `SWEEP_LIMIT` of each per pass; an order whose pull request the state no longer knows ends `outdated`. A decision
  moves `decided_at`, so the next pass takes the next ones: no row starves the others. Then the wakes (section 6a) and
  the refusals of taken orders (section 8). A person is told in the transaction that blocks the order (`store.notify`),
  so nothing is left for a later pass to tell. Every lock is tried and every row taken `SKIP LOCKED`; the pass never
  waits.

Nothing runs while the feature is off or no central state is bound (`pulls.bound`, I-7).
"""

from __future__ import annotations

from collections.abc import Iterable
from datetime import datetime
from typing import cast
from uuid import UUID

from agent_hub.audit.chain import AUDIT_LOCK
from agent_hub.features import Switches
from agent_hub.sessions.effects import Effects

from . import blocked, store, wake
from . import pulls as port

SWEEP_LIMIT = 200
"""The pull requests (and, each, the orders to wake, the taken orders and the notices) one pass takes at most."""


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
    links = state.links_of(connection, list(known))
    for pull_id in wanted:
        pull = known.get(pull_id)
        if pull is None:
            continue
        found = links.get(pull_id, [])
        store.decide(decision, pull, found, installed=blocked.installed(connection, state, pull))
    return decision.events


def _candidates(connection: store.Connection, state: port.PullState) -> list[UUID]:
    """The pull requests of one pass, the one decided longest ago first."""
    conflicting = [pull.id for pull in state.conflicting(connection, limit=SWEEP_LIMIT)]
    rows = connection.execute(
        "SELECT f.pull_id FROM hub.pr_fix f LEFT JOIN hub.pr_fix_state s ON s.pull_id = f.pull_id"
        " WHERE f.state IN ('ordered', 'handed', 'taken') GROUP BY f.pull_id"
        " ORDER BY min(s.decided_at) NULLS FIRST, f.pull_id LIMIT %s",
        (SWEEP_LIMIT,),
    ).fetchall()
    decided = dict(
        connection.execute(
            "SELECT pull_id, decided_at FROM hub.pr_fix_state WHERE pull_id = ANY(%s)", (conflicting,)
        ).fetchall()
    )
    fresh = sorted(conflicting, key=lambda pull_id: (decided.get(pull_id) is not None, decided.get(pull_id) or 0))
    return list(dict.fromkeys([*fresh, *(cast(UUID, row[0]) for row in rows)]))


def _forgotten(decision: store.Decision, known: dict[UUID, port.Pull], wanted: list[UUID]) -> None:
    """An order whose pull request the central state no longer knows ends `outdated` (it can never be decided)."""
    for pull_id in wanted:
        if pull_id in known:
            continue
        found = store.orders(decision.connection, pull_id)  # a candidate it does not know has an order (`_candidates`)
        if not store.hold(decision.connection, pull_id, found[0].org_id, decision.now):
            continue
        decision.connection.execute(
            "UPDATE hub.pr_fix_state SET decided_at = %s WHERE pull_id = %s", (decision.now, pull_id)
        )
        store.end(decision, store.orders(decision.connection, pull_id, lock=True), store.OPEN, store.OUTDATED)


def _orders(connection: store.Connection, condition: str) -> list[store.Order]:
    rows = connection.execute(
        f"SELECT {store.COLUMNS} FROM hub.pr_fix WHERE {condition} ORDER BY ordered_at, id LIMIT %s",
        (SWEEP_LIMIT,),
    ).fetchall()
    return [store.Order(*row) for row in rows]


def _held(decision: store.Decision, order: store.Order) -> store.Order | None:
    """The order again under its pull request's decision row, None when another transaction holds that row."""
    if not store.hold(decision.connection, order.pull_id, order.org_id, decision.now):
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
    wanted = _candidates(connection, state)
    decision = store.Decision(connection, now, switches, effects)
    known = state.pulls(connection, wanted)
    _forgotten(decision, known, wanted)
    decision.events.extend(decide_pulls(connection, list(known), switches=switches, now=now, effects=effects))
    for order in _orders(connection, "state = 'ordered'"):
        held = _held(decision, order)
        if held is not None:
            wake.wake(decision, held, online_seconds=online_seconds)
    taken_rows = [held for order in blocked.taken_orders(connection, SWEEP_LIMIT) if (held := _held(decision, order))]
    blocked.refusals(decision, taken_rows)
    return decision.events
