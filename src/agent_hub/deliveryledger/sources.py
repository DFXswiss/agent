"""The webhooks whose list of deliveries this hub compares (ADR-2032 S1, decision O-3 of the plan).

The hub lists the webhook of a GitHub App it holds the key of, with that App's JWT, which needs no permission (plan
section 7), and asks its redelivery and reads its address the same way (S1c):

- the App of the installation this hub reads with (`github_access.installation_of`, the reader App of the provisioning
  record), through `github_access.AppHookDeliveries` (counted as `github_calls.INSTALLATION`);
- the one App of DFX Agent while its provider is verified (`dfx_app.shared.current()`, `ready`), through
  `DfxAppProvider.hook_page`, `hook_redeliver` and `hook_address` (counted as `github_calls.DFX_APP`), under the
  provider's rate guard.

**The kinds of a hook, in this one place.** A hook's key is `<kind>:<key>` and its kind is the key's prefix (the
tables' CHECK holds both together): `app` for the webhook of a GitHub App (`app:<App ID>`; each App has one webhook,
so two sources of one App are one hook), `owner` for the webhook of an owner on GitHub, an organization
(`owner:<login>/<hook ID>`, the login in lower case) - the kind the plan and ADR-2032 call the owner's webhook. A
source's `identity` is the bucket GitHub counts its requests against: the App's JWT (`app:<App ID>`) for an App's
webhook, the installation's token (`installation:<ID>`) for an owner's webhook, shared with every other write of that
installation (`redelivery`'s bounds are per identity).

`organization_hooks` is the one place for the owners' webhooks, behind the switch `github_owner_hook_ledger` of its own
(the owner decided O-3 yes on 2026-12-23; the switch keeps the capability apart and compared first). Their list and
redelivery need the organization permission "Webhooks" at write: the provider mints a token of exactly that permission
(`DfxAppProvider.owner_hooks`, `owner_hook_page`, `owner_hook_redeliver`, refused `permission_missing` while the
installation does not grant it). While the switch is on, `refresh` - called by the job `deliveryledger.compare` before
its passes, never by a reader - reads the webhooks of the organization the App "DFX Agent" is installed on at most once
in `OWNER_REFRESH_SECONDS` (after a failure again after `OWNER_RETRY_SECONDS`), as a request of the ledger: not while
the ledger's reading of the installation's limit is below `listing.BUDGET_FLOOR` (the webhooks read before stay), and a
rate limit answer to it holds only the ledger. It keeps the active ones that post to this hub's webhook address
(`webhook_address`), at most `MAX_OWNER_HOOKS_PER_ORG` of the organization (the provider reads one, so that is also the
cap in all), lowest hook ID first, so an organization that points more webhooks at the hub multiplies no request, row or
series: the others are logged and counted in the organization's row of `gh_owner_hooks` (`posting_here` against
`followed`), which the operator's route shows, as it shows a list cut at the provider's pages' cap. `organization_hooks`
gives one source of kind `owner` for each while the provider is verified. The job, the tables and the route take an
`owner:` hook as they take an `app:` hook. Off, none is read and none is listed.
"""

from __future__ import annotations

import logging
import threading
from collections.abc import Callable
from typing import Any

from agent_hub import github_access
from agent_hub.deliveryledger import askstore, listing
from agent_hub.dfx_app.provider import DfxAppError, DfxAppProvider
from agent_hub.features import GITHUB_OWNER_HOOK_LEDGER

LOG = logging.getLogger("agent_hub.deliveryledger")
OWNER_REFRESH_SECONDS = 3600
"""How often the owners' webhooks are read while the switch `github_owner_hook_ledger` is on (plan section 5.2: an
organization hook's `active` flag is read hourly)."""
OWNER_RETRY_SECONDS = 300
"""How soon a failed or held read of the owners' webhooks is tried again."""
MAX_OWNER_HOOKS_PER_ORG = 2
"""Owners' webhooks the ledger follows per organization at most: one is the organization's hook to the hub, a second
one covers a rotation; more multiply only requests (module docstring). The provider reads one organization, the one its
installation is on, so this is also the cap in all."""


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

    def address(self) -> str | None:
        return _provider_call(self._provider.hook_address)

    def budget(self, now: float) -> int | None:
        return self._provider.hook_budget(now)


