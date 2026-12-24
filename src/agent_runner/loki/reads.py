"""Whether a task has read production logs, and whether its sessions may (ADR-775 section 3 as amended on 2026-12-23:
logs stay with the permitted provider families, `model.provision.LOG_PROVIDERS`).

A task has read production logs once a `loki.query` of one of its sessions is executing or succeeded on this device:
its row in `runner.operation` (state `executing` or `succeeded`) is the mark - no column of its own, no runner
migration. The pipeline writes `succeeded` only after the query returned (`pipeline._finish`), so the mark already
holds while the query runs: no session of the task is started, resumed or moved outside the permitted families that
could still
receive the lines; a query that ended `failed` stops counting. The lines then sit in the session's transcript and may
reach every other session of the task (a subagent's answer, an instruction to a subagent, the context checkpoint a
restarted session continues from), so the mark holds for the whole task.
The hub orders no model access outside them (`loki.access.PERMITTED_ACCESS`) for a session of such a task, and the
runner's
check of an order refuses one (`model.ordered.outside`, ADR-818). This row is only the device's own mark until the
hub has sent its next desired state: the row goes with the task's local traces when the task is closed, and another
device never had it. The lasting mark is the hub's (`logs_read` of the task's entries in the desired state, derived
from `hub.log_query`, which the hub never deletes; `model.policy.logs_read`), and `model.access.logs_read` takes
either.

For the same reason a read is allowed only while every session of the task that has not ended
(`sessions.records.FINAL`) runs on an access of a permitted family (`task_outside`, checked by `loki.access.check`):
a session whose model access is not yet known counts as outside, and so does a session of an agent program whose
family is not permitted (`model.provision.LOG_PROGRAMS`: the first and the second program) or of none recorded yet
(`runner.session.agent_program`, fail closed: the access kinds of every family have the same names), and a session in
state `resuming` whatever its `model_access`: a resume (`prompts.resume`, also the suspend and resume of a fallback
move) writes the new access only once the session runs again, so while it resumes the column may still name the old
permitted access.
"""

from __future__ import annotations

from collections.abc import Collection
from typing import Any

from psycopg import AsyncConnection

from agent_runner.sessions.records import FINAL

TYPE = "loki.query"
"""The operation type (`loki.executors.EXECUTORS`; not imported: `model.access` loads this module and nothing more)."""
READ_STATES = ("executing", "succeeded")
"""The states of a `loki.query` whose lines may already sit in a transcript (module docstring)."""
RESUMING = "resuming"
"""The session state whose `model_access` may still name the access before the resume (module docstring)."""


async def task_read(conn: AsyncConnection[Any], task_id: str) -> bool:
    """A `loki.query` of a session of the task is executing or succeeded (module docstring)."""
    cursor = await conn.execute(
        "SELECT 1 FROM runner.operation WHERE task_id = %s AND type = %s AND state = ANY(%s) LIMIT 1",
        (task_id, TYPE, list(READ_STATES)),
    )
    return await cursor.fetchone() is not None


async def task_outside(
    conn: AsyncConnection[Any], task_id: str, accesses: Collection[str], programs: Collection[str]
) -> bool:
    """A session of the task that has not ended runs on a model access outside `accesses`, on none known yet, for an
    agent program outside `programs` (`model.provision.LOG_PROGRAMS`, passed by the caller: this module imports nothing
    of the model area) or for none known yet (`runner.session.agent_program`: the access kinds of every provider family
    have the same names), or is resuming (module docstring)."""
    cursor = await conn.execute(
        "SELECT 1 FROM runner.session WHERE task_id = %s AND state <> ALL(%s)"
        " AND (state = %s OR model_access IS NULL OR model_access <> ALL(%s)"
        " OR agent_program IS NULL OR agent_program <> ALL(%s)) LIMIT 1",
        (task_id, sorted(FINAL), RESUMING, sorted(accesses), sorted(programs)),
    )
    return await cursor.fetchone() is not None
