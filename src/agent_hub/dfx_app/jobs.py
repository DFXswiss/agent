"""The job `dfx_app.verify` (ADR-1759 sections 2 and 5): every 300 seconds, first 20 seconds after the hub's start.

While the process has no provider, a pass takes the hub's key of the App from the per-device secrets socket
(`shared.build`, one connection, `socket_key`) and builds the provider; a failed delivery leaves the process without a
provider, records its code (`shared.refusal`: `delivery_unavailable`, `delivery_timeout`, `delivery_invalid`,
`key_reused`) and is tried again at the next pass, so every user stays fail-closed meanwhile. With a provider, a pass
verifies the identity binding (`DfxAppProvider.verify`) in the background, so no token is ever minted on a stale binding
and no Agent API request waits for GitHub or for the socket (ADR-1191). The key is taken once per process: a new key
takes effect with the next start of the hub. Without the App's settings the job does nothing. Its lines name the App,
the installation, the key's fingerprint or a refusal's code; never a key or a token. Each pass has auto-merge decide
again its refusals for the lack of the permission `workflows` that ended before a kept verification showing the grant
(`_granted`, `automerge.granted`).
"""

from __future__ import annotations

import logging
from datetime import UTC, datetime
from typing import Any

from agent_hub.dfx_app import shared
from agent_hub.dfx_app.provider import DfxAppError, DfxAppProvider
from agent_hub.features import HEAD_READ_INSTALLATION
from agent_hub.jobs import Job

LOG = logging.getLogger("agent_hub.dfx_app")
INTERVAL_SECONDS = 300.0
DELAY_SECONDS = 20.0
WORKFLOWS = "workflows"
"""The permission whose grant decides auto-merge's refusals for its lack again (`_granted`)."""
GRANTED = "write"
"""The level of `WORKFLOWS` that lets the App change a workflow file."""


def verified(context: Any) -> DfxAppProvider | None:
    """The process's provider, built when there is none yet, after a verification that passed now, with the further
    installations; None without the App's settings and after a refusal (logged). The whole pass of the mirror process
    (`agent_hub.mirror.server`, ADR-4716), whose reads need nothing else of the job, and the first half of the hub's."""
    provider = shared.current()
    if provider is None:
        try:
            provider = shared.build(context.config, context.pool)
        except DfxAppError as error:
            shared.configure(None, error.code)
            LOG.warning("dfx_app.delivery refused code=%s", error.code)
            return None
        if provider is None:
            return None
        shared.configure(provider)
        LOG.info("dfx_app.delivery ok key=%s", provider.key_fingerprint)
    try:
        provider.verify()
    except DfxAppError as error:
        LOG.warning("dfx_app.verify refused code=%s status=%s", error.code, error.status)
        return None
    LOG.info(
        "dfx_app.verify ok app_id=%d installation_id=%d key=%s",
        provider.identity.app_id,
        provider.status()["installation_id"],
        provider.key_fingerprint,
    )
    _further(provider)
    return provider


def verify(context: Any) -> int:
    """One pass (module docstring); 1 when the provider exists and its verification passed, else 0."""
    provider = verified(context)
    if provider is None:
        return 0
    _head_read(context, provider)
    try:
        _granted(context, provider.granted_at(WORKFLOWS, GRANTED))
    except Exception:  # the verification stands; the next pass decides what this one left
        LOG.warning("dfx_app.verify workflows_granted failed", exc_info=True)
    return 1


def _granted(context: Any, grants: dict[str, float]) -> None:
    """Every account whose kept verification shows `workflows: write` (`grants`, the time of that verification): its
    auto-merge refusals for the missing permission that ended before that verification are decided again
    (`automerge.granted`, ADR-1759 section 3), and the hub's decisions are woken (`hubdecide.again`) for every state the
    run changed - also when a later statement of the run failed (`granted.Interrupted`). It compares with nothing the
    job saw before, so neither a revocation and grant between two passes, a refused token exchange between two
    verifications that both show the grant, a start of the hub nor a failed pass leaves a refusal undecided: the next
    verification that shows the grant decides it, at most once per verification (`automerge.granted`). While no
    verification shows the grant nothing runs. From memory and the database, no call to GitHub (KONZEPT E-93)."""
    if not grants:
        return
    # auto-merge's own modules; the provider's module stays light
    from agent_hub.automerge import granted, hubdecide  # noqa: PLC0415

    since = {account: datetime.fromtimestamp(at, UTC) for account, at in grants.items()}
    changed = 0
    try:
        changed = granted.decide_again(context.pool, since).changed
    except granted.Interrupted as cut:
        changed = cut.changed
        raise
    finally:  # also when a later statement failed: the states already changed are decided at once
        if changed:
            LOG.info("dfx_app.verify workflows_granted decided_again=%d", changed)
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
