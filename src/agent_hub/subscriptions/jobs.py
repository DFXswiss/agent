"""Jobs of the subscriptions area (ADR-027 section 4): `subscriptions.prune_history` removes the samples of the course
of "net free" older than their retention (`agent_hub.subscriptions.history.prune`), every 5 minutes like the
monitoring's rollup pass; `subscriptions.prepare_courses` prepares each user's course of "net free" for the page
(`agent_hub.subscriptions.prepared`, ADR-1191 section 4) as often."""

from __future__ import annotations

from typing import Any

from agent_hub.db.pool import transaction
from agent_hub.jobs import Job
from agent_hub.subscriptions.history import SAMPLE_SECONDS, prune


def prune_history(context: Any) -> int:
    """One pass on the hub clock; the number of samples removed."""
    with transaction(context.pool) as connection:
        return prune(connection, context.clock())


def prepare_courses(context: Any) -> int:
    """One pass of `agent_hub.subscriptions.prepared.prepare_courses`; the number of series it prepared."""
    from agent_hub.subscriptions import prepared  # noqa: PLC0415 - the summary's imports reach this area's jobs

    done = prepared.prepare_courses(context)
    return done.advanced + done.filled


JOBS = (
    Job("subscriptions.prune_history", float(SAMPLE_SECONDS), prune_history, initial_delay_seconds=60.0),
    # the course of "net free" each user's page reads (ADR-1191 section 4), as often as samples arrive
    Job("subscriptions.prepare_courses", float(SAMPLE_SECONDS), prepare_courses, initial_delay_seconds=0.0),
)
