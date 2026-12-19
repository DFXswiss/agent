"""The jobs of the release gate (ADR-1821):

- `release.facts` every 30 seconds, first after 20 seconds, runs one pass of `facts.read_facts` with the hub's shared
  credential provider of DFX Agent's one App (`merging.jobs.tokens_of`) (section 9). While the feature `merge_requests`
  is off, or the hub has no provider, it does nothing, and every release approval is refused `facts_missing`.
- `release.trust` every `TRUST_SECONDS`, first at once, reads the trusted configuration of the hub's host
  (`HubConfig.release_trust_dir`, `trust.reload`) into memory; the only reader of those files. A failed read leaves no
  trust in memory (fail-closed) and is logged with its code only.
"""

from __future__ import annotations

import logging
from typing import Any

from agent_hub.features import MERGE_REQUESTS
from agent_hub.jobs import Job
from agent_hub.merging.jobs import tokens_of
from agent_hub.release import facts, trust

LOG = logging.getLogger("agent_hub.release")
INTERVAL_SECONDS = 30.0
DELAY_SECONDS = 20.0
TRUST_SECONDS = 30.0
"""How often the trusted configuration is read again: an operator's change (a key withdrawn) holds within it."""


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


def reload_trust(context: Any) -> int:
    """Read the trusted configuration into memory; 1 when it holds, else 0 (the code is logged)."""
    config = context.config
    refused = trust.reload(getattr(config, "release_trust_dir", None), str(config.public.rp_id), now=context.clock())
    if refused is not None:
        LOG.warning("release.trust untrusted code=%s", refused)
        return 0
    return 1


JOBS = (
    Job("release.facts", INTERVAL_SECONDS, collect, initial_delay_seconds=DELAY_SECONDS),
    Job("release.trust", TRUST_SECONDS, reload_trust, initial_delay_seconds=0.0),
)