class OwnerHook:
    """The webhook `hook_id` of the organization `login` through the provider, posting to `url` (module docstring,
    O-3)."""

    kind = "owner"

    def __init__(self, provider: DfxAppProvider, login: str, hook_id: int, url: str) -> None:
        self._provider = provider
        self._login = login
        self._hook_id = hook_id
        self._url = url

    @property
    def hook(self) -> str:
        return f"owner:{self._login}/{self._hook_id}"

    @property
    def identity(self) -> str:
        return f"installation:{self._provider.installation_id}"

    def page(self, cursor: str | None) -> tuple[int, bytes, str | None]:
        return _provider_call(lambda: self._provider.owner_hook_page(self._hook_id, cursor))

    def redeliver(self, attempt_id: int) -> listing.Answered:
        return _provider_call(lambda: self._provider.owner_hook_redeliver(self._hook_id, attempt_id))

    def address(self) -> str | None:
        return self._url  # `refresh` follows only a webhook GitHub lists posting to this hub

    def budget(self, now: float) -> int | None:
        return self._provider.hook_budget(now, owner=True)


class _Owners:
    """The owners' webhooks of this process (`refresh`): `(login, hook ID, URL)` and when to read them next."""

    lock = threading.Lock()
    hooks: tuple[tuple[str, int, str], ...] = ()
    next_at: float | None = None


def _ready() -> DfxAppProvider | None:
    from agent_hub.dfx_app import shared  # noqa: PLC0415 - the provider's holder imports the configuration

    provider = shared.current()
    return provider if provider is not None and provider.ready() else None


def webhook_address(config: Any) -> str:
    """This hub's public webhook address: its public origin and the route's path (`agent_hub.webhooks.routes.PATH`)."""
    from agent_hub.webhooks.routes import PATH  # noqa: PLC0415 - the webhook route imports the hub's configuration

    return str(config.public.origin) + PATH


def _later(now: float, seconds: int) -> None:
    with _Owners.lock:
        _Owners.next_at = now + seconds


def refresh(config: Any, now: float) -> list[askstore.OwnerHooks]:
    """Read the owners' webhooks while the switch `github_owner_hook_ledger` is on and the provider is verified, at most
    once in `OWNER_REFRESH_SECONDS`, never below the ledger's budget floor (module docstring); off, forget them. What
    the read found, for the organization's row of `gh_owner_hooks` (none when nothing was read). A failed read keeps the
    webhooks read before, records its error and is tried again after `OWNER_RETRY_SECONDS`."""
    if not config.features.enabled(GITHUB_OWNER_HOOK_LEDGER):
        with _Owners.lock:
            _Owners.hooks, _Owners.next_at = (), None
        return []
    provider = _ready()
    with _Owners.lock:
        if provider is None or (_Owners.next_at is not None and now < _Owners.next_at):
            return []
    left = provider.hook_budget(now, owner=True)
    if left is not None and left < listing.BUDGET_FLOOR:
        _later(now, OWNER_RETRY_SECONDS)
        return []
    try:
        read = provider.owner_hooks()
    except DfxAppError as failed:
        LOG.warning("deliveryledger.compare owner hooks not read (%s)", failed.code)
        _later(now, OWNER_RETRY_SECONDS)
        login = provider.account_login()
        return [] if login is None else [askstore.OwnerHooks(login.lower(), 0, 0, 0, False, failed.code)]
    address = webhook_address(config)
    org = read.login.lower()
    here = sorted({hook_id for hook_id, url in read.hooks if url == address})  # a page may repeat a hook
    followed = here[:MAX_OWNER_HOOKS_PER_ORG]
    if len(followed) < len(here):
        LOG.warning("deliveryledger.compare owner %s: %d hooks post here, %d followed", org, len(here), len(followed))
    if read.cut:
        LOG.warning("deliveryledger.compare owner %s: list of webhooks cut at %d", org, len(read.hooks))
    with _Owners.lock:
        _Owners.hooks = tuple((org, hook_id, address) for hook_id in followed)
        _Owners.next_at = now + OWNER_REFRESH_SECONDS
    return [askstore.OwnerHooks(org, len(read.hooks), len(here), len(followed), read.cut)]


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
    """The owners' webhooks the hub lists (kind `owner`): those `refresh` read while the switch
    `github_owner_hook_ledger` is on (it forgets them while it is off, before the job's passes), while the provider is
    verified; none otherwise (module docstring)."""
    del config
    provider = _ready()
    if provider is None:
        return []
    with _Owners.lock:
        hooks = _Owners.hooks
    return [OwnerHook(provider, login, hook_id, url) for login, hook_id, url in hooks]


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
    with _Owners.lock:  # read only while the switch `github_owner_hook_ledger` is on (`refresh` forgets them off)
        found |= {f"owner:{login}/{hook_id}" for login, hook_id, _url in _Owners.hooks}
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
