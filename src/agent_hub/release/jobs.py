"""The job of the release gate's facts (ADR-1821 section 9): `release.facts` every 30 seconds, first after 20 seconds,
runs one pass of `facts.read_facts` with the hub's shared credential provider of DFX Agent's one App
(`merging.jobs.tokens_of`). While the feature `merge_requests` is off, or the hub has no provider, it does nothing, and
every release approval is refused `facts_missing`.
"""

from __future__ import annotations

import logging
from typing import Any

from agent_hub.features import MERGE_REQUESTS
from agent_hub.jobs import Job
from agent_hub.merging.jobs import tokens_of
from agent_hub.release import facts

LOG = logging.getLogger("agent_hub.release")
INTERVAL_SECONDS = 30.0
DELAY_SECONDS = 20.0


def collect(context: Any) -> int:
    """One pass; the number of release pull requests read with facts, 0 while the feature is off or no provider."""
    if not context.config.features.enabled(MERGE_REQUESTS):
        return 0
    tokens = tokens_of(context)
    if tokens is None:
        return 0
    read = facts.read_facts(context.pool, context.clock, tokens)
    if read:
        LOG.info("release.facts read=%d", read)
    return read


JOBS = (Job("release.facts", INTERVAL_SECONDS, collect, initial_delay_seconds=DELAY_SECONDS),)
