"""The job of the support area (ADR-027 section 4; ADR-096 section 5): `support.tell_access`, every
`INTERVAL_SECONDS`, writes the notifications `support.access` of the first accesses the requests recorded
(`agent_hub.support.store.note_access`, table `support_access_due`), the oldest first.

Each step is a transaction of its own that tells of at most `notify.STEP_WORKGROUPS` workgroups and takes them off
their row (`notify.tell_due`), so every statement stays short however many releases one request opened (ADR-1191), and
an access is told once, also when the process ends in the middle. A row that fails is logged and left for the next
pass; the others are told all the same."""

from __future__ import annotations

import logging
from typing import Any
from uuid import UUID

from agent_hub.db.pool import transaction
from agent_hub.jobs import Job
from agent_hub.support import notify

LOG = logging.getLogger("agent_hub.support")
INTERVAL_SECONDS = 5.0


def _tell(context: Any, due: UUID) -> int:
    """Tell of one row to its end; the number of notifications."""
    written = 0
    while True:
        with transaction(context.pool) as connection:
            step = notify.tell_due(connection, due)
        if step is None:
            return written
        written += step


def tell_access(context: Any) -> int:
    """One pass; the number of notifications written (logged when there were some)."""
    with transaction(context.pool) as connection:
        waiting = notify.access_due(connection)
    written = 0
    for due in waiting:
        try:
            written += _tell(context, due)
        except Exception:
            LOG.exception("support.tell_access row %s failed", due)
    if written:
        LOG.info("support.tell_access written=%d", written)
    return written


JOBS = (Job("support.tell_access", INTERVAL_SECONDS, tell_access),)
