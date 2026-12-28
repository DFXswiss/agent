"""The job `dfx_app.verify` (ADR-1759 sections 2 and 5): every 300 seconds, first 20 seconds after the hub's start.

While the process has no provider, a pass takes the hub's key of the App from the per-device secrets socket
(`shared.build`, one connection, `socket_key`) and builds the provider; a failed delivery leaves the process without a
provider, records its code (`shared.refusal`: `delivery_unavailable`, `delivery_timeout`, `delivery_invalid`,
`key_reused`) and is tried again at the next pass, so every user stays fail-closed meanwhile. With a provider, a pass
verifies the identity binding (`DfxAppProvider.verify`) in the background, so no token is ever minted on a stale binding
and no Agent API request waits for GitHub or for the socket (ADR-1191). The key is taken once per process: a new key
takes effect with the next start of the hub. Without the App's settings the job does nothing. Its lines name the App,
the installation, the key's fingerprint or a refusal's code; never a key or a token.
"""

from __future__ import annotations

import logging
from typing import Any

from agent_hub.dfx_app import shared
from agent_hub.dfx_app.provider import DfxAppError
from agent_hub.features import HEAD_READ_INSTALLATION
from agent_hub.jobs import Job

LOG = logging.getLogger("agent_hub.dfx_app")
INTERVAL_SECONDS = 300.0
DELAY_SECONDS = 20.0
WORKFLOWS = "workflows"
"""The permission whose change of grant wakes auto-merge's decisions (`_granted`)."""


def verify(context: Any) -> int:
    """One pass (module docstring); 1 when the provider exists and its verification passed, else 0."""
    provider = shared.current()
    if provider is None:
        try:
            provider = shared.build(context.config, context.pool)
        except DfxAppError as error:
            shared.configure(None, error.code)
            LOG.warning("dfx_app.delivery refused code=%s", error.code)
            return 0
        if provider is None:
            return 0
        shared.configure(provider)
        LOG.info("dfx_app.delivery ok key=%s", provider.key_fingerprint)
    before = provider.granted_levels(WORKFLOWS)
    try:
        provider.verify()
    except DfxAppError as error:
        LOG.warning("dfx_app.verify refused code=%s status=%s", error.code, error.status)
        return 0
    LOG.info(
        "dfx_app.verify ok app_id=%d installation_id=%d key=%s",
        provider.identity.app_id,
        provider.status()["installation_id"],
        provider.key_fingerprint,
    )
    _further(provider)
    _head_read(context, provider)
    _granted(before, provider.granted_levels(WORKFLOWS))
    return 1


def _granted(before: dict[str, str | None], after: dict[str, str | None]) -> None:
    """A grant of `workflows` an installation kept before and names otherwise now: auto-merge's links are decided again
    at once (`hubdecide.again`), so a head refused for the missing permission is ordered again with the same head and
    facts (`hubfacts.WORKFLOWS_MISSING`, ADR-1759 section 3). Memory only; an installation verified for the first time
    after a start changes nothing, since a lack not known never keyed a head."""
    if not any(account in before and before[account] != level for account, level in after.items()):
        return
    from agent_hub.automerge import hubdecide  # noqa: PLC0415 - auto-merge's sweep; the provider's module stays light

    LOG.info("dfx_app.verify workflows_changed")
    hubdecide.again(every=True)


def _further(provider: Any) -> None:
    """Verify the further installations the organization named (`DfxAppProvider.verify_further`, ADR-2842) after the
    provider's own verification passed; their result never changes it. One line per installation: its ID with the
    account's ID and the number of repositories, or with the code of its failure."""
    try:
        found = provider.verify_further()
    except DfxAppError as error:
        LOG.warning("dfx_app.further refused code=%s", error.code)
        return
    for installation_id, item in found.items():
        if isinstance(item, str):
            LOG.warning("dfx_app.further refused installation_id=%d code=%s", installation_id, item)
        else:
            LOG.info(
                "dfx_app.further ok installation_id=%d account_id=%d repositories=%d",
                installation_id,
                item.account.id,
                len(item.repos),
            )


def _head_read(context: Any, provider: Any) -> None:
    """Verify the head read installation the organization authorized (`DfxAppProvider.verify_head_read`, ADR-1778
    section 9) after the provider's own verification passed, only while the switch `head_read_installation` is on;
    its result never changes the provider's own verification. The line names the installation, the account's ID and
    the number of repositories, or the refusal's code."""
    switches = getattr(context.config, "features", None)
    if switches is None or not switches.enabled(HEAD_READ_INSTALLATION):
        return
    try:
        head = provider.verify_head_read()
    except DfxAppError as error:
        LOG.warning("dfx_app.head_read refused code=%s status=%s", error.code, error.status)
        return
    if head is not None:
        LOG.info(
            "dfx_app.head_read ok installation_id=%d account_id=%d repositories=%d",
            head.installation_id,
            head.account.id,
            len(head.repos),
        )


JOBS = (Job("dfx_app.verify", INTERVAL_SECONDS, verify, initial_delay_seconds=DELAY_SECONDS),)
