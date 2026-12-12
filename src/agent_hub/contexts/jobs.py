"""Jobs of the contexts area (ADR-027 section 4): `contexts.expire` removes the uploads of context checkpoints that
received no chunk for 6 hours (an upload the runner abandoned: it retries with a new object; ADR-072 section 6). A
restore never sees such an object (only complete checkpoints are read), so removing it loses nothing.

`contexts.pr_watch_untold` (ADR-608, "Bound") audits, every `UNTOLD_INTERVAL_SECONDS`, each link of an open task whose
current conflict no session of the task was told of, or that no report read, for longer than `watch.BOUND_S`, with
its reason, once per reason (`watch.untold_pass`): also when no device reports any more, which no report could show."""

from __future__ import annotations

import logging
from typing import Any

from agent_hub.contexts import watch
from agent_hub.contexts.store import expire as expire_uploads
from agent_hub.db.pool import transaction
from agent_hub.jobs import Job

LOG = logging.getLogger("agent_hub.contexts")
EXPIRE_INTERVAL_SECONDS = 600.0
UNTOLD_INTERVAL_SECONDS = 60.0


def expire(context: Any) -> int:
    """One pass; the number of uploads removed (logged when there were some)."""
    with transaction(context.pool) as connection:
        removed = expire_uploads(connection, context.clock())
    if removed:
        LOG.info("contexts.expire removed=%d", removed)
    return removed


def pr_watch_untold(context: Any) -> int:
    """One pass of `watch.untold_pass`; the number of links audited (logged when there were some)."""
    with transaction(context.pool) as connection:
        audited = watch.untold_pass(
            connection, now=context.clock(), online_seconds=context.config.device_online_seconds
        )
    if audited:
        LOG.info("contexts.pr_watch_untold audited=%d", audited)
    return audited


JOBS = (
    Job("contexts.expire", EXPIRE_INTERVAL_SECONDS, expire),
    Job("contexts.pr_watch_untold", UNTOLD_INTERVAL_SECONDS, pr_watch_untold),
)
