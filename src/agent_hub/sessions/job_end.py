"""The end of a subagent whose job is done, which ends no running job (ADR-5806 section 3, ADR-088 amendment PR-5819).

The hub ends such a subagent `stopping` with the reason `REASON` (ADR-5806 step 2). The device state names that end
to the subagent's device (`end_keeps_jobs`, `agent_hub.sessions.device_state`), which stops the subagent only once no
job runs that its end would end. Every other stop keeps its meaning and is carried out at once: a stop that meets a
session ending so takes the reason away (`at_once`), and the device state leaves the field out for a session whose task
closed or whose parent ends or ended.
"""

from __future__ import annotations

from uuid import UUID

from psycopg import Connection

REASON = "job_done"
"""The reason of `stopping` of a subagent the hub ended because its job is done."""


def at_once(connection: Connection, session_id: UUID | str) -> bool:
    """A stop of a person or of the parent met a session that is ending already: an end that kept the jobs no longer
    does, so its device carries it out at once. True when the session ended so; the caller holds its row. One statement
    by the primary key."""
    row = connection.execute(
        "UPDATE hub.session SET state_reason = NULL WHERE id = %s AND state = 'stopping' AND state_reason = %s"
        " RETURNING id",
        (session_id, REASON),
    ).fetchone()
    return row is not None
