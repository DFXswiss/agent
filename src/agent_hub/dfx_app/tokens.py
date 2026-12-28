"""The hub's merge writer's tokens from the one GitHub App of DFX Agent: `context.github_tokens` (ADR-1759 section 7).

The integration contract of the merge executor's writer (`agent_hub.merging.github_writer.AppWriter`, its
`merging.policy.TokenSource`):

- `HubTokens.token(repo, permissions, *, org) -> str`: a short-lived installation token of App 6080269 for the
  organization that asked (`org`, the merge request's organization, `merging.policy.Pinned.org`) - only when that is the
  organization the App acts for (`cross_tenant` before any request otherwise) - for exactly one repository
  (`owner/name`, any case) of the account of the installation that organization chose (ADR-1759 section 1) or of a
  further one it named (ADR-2842), only one selected for that installation, and exactly `permissions`, which must equal
  the permissions of one operation of the role `writer` of `dfx_app.json` (`merge.read`, `merge`, `merge.workflows`);
  any other set - a reader's, the approval check's, a coordination write's, a wider or a narrower one - is refused
  (`scope_refused`), never widened or narrowed, and no installation-wide token exists on this path.
- `HubTokens.ready() -> bool`: whether the provider can give tokens now, read from memory only (the provider exists,
  a verification passed and no refusal stands since); the writer's `available()` is exactly this, so the merge
  executor claims, assesses and audits nothing before the provider is ready, after a refusal or a lost binding, and
  takes up the queue again by itself once the background job `dfx_app.verify` verifies - no restart, no extra attempt.
- `HubTokens.organizations() -> frozenset[str]`: the organization the provider acts for while it is ready, else none
  (memory only); the executor claims only requests of these organizations, so a request of another organization is
  never claimed, put back or audited while this one's merges go on.
- `HubTokens.granted(repo) -> bool | None`: whether the installation of that repository grants `workflows` at write as
  the last verification named it, None while none is kept (memory only); auto-merge's key of a head that changes a
  workflow file follows a known lack of it.
- `HubTokens.drop(repo, permissions, token, *, org)`: forget that token after GitHub's `401`, only while it is still
  the kept one, so the next `token` exchanges a new one for the same scope; another organization drops nothing.
- Every refusal is the contract's own `merging.policy.TokenUnavailable` with the provider's code (`not_configured`,
  `cross_tenant`, `org_not_bound`, `installation_unbound`, `installation_ambiguous`, `identity_mismatch`,
  `installation_mismatch`, `installation_suspended`, `repo_outside_account`, `repo_outside_scope`, `forbidden`,
  `not_granted`, `permission_missing`, `scope_refused`,
  `throttled`, `rate_limited`, `unreachable`, ...), never a token or a key, so the writer turns it into its
  `WriterError("token_<code>")` and the executor records the request as unwritten.
- The writer sends its requests with its own client, so the provider's rate guard holds and observes only the mints
  of its tokens, not the writer's requests (ADR-1759 section 6).
- The token is only for the hub process's merge writer: it never reaches a log, a device, a session, a work VM or
  an answer of the Agent API, and the reader and every other role keep their scoped clients (`RoleView.client`).

`install(config, pool)` answers the `HubTokens` the hub's start puts on `HubContext.github_tokens`, before the merge
assessment is installed and before any job runs (`agent_hub.app`), without reading anything: it takes the process's
provider at each call (`shared.current`), which the job `dfx_app.verify` builds once the secrets socket handed over the
key, with the organization's binding of its database; until then every `token` is refused with the reason. Without the
settings it answers None and the writer stays fail-closed.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from typing import Any

from agent_hub.dfx_app import identity as identity_file
from agent_hub.dfx_app import shared, socket_key
from agent_hub.dfx_app.provider import DfxAppError, DfxAppProvider
from agent_hub.github_budgets import hub_meter
from agent_hub.merging.policy import TokenUnavailable

ROLE = "writer"
__all__ = ["ROLE", "HubTokens", "TokenUnavailable", "install"]


class HubTokens:
    """`context.github_tokens` (module docstring)."""

    def __init__(self, source: Callable[[], DfxAppProvider | None] = shared.current) -> None:
        self._source = source
        self._operations = {
            tuple(sorted(operation.permissions.items())): name
            for name, operation in identity_file.load().operations.items()
            if operation.role == ROLE
        }

    def __repr__(self) -> str:
        return f"HubTokens(role={ROLE!r})"

    def _provider(self) -> DfxAppProvider:
        provider = self._source()
        if provider is None:
            raise TokenUnavailable(shared.refusal())
        return provider

    @property
    def meter_identity(self) -> str | None:
        """The provider's installation as the hub's meter names it (`agent_hub.github_budgets.hub_meter`), None while
        the process has no provider."""
        provider = self._source()
        return None if provider is None else provider.meter_identity

    def _operation(self, permissions: Mapping[str, str]) -> str:
        name = self._operations.get(tuple(sorted((str(k), str(v)) for k, v in permissions.items())))
        if name is None:
            raise TokenUnavailable("scope_refused")
        return name

    def ready(self) -> bool:
        """Whether a token can be given now, from memory only (no socket, network or database read): the process has a
        provider - the job `dfx_app.verify` built it once the secrets socket handed over the key - and that provider is
        verified and not refused (`DfxAppProvider.ready`). Before the key arrives, while its delivery fails and after a
        refusal it is False; it turns True by itself when the background job builds and verifies the provider, with no
        restart, because this source takes the process's provider at each call."""
        provider = self._source()
        return provider is not None and provider.ready()

    def organizations(self) -> frozenset[str]:
        """The organizations a token can be given for now, memory only: the organization of the process's provider
        while it is ready, else none (no key yet, a failed delivery, not verified, refused)."""
        provider = self._source()
        return frozenset({provider.tenant}) if provider is not None and provider.ready() else frozenset()

    def installed(self) -> frozenset[str] | None:
        """What the installation the organization chose reaches, as GitHub reports it
        (`DfxAppProvider.installed_repositories`): the writer's side of the organization's scope (ADR-1778), read by
        the executor's job outside every request and transaction. None while the process has no provider or GitHub
        gives no answer (the scope stays unknown or keeps its last answer)."""
        provider = self._source()
        return None if provider is None else provider.installed_repositories()

    def granted(self, repo: str) -> bool | None:
        """Whether the installation of the repository grants `workflows` at write as the provider's last verification
        named it (`DfxAppProvider.granted`), memory only; None while the process has no provider or none is kept.
        Auto-merge keys a head that changes a workflow file with a known lack of it
        (`merging.policy.workflows_granted`), so a refusal for the missing permission is decided again once the
        organization grants it (ADR-1759 section 3)."""
        provider = self._source()
        permissions = None if provider is None else provider.granted(repo)
        return None if permissions is None else permissions.get("workflows") == "write"

    def reach(self) -> tuple[frozenset[str], bool] | None:
        """`installed` and, in the same answer, whether it may lack a further installation's repositories
        (`DfxAppProvider.reach`)."""
        provider = self._source()
        return None if provider is None else provider.reach()

    def token(self, repo: str, permissions: Mapping[str, str], *, org: str) -> str:
        return self.metered_token(repo, permissions, org=org)[0]

    def metered_token(self, repo: str, permissions: Mapping[str, str], *, org: str) -> tuple[str, str | None]:
        """`token` and the installation it was minted for as the hub's meter names it (ADR-2842), from the key of that
        very token: the installation that serves the repository may change before GitHub answers."""
        name = self._operation(permissions)
        provider = self._provider()
        try:
            token, key = provider.writer_token(name, repo, tenant=org)
        except DfxAppError as error:
            raise TokenUnavailable(error.code) from None
        return token, hub_meter.identity_of(key.installation_id)

    def drop(self, repo: str, permissions: Mapping[str, str], token: str, *, org: str) -> None:
        name = self._operation(permissions)
        provider = self._source()
        if provider is None:
            return
        try:
            operation, canonical = provider._scope(ROLE, name, repo, org)
        except DfxAppError:
            return
        for key in provider.kept_keys():
            if (
                key.role == ROLE
                and key.repo == canonical.lower()
                and key.permissions == tuple(sorted(operation.permissions.items()))
            ):
                provider.drop_if(key, token)


def install(config: Any, pool: Any = None) -> HubTokens | None:
    """The process's `context.github_tokens` (module docstring); None without the App's settings. It reads nothing:
    the provider comes from the job `dfx_app.verify` once the socket handed over the key, and until then every `token`
    is refused with the reason (`not_configured`, `delivery_unavailable`, ...). `pool` is the hub's pool, as the start
    passes it (`agent_hub.app`, the same call as #1759's eager form); the job's own build binds the organization with
    the job's pool, so it is not read here. As the start's step of the one App it also lets the key's socket be read
    again after a stop of an earlier start in this process (`socket_key.resume`, memory only)."""
    socket_key.resume()
    if config.dfx_app is None or config.core_repos_org is None:
        return None
    return HubTokens()
