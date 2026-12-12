"""Jobs of the contexts area (ADR-027 section 4): `contexts.expire` removes the uploads of context checkpoints that
received no chunk for 6 hours (an upload the runner abandoned: it retries with a new object; ADR-072 section 6). A
restore never sees such an object (only complete checkpoints are read), so removing it loses nothing.

`contexts.pr_watch_untold` (ADR-608, "Bound") audits, every `UNTOLD_INTERVAL_SECONDS`, each link of an open task whose
current conflict no session of the task was told of, or that no report read, for longer than `watch.BOUND_S`, with
its reason, once per reason (`watch.untold_pass`): also when no device reports any more, which no report could show;
and it derives the attention record of those tasks again (`blocked/conflict_untold`, which notifies the owner).

`contexts.pr_watch_outcomes` (ADR-608, "Outcomes the watch settles"), every `UNTOLD_INTERVAL_SECONDS`, books the outcome
of a link a device's `github.merge_base` made from the watch's kept state, which no device reports to
`POST /v1/device/pr-outcomes`, and books its task completed by that route's rule (`completion.settle_watched`)."""

from __future__ import annotations

import logging
from typing import Any

from agent_hub.attention import store as attention
from agent_hub.contexts import watch
from agent_hub.contexts.store import expire as expire_uploads
from agent_hub.db.pool import transaction
from agent_hub.jobs import Job
from agent_hub.sessions.effects import Effects
from agent_hub.tasks import completion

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
    """One pass of `watch.untold_pass`; the number of links audited (logged when there were some). Then the attention
    record of every task it names is derived again, each in its own transaction (`attention.store.refresh` takes the
    audit lock): an idle task with a link past the bound becomes `blocked/conflict_untold`, whose signal
    `task.attention` notifies its owner (`agent_hub.notifications.rules.attention_rule`), and a record whose link was
    told or settled meanwhile leaves it."""
    now = context.clock()
    frames = Effects()
    with transaction(context.pool) as connection:
        online = context.config.device_online_seconds
        audited, tasks = watch.untold_pass(connection, now=now, online_seconds=online, effects=frames)
    frames.flush()  # the `pr_watch` frames of the links audited, so an open page shows the reason (ADR-608)
    for task_id in tasks:
        effects = Effects()
        with transaction(context.pool) as connection:
            attention.refresh(connection, task_id, now, effects)
        effects.flush()
    if audited:
        LOG.info("contexts.pr_watch_untold audited=%d", audited)
    return audited


def pr_watch_outcomes(context: Any) -> int:
    """One pass of the outcomes the watch settles (`completion.watched_outcomes`): each link in its own transaction
    (`completion.settle_watched`, which locks the task first like `POST /v1/device/pr-outcomes`); the number booked
    (logged when there were some)."""
    now = context.clock()
    with transaction(context.pool) as connection:
        links = completion.watched_outcomes(connection)
    booked = 0
    for link in links:
        effects = Effects()
        with transaction(context.pool) as connection:
            booked += completion.settle_watched(connection, link, now, effects) is not None
        effects.flush()
    if booked:
        LOG.info("contexts.pr_watch_outcomes booked=%d", booked)
    return booked


JOBS = (
    Job("contexts.expire", EXPIRE_INTERVAL_SECONDS, expire),
    Job("contexts.pr_watch_untold", UNTOLD_INTERVAL_SECONDS, pr_watch_untold),
    Job("contexts.pr_watch_outcomes", UNTOLD_INTERVAL_SECONDS, pr_watch_outcomes),
)
