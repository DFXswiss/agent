"""The job that starts the passes of the hosted orchestrators (`passes`): `orchestration.sweep`, every
`SWEEP_INTERVAL_SECONDS`, reads the users page by page and decides each whose pass may be due, in a transaction of its
own. The events of that time become one pass. The device of a session that can take its pass is told after the commit
(the hint `notice_now`). A user whose decision fails is logged and never stops the others; one whose turn at the audit
lock did not come is looked at again with the next sweep.
"""

from __future__ import annotations

import logging
from typing import Any
from uuid import UUID

import psycopg

from agent_hub.audit.chain import AuditHeld
from agent_hub.db.pool import transaction
from agent_hub.jobs import Job
from agent_hub.notices.routes import NOTICE_HINT
from agent_hub.orchestration import passes
from agent_hub.sessions.effects import Effects

LOG = logging.getLogger("agent_hub.orchestration")
SWEEP_INTERVAL_SECONDS = 15.0
SWEEP_LIMIT = 200
"""The users one sweep decides, up to the end of the page that reaches it."""
FIRST = UUID(int=0)
_after: list[UUID] = [FIRST]
"""The last user of a full sweep: the next one goes on after it. A position of this process only, never a fact."""


def sweep(context: Any) -> int:
    """One look at the users whose pass may be due (module docstring); the number of devices told."""
    now, told = context.clock(), 0
    users: list[UUID] = []
    after: UUID | None = _after[0]
    while after is not None and len(users) < SWEEP_LIMIT:
        with transaction(context.pool) as connection:
            found, after = passes.candidates(connection, now, after)
        users += found
    _after[0] = after or FIRST
    for user in users:
        try:
            with transaction(context.pool) as connection:
                device = passes.step(connection, user, now)
        except (AuditHeld, psycopg.errors.LockNotAvailable):
            continue
        except Exception:  # one user's failure is logged with the ID and never stops the others
            LOG.exception("orchestration.sweep user=%s failed", user)
            continue
        if device is not None:
            effects = Effects()
            effects.hint(device, NOTICE_HINT, {})
            effects.flush()
            told += 1
    return told


JOBS = (Job("orchestration.sweep", SWEEP_INTERVAL_SECONDS, sweep),)
