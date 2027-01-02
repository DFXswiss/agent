"""The end of a subagent whose job is done, which ends no running job (ADR-5806 section 3, ADR-088 amendment PR-5819).

The hub ends such a subagent `stopping` with the reason `REASON` (ADR-5806 step 2). The device state names that end
to the subagent's device (`end_keeps_jobs`, `agent_hub.sessions.device_state`), which stops the subagent only once no
job runs that its end would end. Until then the device names the subagent in its heartbeats in the state it rests in,
so the hub sees that the end is kept, and its watchdog leaves it alone (`agent_hub.failover.watchdog.end_kept`). Every
other stop keeps its meaning and is carried out at once: a stop that meets a session ending so takes the reason away
(`at_once`), and a session whose task closed or whose parent ends or ended keeps no job (`KEEPS_JOBS`).
"""

from __future__ import annotations

from uuid import UUID

from psycopg import Connection

from agent_hub.sessions.derive import STOPPING

REASON = "job_done"
"""The reason of `stopping` of a subagent the hub ended because its job is done."""
KEEPS_JOBS = (
    f"(s.depth > 0 AND s.state = '{STOPPING}' AND s.state_reason = '{REASON}' AND t.state <> 'closed'"
    " AND NOT EXISTS (SELECT 1 FROM hub.session up WHERE up.id = s.parent_session_id"
    f" AND up.state IN ('{STOPPING}', 'stopped', 'failed')))"
)
"""SQL over a session `s` of the task `t`: the end of this child ends no running job (`end_keeps_jobs` of the device
state) - the hub ended it because its job is done, its task is open and its parent neither ends nor ended (the parent by
the primary key)."""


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
