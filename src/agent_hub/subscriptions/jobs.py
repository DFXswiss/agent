"""Jobs of the subscriptions area (ADR-027 section 4): `subscriptions.prune_history` removes the samples of the course
of "net free" older than their retention (`agent_hub.subscriptions.history.prune`), every 5 minutes like the
monitoring's rollup pass."""

from __future__ import annotations

from typing import Any

from agent_hub.db.pool import transaction
from agent_hub.jobs import Job
from agent_hub.subscriptions.history import SAMPLE_SECONDS, prune


def prune_history(context: Any) -> int:
    """One pass on the hub clock; the number of samples removed."""
    with transaction(context.pool) as connection:
        return prune(connection, context.clock())


JOBS = (Job("subscriptions.prune_history", float(SAMPLE_SECONDS), prune_history, initial_delay_seconds=60.0),)
