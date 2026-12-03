"""Whether a task has read production logs, and whether its sessions may (ADR-440 section 3: logs stay with Anthropic).

A task has read production logs once a `loki.query` of one of its sessions is executing or succeeded on this device:
its row in `runner.operation` (state `executing` or `succeeded`) is the mark - no column of its own, no runner
migration. The pipeline writes `succeeded` only after the query returned (`pipeline._finish`), so the mark already
holds while the query runs: no session of the task is started, resumed or moved outside Anthropic that could still
receive the lines; a query that ended `failed` stops counting. The lines then sit in the session's transcript and may
reach every other session of the task (a subagent's answer, an instruction to a subagent, the context checkpoint a
restarted session continues from), so the mark holds for the whole task.
`model.access.walk` never starts, resumes or moves a session of such a task to a model access outside Anthropic
(`ANTHROPIC_ACCESS`).

For the same reason a read is allowed only while every session of the task that has not ended
(`sessions.records.FINAL`) runs on an Anthropic access (`task_outside`, checked by `loki.access.login_for`): a session
whose model access is not yet known counts as outside.
"""

from __future__ import annotations

from collections.abc import Collection
from typing import Any

from psycopg import AsyncConnection

from agent_runner.sessions.records import FINAL

TYPE = "loki.query"
"""The operation type (`loki.limits.TYPE`; not imported: `model.access` loads this module and nothing more)."""
READ_STATES = ("executing", "succeeded")
"""The states of a `loki.query` whose lines may already sit in a transcript (module docstring)."""


async def task_read(conn: AsyncConnection[Any], task_id: str) -> bool:
    """A `loki.query` of a session of the task is executing or succeeded (module docstring)."""
    cursor = await conn.execute(
        "SELECT 1 FROM runner.operation WHERE task_id = %s AND type = %s AND state = ANY(%s) LIMIT 1",
        (task_id, TYPE, list(READ_STATES)),
    )
    return await cursor.fetchone() is not None


async def task_outside(conn: AsyncConnection[Any], task_id: str, accesses: Collection[str]) -> bool:
    """A session of the task that has not ended runs on a model access outside `accesses`, or on none known yet
    (module docstring)."""
    cursor = await conn.execute(
        "SELECT 1 FROM runner.session WHERE task_id = %s AND state <> ALL(%s)"
        " AND (model_access IS NULL OR model_access <> ALL(%s)) LIMIT 1",
        (task_id, sorted(FINAL), sorted(accesses)),
    )
    return await cursor.fetchone() is not None
