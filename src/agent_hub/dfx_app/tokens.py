"""The hub's merge writer's tokens from the one GitHub App of DFX Agent: `context.github_tokens` (ADR-1759 section 7).

The integration contract of the merge executor's writer (`agent_hub.merging.github_writer.AppWriter`, its
`merging.policy.TokenSource`):

- `HubTokens.token(repo, permissions) -> str`: a short-lived installation token of App 6080269 for exactly one
  repository (`owner/name`, any case) of the configured installation's account, only one selected for that
  installation, only while the organization the App acts for holds it (ADR-1759 section 1), and exactly `permissions`,
  which must
  equal the permissions of one operation of
  the role `writer` of `dfx_app.json` (`merge.read`, `merge`, `merge.workflows`); any other set - a reader's, the
  approval check's, a coordination write's, a wider or a narrower one - is refused (`scope_refused`), never widened
  or narrowed, and no installation-wide token exists on this path.
- `HubTokens.drop(repo, permissions, token)`: forget that token after GitHub's `401`, only while it is still the kept
  one, so the next `token` exchanges a new one for the same scope.
- Every refusal is the contract's own `merging.policy.TokenUnavailable` with the provider's code (`not_configured`,
  `org_not_bound`, `identity_mismatch`, `installation_mismatch`, `installation_suspended`, `repo_outside_account`,
  `repo_outside_scope`, `forbidden`, `not_granted`, `permission_missing`, `scope_refused`,
  `throttled`, `rate_limited`, `unreachable`, ...), never a token or a key, so the writer turns it into its
  `WriterError("token_<code>")` and the executor records the request as unwritten.
- The writer sends its requests with its own client, so the provider's rate guard holds and observes only the mints
  of its tokens, not the writer's requests (ADR-1759 section 6).
- The token is only for the hub process's merge writer: it never reaches a log, a device, a session, a work VM or
  an answer of the Agent API, and the reader and every other role keep their scoped clients (`RoleView.client`).

`install(config)` answers the `HubTokens` the hub's start puts on `HubContext.github_tokens`, before the merge
assessment is installed and before any job runs (`agent_hub.app`), without reading anything: it takes the process's
provider at each call (`shared.current`), which the job `dfx_app.verify` builds once the secrets socket handed over the
key, with the organization's binding of its database; until then every `token` is refused with the reason. Without the
settings it answers None and the writer stays fail-closed.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from typing import Any

from agent_hub.dfx_app import identity as identity_file
from agent_hub.dfx_app import shared
from agent_hub.dfx_app.provider import DfxAppError, DfxAppProvider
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

    def _operation(self, permissions: Mapping[str, str]) -> str:
        name = self._operations.get(tuple(sorted((str(k), str(v)) for k, v in permissions.items())))
        if name is None:
            raise TokenUnavailable("scope_refused")
        return name

    def token(self, repo: str, permissions: Mapping[str, str]) -> str:
        name = self._operation(permissions)
        provider = self._provider()
        try:
            token, _key = provider.writer_token(name, repo)
        except DfxAppError as error:
            raise TokenUnavailable(error.code) from None
        return token

    def drop(self, repo: str, permissions: Mapping[str, str], token: str) -> None:
        name = self._operation(permissions)
        provider = self._source()
        if provider is None:
            return
        try:
            operation, canonical = provider._scope(ROLE, name, repo, provider.tenant)
        except DfxAppError:
            return
        for key in provider.kept_keys():
            if (
                key.role == ROLE
                and key.repo == canonical.lower()
                and key.permissions == tuple(sorted(operation.permissions.items()))
            ):
                provider.drop_if(key, token)


def install(config: Any) -> HubTokens | None:
    """The process's `context.github_tokens` (module docstring); None without the App's settings. It reads nothing:
    the provider comes from the job `dfx_app.verify` once the socket handed over the key, and until then every `token`
    is refused with the reason (`not_configured`, `delivery_unavailable`, ...)."""
    if config.dfx_app is None or config.core_repos_org is None:
        return None
    return HubTokens()
