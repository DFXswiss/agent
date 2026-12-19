"""The job of the merge executor (ADR-1660 sections 4 and 7): `merging.execute` every 10 seconds, first after 30
seconds, runs one pass of `executor.run_pass`. While the feature `merge_executor` of `features.json` is off it does
nothing.

With it on, the hub's start has put the assessor in place (`agent_hub.mergepolicy.engine.install`, ADR-1688), and the
first pass wires the writer once (`wire`): when the hub's start put the shared credential provider of the one App of
DFX Agent in place (`context.github_tokens`, a `policy.TokenSource`, task #2218) the writer is
`github_writer.AppWriter` with it; without it the writer stays fail-closed (`policy.Unconfigured`) and the executor
claims nothing. There is no other way to a token: no variable of a separate App, no installation-wide token. The
writer is bound to the organization whose installation the hub holds and to its authorized scope (ADR-1778): a
request of another organization or of a repository outside the scope is refused `not_found`.
"""

from __future__ import annotations

import logging
import time
from typing import Any, cast

from agent_hub import github_access
from agent_hub.db.pool import transaction
from agent_hub.features import MERGE_EXECUTOR
from agent_hub.jobs import Job
from agent_hub.merging import executor, policy
from agent_hub.merging.github_writer import AppWriter

LOG = logging.getLogger("agent_hub.merging")
INTERVAL_SECONDS = 10.0
DELAY_SECONDS = 30.0


class _Wired:
    """Whether this process wired the executor's writer already (one wiring per process), and the scope it wired."""

    done = False
    tried_at: float | None = None
    scope: github_access.Scope | None = None


REWIRE_SECONDS = 300.0
"""How often a process without a writer asks again (`execute`)."""


def tokens_of(context: Any) -> policy.TokenSource | None:
    """The hub's shared credential provider (module docstring), None while the hub's start has none."""
    return cast(policy.TokenSource | None, getattr(context, "github_tokens", None))


def wire(context: Any) -> bool:
    """Set the writer on the shared credential provider (module docstring), keeping the assessor in place; whether the
    hub has one. The writer acts only for the organization whose installation this hub holds and only on the
    repositories it authorized (`agent_hub.github_access`, ADR-1778): without an installation it is not wired."""
    installation = github_access.installation_of(context.config)
    scope = github_access.scope_of(context)
    if installation is None or scope is None:
        return False
    tokens = tokens_of(context)
    source = "the shared provider"
    if tokens is None:
        # no shared provider: the organization's own installation, when it may write (ADR-1778 section 5)
        own = github_access.InstallationTokens(installation, scope)
        if not own.writes():
            own.close()
            return False
        tokens, source = own, "the organization's installation"
    writer = AppWriter(tokens, access=scope.permits, api_url=installation.api_url)
    policy.configure(assessor=policy.current(), writer_=writer)
    _Wired.scope = scope
    LOG.info("merging.execute wired %s", source)
    return True


def execute(context: Any) -> int:
    """One pass; the number of requests moved (logged when there were some), 0 while the feature is off. A process
    that has no writer yet tries to wire one at most every `REWIRE_SECONDS` (an installation that did not answer is
    asked again); one that has one keeps it. With a wired writer the pass first reads the organization's scope again
    (one keyed statement, ADR-1778)."""
    if not context.config.features.enabled(MERGE_EXECUTOR):
        return 0
    now = time.monotonic()
    if not _Wired.done and (_Wired.tried_at is None or now - _Wired.tried_at >= REWIRE_SECONDS):
        _Wired.tried_at = now
        _Wired.done = wire(context)
    if _Wired.scope is not None:
        with transaction(context.pool) as connection:
            _Wired.scope.refresh(connection)
    moved = executor.run_pass(context.pool, context.clock)
    if moved:
        LOG.info("merging.execute moved=%d", moved)
    return moved


JOBS = (Job("merging.execute", INTERVAL_SECONDS, execute, initial_delay_seconds=DELAY_SECONDS),)
