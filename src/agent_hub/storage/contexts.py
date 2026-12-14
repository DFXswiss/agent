"""Retention of the context checkpoints (HOT-37, ADR-111 section 1).

The commit of a checkpoint deletes what it supersedes (`agent_hub.contexts.store.commit`). One thing is left here:
**closed tasks** (`closed`). A task closed `AGENT_HUB_CONTEXT_CLOSED_DAYS` (default 30) days ago loses its
checkpoints and its logs (the full outputs of test runs and work VM jobs, ADR-080; since HOT-37 part 2). A prompt to
it later starts the documented emergency path (`context_missing`: the new session reads the task's messages, ADR-072
section 7) instead of the original conversation. The job `storage.context_retention` removes them.

A `Rule` is the condition on the checkpoint `o`. `find` lists a batch of objects it holds for; `delete` removes them
one per transaction (their chunks follow by cascade, so a long run never holds a long lock) and **repeats the
condition in the same statement**: an object for which it no longer holds - its task was reopened, a successor pinned
it, a newer checkpoint went - stays. The closed task's row is locked for share in that statement, so a reopening that
runs at the same time is waited for and then seen.

A removed object and its chunks move to `hub.context_object_removed` and `hub.context_chunk_removed` (rule E-66,
migration `20261210092541_removed_archives`): no reader of a checkpoint finds it any more, so the bound of ADR-111
holds for what the readers load, and nothing is lost. The task is closed, so every chunk moves - also those of a
checkpoint whose newer one of the same session is still live (migration `20261214102521_superseded_chunks_kept_out`
leaves out only the chunks the commit of a newer checkpoint of the same conversation supersedes in an open task).
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any
from uuid import UUID

import psycopg
from psycopg_pool import ConnectionPool

from agent_hub.db.pool import transaction
from agent_hub.storage.counts import Pruned

Connection = psycopg.Connection[Any]
Pool = ConnectionPool[psycopg.Connection[Any]]


@dataclass(frozen=True)
class Rule:
    """A condition on the checkpoint `o` with its named parameters."""

    where: str
    params: Mapping[str, Any] = field(default_factory=dict)


def closed(cutoff: datetime) -> Rule:
    """Checkpoints and logs (complete or uploading) of tasks closed before `cutoff`; never a workspace copy of a
    handed run or check (ADR-631 section 8), which the hub keeps (KONZEPT E-66)."""
    return Rule(
        "o.kind <> 'workspace' AND EXISTS (SELECT 1 FROM hub.task t WHERE t.id = o.task_id AND t.state = 'closed'"
        " AND t.closed_at < %(cutoff)s FOR SHARE)",
        {"cutoff": cutoff},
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
