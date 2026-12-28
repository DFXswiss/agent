"""The Ready-only writer of the organization of the hub's installation (docs/platform/pull-request-records.md, "The hub
acts outside the core repositories"; switch `pull_records_outside_hub`), and the registration of the hub's writers.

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
its own (E-93): a write without it is refused `no_node_id`. A repository the installation does not reach as GitHub
last reported it (`Scope.reaches`) is refused `not_found` before the provider is asked, and one on which that report
does not decide yet (`Scope.decides`, ADR-2842) `scope_unknown`, unsent, so it is planned again; the provider refuses
any repository outside the installation's account in any case. Which pull request may be written - the core
repositories' reader row, or a row the hub keeps outside them - the caller decided before (`prflow.ready`,
`agent_hub.records.outside_write`).

The same registration makes the hub's own Ready of the core repositories writable (`readying.writes_for`,
`prflow.ready`), which no writer reached before; it is behind the same switch.

Which switches register the writer is the caller's predicate (`register`, keyword `wanted`, called with the hub's
switches): None is `outside_read.acting`. The hub's start passes `wanted`: the hub acts outside the core repositories,
or it merges every finished pull request of an admin by itself (switch `hub_self_merge`,
`agent_hub.automerge.selfmerge`) and so takes finished drafts of the core repositories out of draft. Every other
condition - the organization, the one App and no writer that can write already in place - holds for every predicate.

While the switches `hub_pr_orchestration` and `hub_pr_live` are on, `register` puts the full writer
(`agent_hub.prflow.full_writer`) in place of this one, whatever the predicate says: it writes Ready and its compensation
as this one does, and every other write of `prflow.live`. An organization so never has two writers, and `unregister`
removes whichever the start registered.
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
from agent_hub.features import HUB_PR_LIVE, HUB_PR_ORCHESTRATION, HUB_SELF_MERGE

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


TRANSIENT = frozenset(
    {
        *("throttled", RATE_LIMITED, "timeout", "unreachable", "unavailable"),
        *("invalid_answer", "binding_unavailable", "unverified"),
    }
)
"""The provider's failures that pass by themselves; a refusal (a repository not selected, a missing permission) does
not."""


def refusal(error: DfxAppError, *, unsent: bool = False) -> live.WriteRefused:
    """The provider's failure as a refusal of the write: GitHub's rate limit as its status, as every other answer of
    GitHub, any other failure as its code. `limited`: a rate limit holds the next writes as well. `unsent`: nothing of
    the request left the hub (`DfxAppError.unsent`; the argument for a failure before the client existed) and the
    failure passes by itself, so the write may be planned again (`live._carried_out`). `declined`: GitHub's rate limit
    answered the request itself, so it carried out nothing (the provider tells it from a missing permission, whose `403`
    is an ordinary answer, by the headers and the text, `pulls.github_app`)."""
    nothing = (unsent or error.unsent) and error.code in TRANSIENT
    limited = error.code in ("throttled", RATE_LIMITED)
    answered = error.code == RATE_LIMITED and error.status is not None and not unsent
    code = f"github_{error.status}" if answered else _code(error.code)
    return live.WriteRefused(code, unsent=nothing, limited=limited, declined=answered and not error.unsent)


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

    def decides(self, repo: str) -> bool:
        """Whether the installation's scope decides on `repo` (`Scope.decides`, ADR-2842), from memory only; without a
        scope nothing is reached."""
        found = self._scope()
        return found is None or found.decides(repo)

    def write(self, write: live.Write) -> str | None:
        """The Ready or the draft of `write` (module docstring); `live.WriteRefused` with a code when it cannot."""
        if write.kind not in KINDS:
            raise live.WriteRefused(READY_ONLY)
        return live.GitHubWriter(_call(self._client(write, OPERATION)), {}).write(write)

    def _client(self, write: live.Write, operation: str) -> Any:
        """The provider's client of `operation` for the write's repository, once the organization and the scope allow
        the write (module docstring)."""
        if write.org is None or str(write.org).lower() != self._org:
            raise live.WriteRefused(live.ORG_REFUSED)
        scope = self._scope()
        found = None if scope is None else scope.seen()  # both questions of one answer of GitHub
        if found is not None and not found.decides(write.repo):
            raise live.WriteRefused(live.SCOPE_UNKNOWN, unsent=True)
        if found is None or not found.reaches(write.repo):
            raise live.WriteRefused(github_access.NOT_FOUND)
        provider = self._source()
        if provider is None:
            raise live.WriteRefused(_code(shared.refusal()))
        try:
            return provider.role(ROLE).client(operation, write.repo, tenant=self._org)
        except DfxAppError as error:
            raise refusal(error, unsent=True) from None


def _call(client: Any) -> live.Call:
    """The one call `live.GitHubWriter` makes for a Ready or a draft, through the provider's scoped client: only the
    GraphQL request of the mutation (`not_lifecycle` for any other); a failure of the provider is its `refusal`."""

    def call(method: str, path: str, body: Mapping[str, Any] | None) -> tuple[int, Any]:
        if method != "POST" or path != "/graphql" or body is None:
            raise live.WriteRefused("not_lifecycle")
        try:
            answer = client.graphql(str(body.get("query")), body.get("variables"))
        except DfxAppError as error:
            raise refusal(error) from None
        return int(answer.status), answer.data

    return call


def wanted(switches: Any) -> bool:
    """The predicate of the hub's start (module docstring)."""
    from agent_hub.records import outside_read  # noqa: PLC0415 - the records area imports the operations

    return bool(outside_read.acting(switches) or switches.enabled(HUB_SELF_MERGE))


def register(config: Any, *, wanted: Callable[[Any], bool] | None = None) -> bool:
    """Register the writer of the installation's organization in `live.WRITER` at the hub's start while the one App of
    DFX Agent is configured (module docstring): the full writer while `hub_pr_live` is on, else the Ready-only one while
    `wanted` holds for the hub's switches; whether it did. `wanted` None is `outside_read.acting`, the hub acting
    outside the core repositories."""
    from agent_hub.records import outside_read  # noqa: PLC0415 - the records area imports the operations

    from .full_writer import FullWriter  # noqa: PLC0415 - `full_writer` imports this module

    org, switches = getattr(config, "core_repos_org", None), getattr(config, "features", None)
    holds = outside_read.acting if wanted is None else wanted
    if org is None or getattr(config, "dfx_app", None) is None or switches is None:
        return False
    full = switches.enabled(HUB_PR_LIVE) and switches.enabled(HUB_PR_ORCHESTRATION)
    if not full and not holds(switches):
        return False
    if live.WRITER[0].available():
        return False  # a writer something else put in place and that can write stays
    writer = (FullWriter if full else ReadyWriter)(str(org), lambda: github_access.scope_for(config))
    found = live.OrgWriters({UUID(str(org)): writer})
    live.WRITER[0] = found
    REGISTERED[0] = found
    return True


def unregister() -> None:
    """Remove the writers `register` put in place, at the hub's stop; a writer set since by anything else stays."""
    if REGISTERED[0] is not None and live.WRITER[0] is REGISTERED[0]:
        live.WRITER[0] = live.OrgWriters()
    REGISTERED[0] = None
