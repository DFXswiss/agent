"""The hook and read records of a session are kept 14 days (ADR-3022).

`session.hook` (the hook calls of a session, routine ones summed up) and `platform.read` (one per read of a platform
tool) are details of a turn: the first shows in the full view of a session, a refusal also in the normal chat, the
second in no view at all. What must stay of them stays elsewhere: a tool call refused before it ran has its audit row
`hook.denied` (tool and rule number, not the reason text), a platform read its audit row `read.session.<tool>`. So the
hub removes both `KEEP_DAYS` after it stored them, the oldest first.

The rule stands in the database (`hub.event_expired`, migration `20261226200100_bounded_retention`), and the function
`hub.prune_expired_events` is the only way through the append-only guard. It removes an event only after the audit job
counted it (`hub.event_audit_cover`) and books it in `hub.event_pruned`, so a restore still proves that no other event
is missing. A statement removes `EVENTS` events and a pass at most `STATEMENTS` statements, each in a transaction of
its own (ADR-1191: every statement within its maximum).
"""

from __future__ import annotations

from datetime import datetime
from typing import Any

import psycopg
from psycopg_pool import ConnectionPool

from agent_hub.db.pool import transaction
from agent_hub.storage.counts import Pruned

Pool = ConnectionPool[psycopg.Connection[Any]]

KINDS = frozenset({"session.hook", "platform.read"})
"""The kinds with a retention; the database's rule is `hub.event_expired`."""
KEEP_DAYS = 14
"""How long an event of `KINDS` is kept after the hub stored it."""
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
