"""The jobs of the release gate (ADR-1821):

- `release.facts` every 30 seconds, first after 20 seconds, runs one pass of `facts.read_facts` with the hub's shared
  credential provider of DFX Agent's one App (`merging.jobs.tokens_of`) (section 9), each kept read with
  `stale.sweep_pull` in its transaction, then `stale.sweep` (section 6: every open request whose observed facts moved
  since its creation, whose pull request closed or that expired becomes `void`). While the feature `merge_requests` is
  off, or without a provider, it reads nothing and every release approval is refused (`facts_missing`, or the routes
  are gone); the sweep runs anyway, so the reader's recorded changes void a request also then. Then, for the waiting
  canaries (section 13), `canary.read_heads` keeps the head of the canary branch (with a provider) and `canary.settle`
  judges each from the database alone.
- `release.overview` every `INTERVAL_SECONDS`, a little after `release.facts`, reads what a release brings once per
  pair of its head and the head of `main`, and every time which checks GitHub requires on `main` (`overview.collect`,
  `rules.run_pass`, section 12).
- `release.records` every `record_status.INTERVAL_SECONDS` writes the result of each finished review of a release a
  person started as a commit status on its head, where the release gate of the repository reads it
  (`agent_hub.release.record_status`).
- `release.trust` every `TRUST_SECONDS`, first at once, reads the trusted configuration of the hub's host
  (`HubConfig.release_trust_dir`, `trust.reload`) into memory; the only reader of those files in the hub (the
  command `agent-hub release canary` reads them in its own process). A failed read leaves no trust in memory
  (fail-closed) and is logged with its code only.
- `release.review_close` every `INTERVAL_SECONDS`, first after one interval, closes the tasks of replaced reviews
  (`review_close.drain`), which the start that replaced them only marked; the marks outlive a restart of the hub.
- `release.totals` counts the totals of `GET /v1/me/release-reviews` a change moved and tells the persons' open pages
  (`totals.drain`, KONZEPT E-101, CONTRIBUTING E-105). The commit of the change wakes it, and it asks for its next pass
  at the moment the next counted grant ends; `totals.NET_SECONDS` is only the safety net.
"""

from __future__ import annotations

import logging
from typing import Any

from agent_hub.features import MERGE_REQUESTS
from agent_hub.jobs import Job
from agent_hub.merging.jobs import tokens_of
from agent_hub.release import canary, facts, overview, record_status, review_close, stale, totals, trust

LOG = logging.getLogger("agent_hub.release")
INTERVAL_SECONDS = 30.0
DELAY_SECONDS = 20.0
TRUST_SECONDS = 30.0
"""How often the trusted configuration is read again: an operator's change (a key withdrawn) holds within it."""


def collect(context: Any) -> int:
    """One pass: read the facts (with a provider), then void every open request whose kept observation moved or that
    expired (`stale.sweep`, ADR-1821 section 6, also without a provider); the number of release pull requests read
    with facts, 0 while the feature is off or no provider."""
    tokens = tokens_of(context) if context.config.features.enabled(MERGE_REQUESTS) else None
    read = 0
    if tokens is not None:
        read = facts.read_facts(context.pool, context.clock, tokens, after_keep=stale.sweep_pull)
    if read:
        LOG.info("release.facts read=%d", read)
    voided = stale.sweep(context.pool, context.clock)  # also while the switch is off: nothing collects meanwhile
    if voided:
        LOG.info("release.facts voided=%d", len(voided))
    # after the sweep, so a request voided in this pass ends its canary in the same pass; `settle` also while the
    # feature `merge_requests` is off
    if tokens is not None:
        canary.read_heads(context.pool, context.clock, tokens)
    canary.settle(context.pool, context.clock)
    return read


def reload_trust(context: Any) -> int:
    """Read the trusted configuration into memory; 1 when it holds, else 0 (the code is logged)."""
    config = context.config
    refused = trust.reload(
        getattr(config, "release_trust_dir", None),
        str(config.public.rp_id),
        owner=int(getattr(config, "release_trust_owner", trust.OWNER_UID)),
        now=context.clock(),
    )
    if refused is not None:
        LOG.warning("release.trust untrusted code=%s", refused)
        return 0
    return 1


JOBS = (
    Job("release.facts", INTERVAL_SECONDS, collect, initial_delay_seconds=DELAY_SECONDS),
    Job("release.overview", INTERVAL_SECONDS, overview.collect, initial_delay_seconds=DELAY_SECONDS + 5.0),
    Job("release.records", record_status.INTERVAL_SECONDS, record_status.collect, initial_delay_seconds=DELAY_SECONDS),
    Job("release.trust", TRUST_SECONDS, reload_trust, initial_delay_seconds=0.0),
    Job("release.review_close", INTERVAL_SECONDS, review_close.drain, initial_delay_seconds=INTERVAL_SECONDS),
    Job(totals.JOB, totals.NET_SECONDS, totals.drain, wakeable=True, spacing_seconds=totals.SPACING_SECONDS),
)
