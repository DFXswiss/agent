"""The job of auto-fix (ADR-1088 section 11): `autofix.sweep`, every `SWEEP_INTERVAL_SECONDS`, wakes the tasks whose
newest main session ended while their order waits and whose device does not report, and tells a person of a blocked
conflict a report could not tell (`store.sweep`). Nothing runs while the feature `auto_fix_conflicts` is off."""

from __future__ import annotations

import logging
from typing import Any

from agent_hub.autofix import store
from agent_hub.db.pool import transaction
from agent_hub.jobs import Job
from agent_hub.sessions.effects import Effects

LOG = logging.getLogger("agent_hub.autofix")
SWEEP_INTERVAL_SECONDS = 60.0


def sweep(context: Any) -> int:
    """One pass; the number of events audited (logged when there were some), each counted after the commit."""
    switches = context.config.features
    if not store.enabled(switches):
        return 0
    effects = Effects()
    with transaction(context.pool) as connection:
        events = store.sweep(
            connection,
            switches=switches,
            now=context.clock(),
            online_seconds=context.config.device_online_seconds,
            effects=effects,
        )
    effects.flush()
    for event in events:
        store.count(event)
    if events:
        LOG.info("autofix.sweep events=%d", len(events))
    return len(events)


JOBS = (Job("autofix.sweep", SWEEP_INTERVAL_SECONDS, sweep),)
