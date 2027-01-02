"""Jobs of the agent area (ADR-027 section 4: `agents/jobs.py:JOBS`; 11-agent-access.md section 2).

`agents.unclaimed_purge`: open and confirmed pairings that were never claimed are deleted one hour after their claim
deadline (with the sealed identity of a confirmed one); the sealed handover of a remote pairing is cleared as soon as
its claim deadline has passed (ADR-067 section 3).

`agents.restore_bound`: a session orchestrator whose claim in its VM stays `missing` longer than
`orchestrator.RESTORE_BOUND_SECONDS` while its session runs becomes `lost` and is revoked (ADR-320 section 4,
`orchestrator.expire_restores`; a paused session keeps its agent), and so does a parked orchestrator of the hosted
orchestrator that no next main session took over within `orchestrator.TAKEOVER_BOUND_SECONDS` (ADR-940 section 7);
after the commit the streams of its key are closed and its device is hinted, as for a revocation by the user.
"""

from __future__ import annotations

from typing import Any

from agent_hub.agents import orchestrator
from agent_hub.agents.fullaccess import lock_audit
from agent_hub.agents.keys import key_id_of
from agent_hub.agents.store import clear_expired_handovers, purge_unclaimed
from agent_hub.db.pool import transaction
from agent_hub.jobs import Job
from agent_hub.stream.publish import close_keys

PURGE_INTERVAL_SECONDS = 300.0
RESTORE_BOUND_INTERVAL_SECONDS = 60.0


def purge(context: Any) -> int:
    """Clear expired handovers and delete unclaimed pairings past the retention; the number of rows changed."""
    with transaction(context.pool) as connection:
        now = context.clock()
        lock_audit(connection)  # before the agents' rows (`agents.fullaccess`, Locks)
        return clear_expired_handovers(connection, now) + purge_unclaimed(connection, now)


def restore_bound(context: Any) -> int:
    """Revoke the orchestrators whose restore passed its bound (module docstring); the number revoked."""
    with transaction(context.pool) as connection:
        revoked = orchestrator.expire_restores(connection, context.clock())
        hints = orchestrator.session_hints(connection, [agent for _user, agent in revoked])
    for user, agent in revoked:
        close_keys(user, [key_id_of(agent)])
    orchestrator.publish_hints(hints)
    return len(revoked)


JOBS = (
    Job("agents.unclaimed_purge", PURGE_INTERVAL_SECONDS, purge),
    Job("agents.restore_bound", RESTORE_BOUND_INTERVAL_SECONDS, restore_bound),
)
