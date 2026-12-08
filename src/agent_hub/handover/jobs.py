"""Jobs of the handover area (ADR-027 section 4): `handover.expire` ends a handed CI check its target never took up
or lost and releases the workspace objects no open run or check names (`agent_hub.handover.checks.expire`); it
deletes nothing (KONZEPT E-66)."""

from __future__ import annotations

import logging
from typing import Any

from agent_hub.db.pool import transaction
from agent_hub.handover import checks
from agent_hub.jobs import Job

LOG = logging.getLogger("agent_hub.handover")
EXPIRE_INTERVAL_SECONDS = 600.0


def expire(context: Any) -> int:
    """One pass; the number of checks ended and objects released (logged when there were some)."""
    with transaction(context.pool) as connection:
        changed = checks.expire(connection, context.clock())
    if changed:
        LOG.info("handover.expire changed=%d", changed)
    return changed


JOBS = (Job("handover.expire", EXPIRE_INTERVAL_SECONDS, expire),)
