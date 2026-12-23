"""The webhooks whose list of deliveries this hub compares (ADR-2032 S1, open decision O-3 of the plan).

Until the owner decides O-3 the hub lists only the webhook of a GitHub App it holds the key of, with that App's JWT,
which needs no permission (plan section 7, "until decided"):

- the App of the installation this hub reads with (`github_access.installation_of`, the reader App of the provisioning
  record), through `github_access.AppHookDeliveries` (counted as `github_calls.INSTALLATION`);
- the one App of DFX Agent while its provider is verified (`dfx_app.shared.current()`, `ready`), through
  `DfxAppProvider.hook_page` (counted as `github_calls.DFX_APP`), under the provider's rate guard.

**The kinds of a hook, in this one place.** A hook's key is `<kind>:<key>` and its kind is the key's prefix (the
tables' CHECK holds both together): `app` for the webhook of a GitHub App (`app:<App ID>`; each App has one webhook,
so two sources of one App are one hook), `owner` for the webhook of an owner on GitHub, an organization
(`owner:<login>/<hook ID>`, the login in lower case) - the kind the plan and ADR-2032 call the owner's webhook.

`organization_hooks` is the one place for the owners' webhooks. It holds none: their list and redelivery need the
organization permission "Webhooks" (at read and at write), which open decision O-3 asks the owner for and ADR-1759 does
not grant today. A decision "yes" adds there one source of kind `owner` per webhook, reading
`GET /orgs/{org}/hooks/{hook_id}/deliveries` with a token of that permission; the job, the tables and the route take an
`owner:` hook as they take an `app:` hook. A decision "no" leaves it empty, and the owner's webhook stays a second path
without a proof (plan section 10, O-3).
"""

from __future__ import annotations

import threading
from typing import Any

from agent_hub import github_access
from agent_hub.deliveryledger import listing
from agent_hub.dfx_app.provider import DfxAppError, DfxAppProvider


class ProviderHook:
    """The webhook of the one App of DFX Agent through its provider (module docstring)."""

    kind = "app"

    def __init__(self, provider: DfxAppProvider) -> None:
        self._provider = provider

    @property
    def hook(self) -> str:
        return f"app:{self._provider.identity.app_id}"

    def page(self, cursor: str | None) -> tuple[int, bytes, str | None]:
        try:
            return self._provider.hook_page(cursor)
        except DfxAppError as failed:
            raise listing.Failed(failed.code) from None

    def budget(self, now: float) -> int | None:
        return self._provider.hook_budget(now)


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
    """The owners' webhooks the hub may list (kind `owner`): none until open decision O-3 (module docstring)."""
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
