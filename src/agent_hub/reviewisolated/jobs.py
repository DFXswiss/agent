"""The job of the isolated review tasks (ADR-1882 as amended on 2026-12-23): `reviewisolated.sweep`, every
`SWEEP_INTERVAL_SECONDS` while the switch `review_isolated` is on, decides at most `SWEEP_LIMIT` open rows of
`hub.review_isolated` per pass, the oldest first (`store.open_rows`), each in a transaction of its own (`store.step`),
so it holds no row a request needs longer than one decision (ADR-1191 section 3). A started session is placed by the
scheduler, whose hint the start sends; the notices are listed to the devices with the kind `pull`, and the device
of the parent task's newest main session gets the hint `notice_now` after a decision. A row whose decision fails is
logged and its transaction rolled back; the pass goes on with the next one.
"""

from __future__ import annotations

import logging
from typing import Any

from agent_hub.db.pool import transaction
from agent_hub.features import REVIEW_ISOLATED
from agent_hub.jobs import Job
from agent_hub.notices.routes import NOTICE_HINT
from agent_hub.sessions.effects import Effects

from . import store

LOG = logging.getLogger("agent_hub.reviewisolated")
SWEEP_INTERVAL_SECONDS = 60.0
SWEEP_LIMIT = 200


def sweep(context: Any) -> dict[str, int]:
    """One pass (module docstring); the number of rows per state or outcome after it (empty while the switch is
    off)."""
    if not context.config.features.enabled(REVIEW_ISOLATED):
        return {}
    now = context.clock()
    with transaction(context.pool) as connection:
        reviews = store.open_rows(connection, SWEEP_LIMIT)
    counted: dict[str, int] = {}
    for review in reviews:
        effects = Effects()
        try:
            with transaction(context.pool) as connection:
                stepped = store.step(
                    connection, review, now, online_seconds=context.config.device_online_seconds, effects=effects
                )
                device = connection.execute(
                    "SELECT s.device_id FROM hub.review_isolated i JOIN hub.session s ON s.task_id = i.parent_task_id"
                    " AND s.depth = 0 WHERE i.id = %s ORDER BY s.created_at DESC, s.id DESC LIMIT 1",
                    (review,),
                ).fetchone()
        except Exception:  # one row's failure is logged and never stops the others' decisions
            LOG.exception("reviewisolated.sweep review=%s failed", review)
            continue
        if device is not None and device[0] is not None:
            effects.hint(device[0], NOTICE_HINT, {})
        effects.flush()
        counted[stepped] = counted.get(stepped, 0) + 1
    if counted:
        LOG.info("reviewisolated.sweep %s", " ".join(f"{kind}={count}" for kind, count in sorted(counted.items())))
    return counted


JOBS = (Job("reviewisolated.sweep", SWEEP_INTERVAL_SECONDS, sweep),)
