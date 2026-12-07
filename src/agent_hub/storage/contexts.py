"""Retention of the context checkpoints (HOT-37, ADR-111 section 1).

The commit of a checkpoint deletes what it supersedes (`agent_hub.contexts.store.commit`). Two things are left here:

- **Closed tasks** (`closed`, `retention`). A task closed `AGENT_HUB_CONTEXT_CLOSED_DAYS` (default 7, ADR-111
  addendum 2026-12-07) days ago loses its checkpoints; its logs (the full outputs of test runs and work VM jobs,
  ADR-080; since HOT-37 part 2) go `LOG_CLOSED_DAYS` (30) days after closing, as before the addendum. A prompt to it
  later starts the documented emergency path (`context_missing`: the new session reads the task's messages, ADR-072
  section 7) instead of the original conversation. The job `storage.context_retention` deletes them.
- **Superseded checkpoints** of the stored backlog (`superseded`): what the commit rule deletes - the complete
  checkpoints of a task beyond `AGENT_HUB_CONTEXT_KEEP` - unless a successor still waits to restore it
  (`agent_hub.contexts.store.UNPINNED`). The commits keep the rule; the cleanup (`agent_hub.storage.cleanup`) applies
  it once to the backlog (a task whose last commit happened before a change of the setting).

A `Rule` is the condition on the checkpoint `o`. `find` lists a batch of objects it holds for; `delete` removes them
one per transaction (their chunks follow by cascade, so a long run never holds a long lock) and **repeats the
condition in the same statement**: an object for which it no longer holds - its task was reopened, a successor pinned
it, a newer checkpoint went - stays. The closed task's row is locked for share in that statement, so a reopening that
runs at the same time is waited for and then seen.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Any
from uuid import UUID

import psycopg
from psycopg_pool import ConnectionPool

from agent_hub.contexts.store import UNPINNED
from agent_hub.db.pool import transaction
from agent_hub.storage.counts import Pruned

Connection = psycopg.Connection[Any]
Pool = ConnectionPool[psycopg.Connection[Any]]


@dataclass(frozen=True)
class Rule:
    """A condition on the checkpoint `o` with its named parameters."""

    where: str
    params: Mapping[str, Any] = field(default_factory=dict)


LOG_CLOSED_DAYS = 30
"""Days a closed task keeps its logs (HOT-37 part 2; unchanged by the addendum of 2026-12-07)."""


def closed(cutoff: datetime, kind: str) -> Rule:
    """Objects of `kind` (`context` or `log`; complete or uploading) of tasks closed before `cutoff`."""
    return Rule(
        "o.kind = %(kind)s AND EXISTS (SELECT 1 FROM hub.task t WHERE t.id = o.task_id AND t.state = 'closed'"
        " AND t.closed_at < %(cutoff)s FOR SHARE)",
        {"cutoff": cutoff, "kind": kind},
    )


def retention(now: datetime, closed_days: int) -> tuple[Rule, Rule]:
    """The rules for closed tasks at `now` (module docstring): checkpoints after `closed_days`, logs after
    `LOG_CLOSED_DAYS`."""
    return (
        closed(now - timedelta(days=closed_days), "context"),
        closed(now - timedelta(days=LOG_CLOSED_DAYS), "log"),
    )


def superseded(keep: int) -> Rule:
    """Complete checkpoints the commit rule supersedes (module docstring)."""
    return Rule(
        "o.kind = 'context' AND o.state = 'complete'"
        " AND (SELECT count(*) FROM hub.context_object n JOIN hub.session ns ON ns.id = n.session_id"
        " JOIN hub.session s ON s.id = o.session_id WHERE n.task_id = o.task_id AND n.kind = 'context'"
        " AND n.state = 'complete' AND (ns.created_at, ns.id, n.id) > (s.created_at, s.id, o.id)) >= %(keep)s"
        " AND " + UNPINNED,
        {"keep": keep},
    )


def find(connection: Connection, rule: Rule, batch: int) -> list[UUID]:
    """At most `batch` objects the rule holds for, oldest ID first."""
    rows = connection.execute(
        "SELECT o.id FROM hub.context_object o WHERE " + rule.where + " ORDER BY o.id LIMIT %(batch)s",
        {**rule.params, "batch": batch},
    ).fetchall()
    return [row[0] for row in rows]


def delete(pool: Pool, rule: Rule, objects: list[UUID]) -> Pruned:
    """Delete the objects the rule still holds for (and their chunks), one transaction each; the count and sealed
    bytes deleted."""
    total = Pruned()
    for object_id in objects:
        with transaction(pool) as connection:
            row = connection.execute(
                "DELETE FROM hub.context_object o WHERE o.id = %(id)s AND " + rule.where + " RETURNING o.size",
                {**rule.params, "id": object_id},
            ).fetchone()
        if row is not None:
            total += Pruned(1, int(row[0]))
    return total
