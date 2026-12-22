"""Jobs of the subscriptions area (ADR-027 section 4): `subscriptions.prune_history` removes the samples of the course
of "net free" older than their retention (`agent_hub.subscriptions.history.prune`), every 5 minutes like the
monitoring's rollup pass; `subscriptions.prepare_courses` prepares each user's course of "net free" for the page
(`agent_hub.subscriptions.prepared`, ADR-1191 section 4) as often; `subscriptions.warm_signatures` makes the signature
checks of the stored subscription records right after the hub's start and every hour after
(`agent_hub.subscriptions.verdict.warm`, ADR-1191: the access decision finds them made). It is no job `at_start`: it
only fills the kept checks, which every verdict makes itself when they are missing, so it never holds the start up or
stops it (`agent_hub.jobs.runner.JobRunner.prepare`)."""

from __future__ import annotations

from typing import Any

from agent_hub.db.pool import transaction
from agent_hub.jobs import Job
from agent_hub.subscriptions import verdict
from agent_hub.subscriptions.history import SAMPLE_SECONDS, prune

WARM_SECONDS = 3600.0
"""How often the signature checks are made again after the start: a changed writer key or a check the full cache let go
(`verdict.SIGNED_KEPT`) is made again in the background, not in a request."""


def prune_history(context: Any) -> int:
    """One pass on the hub clock; the number of samples removed."""
    with transaction(context.pool) as connection:
        return prune(connection, context.clock())


def prepare_courses(context: Any) -> int:
    """One pass of `agent_hub.subscriptions.prepared.prepare_courses`; the number of series it prepared."""
    from agent_hub.subscriptions import prepared  # noqa: PLC0415 - the summary's imports reach this area's jobs

    done = prepared.prepare_courses(context)
    return done.advanced + done.filled


def warm_signatures(context: Any) -> int:
    """One pass of `verdict.warm`; the number of records judged."""
    return verdict.warm(lambda: transaction(context.pool), context.config.platform_root_key)


JOBS = (
    Job("subscriptions.prune_history", float(SAMPLE_SECONDS), prune_history, initial_delay_seconds=60.0),
    # the course of "net free" each user's page reads (ADR-1191 section 4), as often as samples arrive
    Job("subscriptions.prepare_courses", float(SAMPLE_SECONDS), prepare_courses, initial_delay_seconds=0.0),
    Job("subscriptions.warm_signatures", WARM_SECONDS, warm_signatures, initial_delay_seconds=0.0),
)
