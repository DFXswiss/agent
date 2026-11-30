"""Retention of the context checkpoints (HOT-37, ADR-111 section 1).

The commit of a checkpoint deletes what it supersedes (`agent_hub.contexts.store.commit`). Two things are left here:

- **Closed tasks.** A task closed `AGENT_HUB_CONTEXT_CLOSED_DAYS` (default 30) days ago loses its checkpoints. A
  prompt to it later starts the documented emergency path (`context_missing`: the new session reads the task's
  messages, ADR-072 section 7) instead of the original conversation. The job `storage.context_retention` deletes them.
- **Superseded checkpoints** of the stored backlog: what the commit rule deletes - the complete checkpoints of a task
  beyond `AGENT_HUB_CONTEXT_KEEP` - unless a successor still waits to restore it
  (`agent_hub.contexts.store.UNPINNED`). The commits keep the rule; the cleanup (`agent_hub.storage.cleanup`) applies
  it once to the backlog (a task whose last commit happened before a change of the setting).

Objects are deleted one per transaction (their chunks follow by cascade), so a long run never holds a long lock.
"""

from __future__ import annotations

from datetime import datetime
from typing import Any
from uuid import UUID

import psycopg
from psycopg_pool import ConnectionPool

from agent_hub.contexts.store import UNPINNED
from agent_hub.db.pool import transaction
from agent_hub.storage.counts import Pruned

Connection = psycopg.Connection[Any]
Pool = ConnectionPool[psycopg.Connection[Any]]

_CLOSED = (
    "SELECT o.id FROM hub.context_object o JOIN hub.task t ON t.id = o.task_id WHERE o.kind = 'context'"
    " AND t.state = 'closed' AND t.closed_at < %s ORDER BY o.id LIMIT %s"
)
_SUPERSEDED = (
    "SELECT o.id FROM hub.context_object o JOIN hub.session s ON s.id = o.session_id"
    " WHERE o.kind = 'context' AND o.state = 'complete'"
    " AND (SELECT count(*) FROM hub.context_object n JOIN hub.session ns ON ns.id = n.session_id"
    " WHERE n.task_id = o.task_id AND n.kind = 'context' AND n.state = 'complete'"
    " AND (ns.created_at, ns.id, n.id) > (s.created_at, s.id, o.id)) >= %s"
    " AND " + UNPINNED + " ORDER BY o.id LIMIT %s"
)


def closed(connection: Connection, cutoff: datetime, batch: int) -> list[UUID]:
    """Checkpoints (complete or uploading) of tasks closed before `cutoff`, at most `batch`."""
    return [row[0] for row in connection.execute(_CLOSED, (cutoff, batch)).fetchall()]


def superseded(connection: Connection, keep: int, batch: int) -> list[UUID]:
    """Complete checkpoints the commit rule supersedes (module docstring), at most `batch`."""
    return [row[0] for row in connection.execute(_SUPERSEDED, (keep, batch)).fetchall()]


def delete(pool: Pool, objects: list[UUID]) -> Pruned:
    """Delete the objects (and their chunks), one transaction each; the count and sealed bytes deleted."""
    total = Pruned()
    for object_id in objects:
        with transaction(pool) as connection:
            row = connection.execute(
                "DELETE FROM hub.context_object WHERE id = %s RETURNING size", (object_id,)
            ).fetchone()
        if row is not None:
            total += Pruned(1, int(row[0]))
    return total
