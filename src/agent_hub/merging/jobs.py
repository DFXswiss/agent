"""The job of the merge executor (ADR-1660 sections 4 and 7): `merging.execute` every 10 seconds, first after 30
seconds, runs one pass of `executor.run_pass`. While the feature `merge_executor` of `features.json` is off it does
nothing.

With it on, the hub's start has put the assessor in place (`agent_hub.mergepolicy.engine.install`, ADR-1688), and the
first pass wires the writer once (`wire`). The writer is `github_writer.AppWriter`, bound to the organization whose
installation the hub holds and to its authorized scope (ADR-1778): a request of another organization or of a
repository outside the scope is refused `not_found`. Its token source is exactly one of two, chosen by configuration,
never by what an App reports about itself:

1. the shared credential provider of the one App of DFX Agent, when the hub's start put it in place
   (`context.github_tokens`, a `policy.TokenSource`); then nothing else is used;
2. else the organization's own installation (`github_access.InstallationTokens`), only when the operator's
   provisioning record of that installation says `writer=yes` (ADR-1778 section 3, the owner's decision of
   2026-12-19 that DEV and STG work on their own organizations' installations).

Without either the writer stays fail-closed (`policy.Unconfigured`) and the executor claims nothing. There is no other
way to a token: no variable of a separate App, no installation-wide token.
"""

from __future__ import annotations

import logging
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
    scope: github_access.Scope | None = None


def tokens_of(context: Any) -> policy.TokenSource | None:
    """The hub's shared credential provider (module docstring), None while the hub's start has none or the context's
    `github_tokens` is anything but a provider (a `token` and a `drop` to call), so the writer stays fail-closed."""
    tokens = getattr(context, "github_tokens", None)
    if not (callable(getattr(tokens, "token", None)) and callable(getattr(tokens, "drop", None))):
        return None
    return cast(policy.TokenSource, tokens)


def wire(context: Any) -> bool:
    """Set the writer on its one token source (module docstring), keeping the assessor in place; whether one was
    wired. Without the organization's installation on this hub nothing is wired."""
    installation = github_access.installation_of(context.config)
    scope = github_access.scope_of(context)
    if installation is None or scope is None:
        return False
    tokens = tokens_of(context)
    source = "the shared provider"
    if tokens is None:
        if getattr(context, "github_tokens", None) is not None:
            # the shared provider is the configured path but no provider (`tokens_of`): fail closed, never the
            # organization's installation in its place (ADR-1778 section 5)
            return False
        if not installation.writer:  # the record does not make this installation the executor's token source
            return False
        tokens, source = github_access.InstallationTokens(installation, scope), "the organization's installation"
    writer = AppWriter(tokens, access=scope.permits, known=lambda: scope.known, api_url=installation.api_url)
    policy.configure(assessor=policy.current(), writer_=writer)
    _Wired.scope = scope
    LOG.info("merging.execute wired %s", source)
    return True


def execute(context: Any) -> int:
    """One pass; the number of requests moved (logged when there were some), 0 while the feature is off. With a wired
    writer the pass first asks GitHub's word on the installation when due (outside the transaction) and reads the
    organization's list again (one keyed statement, ADR-1778)."""
    if not context.config.features.enabled(MERGE_EXECUTOR):
        return 0
    if not _Wired.done:
        wire(context)
        _Wired.done = True
    if _Wired.scope is not None:
        _Wired.scope.refresh_installed()
        with transaction(context.pool) as connection:
            _Wired.scope.refresh(connection)
    moved = executor.run_pass(context.pool, context.clock)
    if moved:
        LOG.info("merging.execute moved=%d", moved)
    return moved


JOBS = (Job("merging.execute", INTERVAL_SECONDS, execute, initial_delay_seconds=DELAY_SECONDS),)
