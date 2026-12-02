"""Whether a task has read production logs (ADR-440 section 3, Anthropic only after a model switch too).

A task has read production logs once a `loki.query` of one of its sessions succeeded on this device: its row in
`runner.operation` (state `succeeded`) is the mark - no column of its own, no runner migration. The lines then sit in
the session's transcript and may reach every other session of the task (a subagent's answer, the context checkpoint a
restarted session continues from), so the mark holds for the whole task. `model.access.walk` never moves a session of
such a task to a model access outside Anthropic (`ANTHROPIC_ACCESS`).
"""

from __future__ import annotations

from typing import Any

from psycopg import AsyncConnection

TYPE = "loki.query"
"""The operation type (`loki.limits.TYPE`; not imported: `model.access` loads this module and nothing more)."""
SUCCEEDED = "succeeded"


async def task_read(conn: AsyncConnection[Any], task_id: str) -> bool:
    """A `loki.query` of a session of the task succeeded (module docstring)."""
    cursor = await conn.execute(
        "SELECT 1 FROM runner.operation WHERE task_id = %s AND type = %s AND state = %s LIMIT 1",
        (task_id, TYPE, SUCCEEDED),
    )
    return await cursor.fetchone() is not None
