"""The job of the merge executor (ADR-1660 sections 4 and 7): `merging.execute` every 10 seconds, first after 30
seconds and at once when the hub queued a request or kept the facts one waits for (`agent_hub.jobs.wake`, ADR-2939),
runs one pass of `executor.run_pass`. While the feature `merge_executor` of `features.json` is off it does
nothing.

With it on, the hub's start has put the assessor in place (`agent_hub.mergepolicy.engine.install`, ADR-1688), and the
first pass wires the writer once (`wire`). The writer is `github_writer.AppWriter`, bound to the organization whose
installation acts and to that installation's authorized scope (ADR-1778): what the acting installation reaches as
GitHub reports it, intersected with what the organization lists. A request of another organization or of a repository
outside the scope is refused `not_found`. Its token source is exactly one of two, chosen by configuration
(`source_of`), never by what an App reports about itself:

1. the shared credential provider of the one App of DFX Agent, when the hub's start put it in place
   (`context.github_tokens`, a `policy.TokenSource`, `AGENT_HUB_DFX_APP_*` of ADR-1759 and the key of #1770's secrets
   socket): the scope's GitHub side is what the installation the organization chose reaches (`installed`, the
   provider's own read), its organization `AGENT_HUB_CORE_REPOS_ORG`. Nothing of the reader App
   (`AGENT_HUB_GITHUB_APP_*`, its provisioning record or `AGENT_HUB_GITHUB_API_URL`) is needed or used, and nothing
   else is used;
2. else the organization's own installation of the reader App (`github_access.InstallationTokens`), only when the
   operator's provisioning record of that installation says `writer=yes` (ADR-1778 section 3, the owner's decision of
   2026-12-19 that DEV and STG work on their own organizations' installations); its scope is that installation's.

Without either the writer stays fail-closed (`policy.Unconfigured`) and the executor claims nothing; the hub's start
then writes one line `merging.writer_not_wired reason=<reason>` (`not_wired`, `REASONS`) while the switch is on. There
is no other way to a token: no variable of a separate App, no installation-wide token.

While the hub acts outside the core repositories (switch `pull_records_outside_hub`), the writer of the shared provider
also admits a repository the installation reaches and the organization does not list (`outside_merge.access`), for the
requests of the origin `records_outside`; the organization's own installation (source 2) keeps its scope, so such a
request is refused `not_found` there.
"""

from __future__ import annotations

import logging
from collections.abc import Callable
from typing import Any, cast

from agent_hub import github_access
from agent_hub.db.pool import transaction
from agent_hub.dfx_app import shared
from agent_hub.features import MERGE_EXECUTOR
from agent_hub.jobs import Job
from agent_hub.merging import base_writer, basetake, check_writer, executor, mergecheck, policy
from agent_hub.merging.github_writer import AppWriter
from agent_hub.merging.requests import EXECUTE_JOB
from agent_hub.release import gate as release_gate

LOG = logging.getLogger("agent_hub.merging")
INTERVAL_SECONDS = 10.0
DELAY_SECONDS = 30.0
SHARED = "shared_provider"
INSTALLATION = "installation"
REASONS = ("provider_invalid", "provider_no_organization", "provider_no_scope", "no_token_source", "not_writer")
"""Why no writer is wired (`source_of`): the start's `github_tokens` is no provider; the provider without
`AGENT_HUB_CORE_REPOS_ORG`; a provider that cannot say what its installation reaches; neither the provider nor the
reader App's installation on this hub; that installation's record without `writer=yes`."""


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


def source_of(context: Any, config: Any) -> tuple[str | None, str]:
    """The executor's token source by configuration (module docstring), from memory only: `SHARED` or `INSTALLATION`
    with the same word, or None with its reason (`REASONS`). The hub's start decides the hand-over with it and the job
    wires with it, so both agree."""
    if getattr(context, "github_tokens", None) is not None:
        tokens = tokens_of(context)
        # the shared provider is the configured path: whatever it lacks fails closed, never the organization's
        # installation in its place (ADR-1778 section 5)
        reason = (
            "provider_invalid"
            if tokens is None
            else "provider_no_organization"
            if getattr(config, "core_repos_org", None) is None
            else "provider_no_scope"
            if not callable(getattr(tokens, "installed", None))
            else None
        )
        return (SHARED, SHARED) if reason is None else (None, reason)
    installation = github_access.installation_of(config)
    if installation is None:
        return None, "no_token_source"
    # only the record's `writer=yes` makes this installation the executor's token source
    return (INSTALLATION, INSTALLATION) if installation.writer else (None, "not_writer")


