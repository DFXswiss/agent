"""The webhooks whose list of deliveries this hub compares (ADR-2032 S1, decision O-3 of the plan).

The hub lists only the webhook of a GitHub App it holds the key of, with that App's JWT, which needs no permission (plan
section 7), and asks its redelivery, reads its address (S1c) and reads the content of a lost delivery (amendment of
2026-12-31) the same way:

- the App of the installation this hub reads with (`github_access.installation_of`, the reader App of the provisioning
  record), through `github_access.AppHookDeliveries` (counted as `github_calls.INSTALLATION`);
- the one App of DFX Agent while its provider is verified (`dfx_app.shared.current()`, `ready`), through
  `DfxAppProvider.hook_page`, `hook_redeliver`, `hook_content` and `hook_address` (counted as `github_calls.DFX_APP`),
  under the provider's rate guard.

**The kinds of a hook, in this one place.** A hook's key is `<kind>:<key>` and its kind is the key's prefix (the
tables' CHECK holds both together): `app` for the webhook of a GitHub App (`app:<App ID>`; each App has one webhook,
so two sources of one App are one hook), `owner` for the webhook of an owner on GitHub, an organization
(`owner:<login>/<hook ID>`, the login in lower case) - the kind the plan and ADR-2032 call the owner's webhook. A
source's `identity` is the bucket GitHub counts its requests against, the App's JWT (`app:<App ID>`; `redelivery`'s
bounds are per identity).

`organization_hooks` is the one place for the owners' webhooks. It holds none: their list and redelivery need the
organization permission "Webhooks" at write, the credential of an exception from E-62 and KM-36 that is not granted
(ADR-2032 decision O-3 as amended on 2026-12-23, ADR-1759 section 3); until KONZEPT E-62 names that exception the
permission is not set and nothing that needs it is built, the read of a delivery's content
(`GET /orgs/{org}/hooks/{hook_id}/deliveries/{delivery_id}`) included. The job, the tables and the route take an
`owner:` hook as they take an `app:` hook.
"""

from __future__ import annotations

import threading
from collections.abc import Callable
from typing import Any

from agent_hub import github_access
from agent_hub.deliveryledger import listing
from agent_hub.dfx_app.provider import DfxAppError, DfxAppProvider


def _provider_call[T](call: Callable[[], T]) -> T:
    """A call of the provider whose failure is a `listing.Failed` with the provider's code."""
    try:
        return call()
    except DfxAppError as failed:
        raise listing.Failed(failed.code) from None


class ProviderHook:
    """The webhook of the one App of DFX Agent through its provider (module docstring)."""

    kind = "app"

    def __init__(self, provider: DfxAppProvider) -> None:
        self._provider = provider

    @property
    def hook(self) -> str:
        return f"app:{self._provider.identity.app_id}"

    @property
    def identity(self) -> str:
        return f"app:{self._provider.identity.app_id}"

    def page(self, cursor: str | None) -> tuple[int, bytes, str | None]:
        return _provider_call(lambda: self._provider.hook_page(cursor))

    def redeliver(self, attempt_id: int) -> listing.Answered:
        return _provider_call(lambda: self._provider.hook_redeliver(attempt_id))

    def content(self, attempt_id: int) -> tuple[listing.Answered, bytes]:
        return _provider_call(lambda: self._provider.hook_content(attempt_id))

    def address(self) -> str | None:
        return _provider_call(self._provider.hook_address)

    def budget(self, now: float) -> int | None:
        return self._provider.hook_budget(now)


def webhook_address(config: Any) -> str:
    """This hub's public webhook address: its public origin and the route's path (`agent_hub.webhooks.routes.PATH`)."""
    from agent_hub.webhooks.routes import PATH  # noqa: PLC0415 - the webhook route imports the hub's configuration

    return str(config.public.origin) + PATH


class _Kept:
    """The reader App's source of this process, made once per installation (its client keeps its connections)."""

    lock = threading.Lock()
    installation: Any = None
    source: github_access.AppHookDeliveries | None = None


def _reader(installation: github_access.Installation) -> github_access.AppHookDeliveries:
    with _Kept.lock:
        if _Kept.installation != installation or _Kept.source is None:
            _Kept.installation, _Kept.source = installation, github_access.AppHookDeliveries(installation)
        return _Kept.source


def organization_hooks(config: Any) -> list[listing.Source]:
    """The owners' webhooks the hub may list (kind `owner`): none while the exception from E-62 and KM-36 is not granted
    (module docstring)."""
    del config
    return []


def expected(config: Any) -> frozenset[str]:
    """The hooks of the Apps the hub is configured for, compared now or not: the reader App whose credentials the
    configuration names (also while its installation's setting is incomplete) and DFX Agent while its provider exists
    (also while it is unverified or refused). A hook of `expected` that `of` does not name is one that dropped out."""
    found: set[str] = set()
    credentials = getattr(config, "github_app", None)
    if credentials is not None:
        found.add(f"app:{credentials.app_id}")
    from agent_hub.dfx_app import shared  # noqa: PLC0415 - the provider's holder imports the configuration

    provider = shared.current()
    if provider is not None:
        found.add(f"app:{provider.identity.app_id}")
    return frozenset(found)


def of(config: Any) -> list[listing.Source]:
    """Every webhook this hub compares now, by key (module docstring)."""
    found: dict[str, listing.Source] = {}
    installation = github_access.installation_of(config)
    if installation is not None:
        reader = _reader(installation)
        found[reader.hook] = reader
    from agent_hub.dfx_app import shared  # noqa: PLC0415 - the provider's holder imports the configuration

    provider = shared.current()
    if provider is not None and provider.ready():
        app = ProviderHook(provider)
        found.setdefault(app.hook, app)
    for hook in organization_hooks(config):
        found.setdefault(hook.hook, hook)
    return [found[key] for key in sorted(found)]
