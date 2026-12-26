"""The Ready-only writer of the organization of the hub's installation (docs/platform/pull-request-records.md, "The hub
acts outside the core repositories"; switch `pull_records_outside_hub`).

`live.WRITER` holds no organization until the hub's start registers one. While the hub acts outside the core
repositories (`outside_read.acting`), the start registers this writer for the organization of the one App of DFX Agent
(`AGENT_HUB_CORE_REPOS_ORG`, the tenant of the shared provider) with `register`, and the stop removes it again
(`unregister`); with the switch off, or without the one App, nothing is registered and every path stays as before.

It writes only Ready and its compensation back to draft (`KINDS`): every other write of `prflow.live` - the status,
the dispatch, the re-run, the cancel and the approval - is refused `ready_only` before any call, so the registration
gives `prflow.live` no other write. Each write goes through the provider's role `coordinator` and its existing operation
`pull.lifecycle` (`dfx_app.json`: `metadata` read, `contents` and `pull_requests` write, ADR-1759 section 7) and sends
nothing but the GraphQL request of one of the two mutations the provider admits for it (`provider.MUTATIONS`). The node
ID comes from the hub's own read (`hub.core_pull.node_id`, or the facts of `hub.pull_record_pull`), never from a read of
its own (E-93): a write without it is refused `not_lifecycle`. A repository the installation does not reach as GitHub
last reported it (`Scope.reaches`) is refused `not_found` before the provider is asked; the provider refuses any
repository outside the installation's account in any case. Which pull request may be written - the core repositories'
reader row, or a row the hub keeps outside them - the caller decided before (`prflow.ready`,
`agent_hub.records.outside_write`).

The same registration makes the hub's own Ready of the core repositories writable (`readying.writes_for`,
`prflow.ready`), which no writer reached before; it is behind the same switch.

Which switches register the writer is the caller's predicate (`register`, keyword `wanted`, called with the hub's
switches): None is `outside_read.acting`. The hub's start passes `wanted`: the hub acts outside the core repositories,
or it merges every finished pull request of an admin by itself (switch `hub_self_merge`,
`agent_hub.automerge.selfmerge`) and so takes finished drafts of the core repositories out of draft. Every other
condition - the organization, the one App, `hub_pr_live` off and no writer that can write already in place - holds for
every predicate.

While the switch `hub_pr_live` is on, nothing is registered: `prflow.live` and the shadow job would then hand every
other write of the organization (the status, the dispatch, the re-run, the cancel, the approval) to this writer, which
refuses it, so those intents would end refused instead of waiting for a full writer (`prflow.dispatch`, module
docstring). The full writer of `prflow.live` stays an operator's registration.
"""

from __future__ import annotations

import re
from collections.abc import Callable, Mapping
from typing import Any
from uuid import UUID

from agent_hub import github_access
from agent_hub.coordinator.writes import RATE_LIMITED
from agent_hub.dfx_app import shared
from agent_hub.dfx_app.provider import DfxAppError, DfxAppProvider
from agent_hub.features import HUB_PR_LIVE, HUB_SELF_MERGE

from . import live

ROLE, OPERATION = "coordinator", "pull.lifecycle"
"""The provider's role and operation of the writes (`dfx_app.json`, ADR-1759)."""
KINDS = frozenset({"ready", "draft_hold"})
"""The only writes of this writer."""
READY_ONLY = "ready_only"
"""The refusal of every other write (module docstring)."""
REGISTERED: list[live.OrgWriters | None] = [None]
"""The writers `register` put into `live.WRITER`, so `unregister` removes exactly those."""


def _code(code: str) -> str:
    """A refusal code in lower case, at most 40 characters of `[a-z0-9_]` (`live.WriteRefused`)."""
    return re.sub(r"[^a-z0-9_]", "_", code.lower())[:40] or "unknown"