def writable_of(context: Any, config: Any) -> Callable[[], frozenset[str]] | None:
    """The organizations the token source `source_of` chooses can give a writer's token for now, read from memory
    (`merging.policy.set_hand_over`, #1751): the shared provider's own `organizations` (none while it is not ready),
    the organization of its own installation with `writer=yes`; None without a token source."""
    source, _reason = source_of(context, config)
    if source == SHARED:
        return cast(Callable[[], frozenset[str]] | None, getattr(tokens_of(context), "organizations", None))
    if source == INSTALLATION:
        installation = github_access.installation_of(config)
        if installation is not None:
            org = installation.org_id
            return lambda: frozenset({org})
    return None


def not_wired(context: Any, config: Any) -> str | None:
    """The start's one line when the merge executor is switched on and no writer can be wired (module docstring); None
    otherwise. Never a value."""
    if not config.features.enabled(MERGE_EXECUTOR):
        return None
    source, reason = source_of(context, config)
    return None if source is not None else f"merging.writer_not_wired reason={reason}"


def wire(context: Any) -> bool:
    """Set the writer on its one token source (module docstring), keeping the assessor in place; whether one was
    wired."""
    source, _reason = source_of(context, context.config)
    if source == SHARED:
        tokens = cast(Any, tokens_of(context))
        # the scope of the installation that acts: what the organization's chosen installation reaches, as the provider
        # reads it, and what the organization lists (ADR-1778); a source of one installation has no `reach` (ADR-2842)
        reach = getattr(tokens, "reach", None)
        scope = github_access.Scope(str(context.config.core_repos_org), tokens.installed, reach=reach)
        # while the hub acts outside the core repositories, also a repository the installation reaches and the
        # organization does not list (switch `pull_records_outside_hub`, `agent_hub.records.outside_merge.access`)
        from agent_hub.records import outside_merge  # noqa: PLC0415 - the records area imports the merging area

        writer = AppWriter(tokens, access=outside_merge.access(scope, context.config.features))
        label = "the shared provider"
    elif source == INSTALLATION:
        installation = github_access.installation_of(context.config)
        found = github_access.scope_of(context)
        if installation is None or found is None:
            return False
        scope = found
        # its kept tokens end `KEPT_SECONDS` after their exchange: no pass asks GitHub about them (ADR-1759 section 3)
        own = github_access.InstallationTokens(installation, scope)
        writer = AppWriter(own, access=scope.permission, api_url=installation.api_url)
        label = "the organization's installation"
    else:
        return False
    policy.configure(assessor=policy.current(), writer_=writer)
    # only the shared provider has the operation that writes a head; the other source shows `base_unwritable`
    basetake.SENDER[0] = base_writer.sender(shared.current, scope) if source == SHARED else None
    # nor does it build a merge result: there the rule of the base merge holds alone
    mergecheck.BUILDER[0] = check_writer.builder(shared.current, scope) if source == SHARED else None
    _Wired.scope = scope
    LOG.info("merging.execute wired %s", label)
    return True


def execute(context: Any) -> int:
    """One pass; the number of requests moved (logged when there were some), 0 while the feature is off. With a wired
    writer the pass first asks GitHub's word on the acting installation when due (outside the transaction) and reads
    the organization's list again (one keyed statement, ADR-1778); it asks nothing about the writer's tokens, whose
    bound is their own (`github_access.KEPT_SECONDS`, `dfx_app.verify`)."""
    if not context.config.features.enabled(MERGE_EXECUTOR):
        return 0
    if not _Wired.done:
        wire(context)
        if getattr(context.config, "public", None) is not None:  # without it every release is refused (ADR-1821)
            release_gate.relying(context.config)  # the release gate re-verifies approvals with it
        _Wired.done = True
    if _Wired.scope is not None:
        _Wired.scope.refresh_installed()
        with transaction(context.pool) as connection:
            _Wired.scope.refresh(connection)
    moved = executor.run_pass(context.pool, context.clock)
    if moved:
        LOG.info("merging.execute moved=%d", moved)
    return moved


def check(context: Any) -> int:
    """One pass of the check of the merge results (`mergecheck.run_pass`), a job of its own because building a group
    takes as long as GitHub needs for its merges; 0 while the feature is off or before `execute` wired the builder."""
    if not context.config.features.enabled(MERGE_EXECUTOR):
        return 0
    return mergecheck.run_pass(context.pool, context.clock)


JOBS = (
    Job(EXECUTE_JOB, INTERVAL_SECONDS, execute, initial_delay_seconds=DELAY_SECONDS, wakeable=True),
    Job(mergecheck.CHECK_JOB, INTERVAL_SECONDS, check, initial_delay_seconds=DELAY_SECONDS, wakeable=True),
)
