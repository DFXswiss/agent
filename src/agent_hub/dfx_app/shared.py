"""The provider of the running hub process (ADR-1759 sections 2 and 5).

`build` makes it from the hub's configuration and database: the hub's key of the App from the per-device secrets socket
(`socket_key.fetch`, `AGENT_HUB_DFX_APP_KEY_SOCKET`), the installation of `AGENT_HUB_DFX_APP_INSTALLATION_ID`, the
identity of `dfx_app.json`, the organization `AGENT_HUB_CORE_REPOS_ORG` the App acts for and that organization's own
binding of the App (`binding.org_bound`, its company record that holds the App). No repository list enters it: the
organization's installation decides which repositories the App reaches (`provider`, "Scope"). It runs only in the job
`dfx_app.verify`, never in a request or in the hub's start, because it waits for the socket. The hub's start already
refuses the reader App's settings next to the socket (`agent_hub.dfx_app.credentials`, no parallel credentials); a key
whose public key is the reader App's (`AGENT_HUB_GITHUB_APP_KEY`) is still refused here (`key_reused`) as a second
guard, so no key of the reader is ever repurposed.

`current` answers the provider the job built (None before, without the settings and while the delivery fails), `refusal`
why the last build failed, and `role` the view of one role, which a component of the hub takes for its own role only;
without a provider `role` refuses with that reason (`not_configured` before any attempt), so every user stays
fail-closed.
"""

from __future__ import annotations

import threading
from collections.abc import Callable
from pathlib import Path
from typing import Any

from cryptography.hazmat.primitives.asymmetric import rsa

from agent_hub.dfx_app import binding as org_binding
from agent_hub.dfx_app import boundary, pending, socket_key
from agent_hub.dfx_app import identity as identity_file
from agent_hub.dfx_app.provider import DfxAppCredentials, DfxAppError, DfxAppProvider, RoleView

Fetch = Callable[[Path], rsa.RSAPrivateKey]


class _Holder:
    """The provider of the process and the reason of the last failed build, behind a lock."""

    def __init__(self) -> None:
        self.lock = threading.Lock()
        self.provider: DfxAppProvider | None = None
        self.refusal: str | None = None
        self.before_use: Callable[[DfxAppProvider], None] | None = None


_HOLDER = _Holder()


def _reader_key(config: Any) -> rsa.RSAPrivateKey | None:
    reader = getattr(config, "github_app", None)
    return None if reader is None else reader.key


def build(config: Any, pool: Any, *, fetch: Fetch = socket_key.fetch, **options: Any) -> DfxAppProvider | None:
    """The provider of `config` with the organization binding of `pool`'s database (module docstring), or None without
    the App's settings; `DfxAppError` with the delivery's code when the socket does not hand over a valid key,
    `key_reused`, or `environment_refused` before any read on a hub that is not the production hub (the containment of
    ADR-1759 section 0)."""
    delivery = config.dfx_app
    if delivery is None or config.core_repos_org is None:
        return None
    if not boundary.production(config.public.origin):
        # the containment of real credentials (ADR-1759 section 0): no socket is read anywhere else
        raise DfxAppError("environment_refused")
    key = fetch(delivery.socket)
    reader = _reader_key(config)
    if reader is not None and reader.public_key().public_numbers() == key.public_key().public_numbers():
        raise DfxAppError("key_reused")
    options.setdefault("binding", org_binding.org_bound(pool))
    options.setdefault("further", org_binding.further_bound(pool))
    # read only by `DfxAppProvider.verify_head_read`, which the job calls only while `head_read_installation` is on
    options.setdefault("head_read", org_binding.head_read_bound(pool))
    options.setdefault("pending", pending.pending_of(pool))
    return DfxAppProvider(
        DfxAppCredentials(delivery.installation_id, key),
        identity_file.load(),
        tenant=config.core_repos_org,
        origin=config.public.origin,
        **options,
    )


def before_use(call: Callable[[DfxAppProvider], None] | None) -> None:
    """Run `call` with each provider before the process may use it (`configure`); None ends that. The hub and the mirror
    process give a new provider the quota the other one knows this way (`agent_hub.mirror.link`, ADR-4716)."""
    with _HOLDER.lock:
        _HOLDER.before_use = call


def configure(provider: DfxAppProvider | None, refusal: str | None = None) -> None:
    """Set the provider of the process (the job, and tests); None removes it, with the reason of a failed build."""
    with _HOLDER.lock:
        call = _HOLDER.before_use
    if provider is not None and call is not None:
        call(provider)
    with _HOLDER.lock:
        _HOLDER.provider = provider
        _HOLDER.refusal = None if provider is not None else refusal


def current() -> DfxAppProvider | None:
    with _HOLDER.lock:
        return _HOLDER.provider


def refusal() -> str:
    """Why there is no provider: the code of the last failed build, else `not_configured`."""
    with _HOLDER.lock:
        return _HOLDER.refusal or "not_configured"


def role(name: str) -> RoleView:
    """The view of role `name` of the process's provider; the reason of `refusal` without one."""
    provider = current()
    if provider is None:
        raise DfxAppError(refusal())
    return provider.role(name)