class ReadyWriter:
    """The writer of one organization (module docstring): `org` the provider's tenant in lower case, `source` answers
    the process's provider and `scope` the installation's scope."""

    def __init__(
        self,
        org: str,
        scope: Callable[[], github_access.Scope | None],
        source: Callable[[], DfxAppProvider | None] | None = None,
    ) -> None:
        self._org = org.lower()
        self._scope = scope
        self._source = shared.current if source is None else source

    def available(self) -> bool:
        """The provider is ready and acts for this organization, from memory only."""
        provider = self._source()
        return provider is not None and provider.ready() and str(provider.tenant).lower() == self._org

    def write(self, write: live.Write) -> str | None:
        """The Ready or the draft of `write` (module docstring); `live.WriteRefused` with a code when it cannot."""
        if write.kind not in KINDS:
            raise live.WriteRefused(READY_ONLY)
        if write.org is None or str(write.org).lower() != self._org:
            raise live.WriteRefused(live.ORG_REFUSED)
        found = self._scope()
        if found is None or not found.reaches(write.repo):
            raise live.WriteRefused(github_access.NOT_FOUND)
        provider = self._source()
        if provider is None:
            raise live.WriteRefused(_code(shared.refusal()))
        try:
            client = provider.role(ROLE).client(OPERATION, write.repo, tenant=self._org)
        except DfxAppError as error:
            raise live.WriteRefused(_code(error.code)) from None
        return live.GitHubWriter(_call(client), {}).write(write)


def _call(client: Any) -> live.Call:
    """The one call `live.GitHubWriter` makes for a Ready or a draft, through the provider's scoped client: only the
    GraphQL request of the mutation (`not_lifecycle` for any other); GitHub's rate limit is its status, as every other
    answer of GitHub, and any other failure of the provider its code."""

    def call(method: str, path: str, body: Mapping[str, Any] | None) -> tuple[int, Any]:
        if method != "POST" or path != "/graphql" or body is None:
            raise live.WriteRefused("not_lifecycle")
        try:
            answer = client.graphql(str(body.get("query")), body.get("variables"))
        except DfxAppError as error:
            if error.code == RATE_LIMITED and error.status is not None:
                return int(error.status), None
            raise live.WriteRefused(_code(error.code)) from None
        return int(answer.status), answer.data

    return call


def wanted(switches: Any) -> bool:
    """The predicate of the hub's start (module docstring)."""
    from agent_hub.records import outside_read  # noqa: PLC0415 - the records area imports the operations

    return bool(outside_read.acting(switches) or switches.enabled(HUB_SELF_MERGE))


def register(config: Any, *, wanted: Callable[[Any], bool] | None = None) -> bool:
    """Register the writer of the installation's organization in `live.WRITER` at the hub's start while `wanted` holds
    for the hub's switches and the one App of DFX Agent is configured (module docstring); whether it did. `wanted`
    None is `outside_read.acting`, the hub acting outside the core repositories."""
    from agent_hub.records import outside_read  # noqa: PLC0415 - the records area imports the operations

    org, switches = getattr(config, "core_repos_org", None), getattr(config, "features", None)
    holds = outside_read.acting if wanted is None else wanted
    if org is None or getattr(config, "dfx_app", None) is None or switches is None or not holds(switches):
        return False
    if switches.enabled(HUB_PR_LIVE):
        return False  # `prflow.live` would take every other write of the organization to this writer, which refuses it
    if live.WRITER[0].available():
        return False  # a writer something else put in place and that can write stays
    writer = ReadyWriter(str(org), lambda: github_access.scope_for(config))
    found = live.OrgWriters({UUID(str(org)): writer})
    live.WRITER[0] = found
    REGISTERED[0] = found
    return True


def unregister() -> None:
    """Remove the writers `register` put in place, at the hub's stop; a writer set since by anything else stays."""
    if REGISTERED[0] is not None and live.WRITER[0] is REGISTERED[0]:
        live.WRITER[0] = live.OrgWriters()
    REGISTERED[0] = None
