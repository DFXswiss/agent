"""The records of a session's work nobody reads afterwards are kept 14 days (ADR-3022).

`prune` removes the kinds of `KINDS`: `session.hook` (the hook calls of a session) and `platform.read` (one per read of
a platform tool), `session.tool` (the facts of a tool call, shown in the full view of a session) and `workvm.run` (the
commands of work VMs stored before the hub stopped recording them). What must stay of them stays elsewhere: a tool call
refused before it ran has its audit row `hook.denied` (tool and rule number, not the reason text), a platform read its
audit row `read.session.<tool>`.

`prune_operations` removes the sealed parameters and results of ended operations (`OPERATION_KINDS`). Type, state, times
and error code of every operation stay (`hub.operation`, `hub.operation_transition`), and so do the contents that are
the only place of something still read: the texts of to-dos, notes, findings, questions and answers, and the results
that name the commits, pushes and pull requests of a task. `hub.operation_event_kept` names these types; an open
operation keeps its events.

The rules stand in the database (`hub.event_expired`, migration `20261226200100_bounded_retention`, and
`hub.operation_event_expired`, migration `20270101210000_event_retention_rules`), and the functions
`hub.prune_expired_events` and `hub.prune_expired_operation_events` are the only ways through the append-only guard.
They remove an event only after the audit job counted it (`hub.event_audit_cover`) and book it in `hub.event_pruned`, so
a restore still proves that no other event is missing. A statement removes at most `EVENTS` events and a pass runs at
most `STATEMENTS` statements per rule, each in a transaction of its own (ADR-1191: every statement within its maximum).
The second function keeps its place in `hub.event_expiry_cursor`, so the kept events are looked at once.
"""

from __future__ import annotations

from datetime import datetime
from typing import Any

import psycopg
from psycopg_pool import ConnectionPool

from agent_hub.db.pool import transaction
from agent_hub.storage.counts import Pruned

Pool = ConnectionPool[psycopg.Connection[Any]]

KINDS = frozenset({"session.hook", "platform.read", "session.tool", "workvm.run"})
"""The kinds with a retention whatever they belong to; the database's rule is `hub.event_expired`."""
OPERATION_KINDS = frozenset({"operation.params", "operation.result"})
"""The kinds whose retention depends on their operation; the database's rule is `hub.operation_event_expired`."""
KEEP_DAYS = 14
"""How long an event of `KINDS` and `OPERATION_KINDS` is kept after the hub stored it."""
EVENTS = 50
"""Events removed per statement."""
STATEMENTS = 40
"""Statements per pass."""


def prune(pool: Pool, now: datetime, events: int = EVENTS, statements: int = STATEMENTS) -> Pruned:
    """Remove the oldest expired events, until a statement finds fewer than it asked for or the pass is full."""
    total = Pruned()
    for _ in range(statements):
        with transaction(pool) as connection:
            row = connection.execute(
                "SELECT pruned_events, pruned_bytes FROM hub.prune_expired_events(%s, %s)", (events, now)
            ).fetchone()
        assert row is not None  # the function always returns one row
        found = Pruned(int(row[0]), int(row[1]))
        total += found
        if found.events < events:
            break
    return total


def prune_operations(pool: Pool, now: datetime, events: int = EVENTS, statements: int = STATEMENTS) -> Pruned:
    """Remove the expired parameters and results of the next operations, until a statement looked at fewer events than
    it asked for or the pass is full."""
    total = Pruned()
    for _ in range(statements):
        with transaction(pool) as connection:
            row = connection.execute(
                "SELECT seen_events, pruned_events, pruned_bytes FROM hub.prune_expired_operation_events(%s, %s)",
                (events, now),
            ).fetchone()
        assert row is not None  # the function always returns one row
        total += Pruned(int(row[1]), int(row[2]))
        if int(row[0]) < events:
            break
    return total
