"""The job `dfx_app.verify` (ADR-1759 sections 2 and 5): every 300 seconds, first 20 seconds after the hub's start.

While the process has no provider, a pass takes the hub's key of the App from the per-device secrets socket
(`shared.build`, one connection, `socket_key`) and builds the provider; a failed delivery leaves the process without a
provider, records its code (`shared.refusal`: `delivery_unavailable`, `delivery_timeout`, `delivery_invalid`,
`key_reused`) and is tried again at the next pass, so every user stays fail-closed meanwhile. With a provider, a pass
verifies the identity binding (`DfxAppProvider.verify`) in the background, so no token is ever minted on a stale binding
and no Agent API request waits for GitHub or for the socket (ADR-1191). The key is taken once per process: a new key
takes effect with the next start of the hub. Without the App's settings the job does nothing. Its lines name the App,
the installation, the key's fingerprint or a refusal's code; never a key or a token. A pass that finds a new grant of
the permission `workflows` has auto-merge decide again its refusals for the lack of it (`_granted`,
`automerge.granted`).
"""

from __future__ import annotations

import logging
from datetime import datetime, timedelta
from typing import Any

from agent_hub.dfx_app import shared
from agent_hub.dfx_app.provider import DfxAppError
from agent_hub.features import HEAD_READ_INSTALLATION
from agent_hub.jobs import Job

LOG = logging.getLogger("agent_hub.dfx_app")
INTERVAL_SECONDS = 300.0
DELAY_SECONDS = 20.0
WORKFLOWS = "workflows"
"""The permission whose new grant decides auto-merge's refusals for its lack again (`_granted`)."""
GRANTED = "write"
"""The level of `WORKFLOWS` that lets the App change a workflow file."""
_PENDING: dict[str, datetime] = {}
"""The accounts whose grant of `WORKFLOWS` is new and whose refusals were not decided again yet, with the time of the
verification that found the grant (`_granted`): kept until the run passed and no link of the account is still `merging`
with a refused request (`granted.Run.transit`), so a failed statement and a refusal the hub takes over later are decided
again at the next pass; a link still `merging` keeps it at most `PENDING_FOR` after that verification."""
PENDING_FOR = timedelta(hours=1)
"""How long after the verification that found a grant a link still `merging` on a refusal before it keeps the grant
pending (`_granted`): the hub's decision takes a refusal over within a minute (`hubdecide.TRIED_SECONDS`), so a link
`merging` for longer - its pull request closed, the workgroup switched off - ends the wait; its refusal is decided again
by the next grant or start of the hub, bounded by `MAX_REFUSALS` per head. A failed statement keeps the grant pending
without this end, since the pass that repeats it needs nothing but the database."""
_SEEN: dict[str, str | None] = {}
"""The level of `WORKFLOWS` per account at the end of this job's last pass (`_granted`): a pass compares with what the
job itself saw, so a grant another path's verification kept between two passes still counts as new."""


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
    try:
        provider.verify()
    except DfxAppError as error:
        LOG.warning("dfx_app.verify refused code=%s status=%s", error.code, error.status)
        return 0
    # the time of the verification that found a grant, taken at once: a refusal after it is no refusal before the grant
    own, verified_at = provider.granted_levels(WORKFLOWS), context.clock()
    LOG.info(
        "dfx_app.verify ok app_id=%d installation_id=%d key=%s",
        provider.identity.app_id,
        provider.status()["installation_id"],
        provider.key_fingerprint,
    )
    _further(provider)
    after, further_at = provider.granted_levels(WORKFLOWS), context.clock()
    found = {account: verified_at if own.get(account) == GRANTED else further_at for account in after}
    _head_read(context, provider)
    try:
        _granted(context, dict(_SEEN), after, found)
    except Exception:  # the verification stands; a pending grant is decided again at the next pass
        LOG.warning("dfx_app.verify workflows_granted failed pending=%d", len(_PENDING), exc_info=True)
    return 1


def _granted(
    context: Any, before: dict[str, str | None], after: dict[str, str | None], found: dict[str, datetime]
) -> None:
    """An installation whose level of `workflows` became `write` in this pass - also the first pass after a start that
    finds it, since the hub cannot tell whether it came while the hub was down -: auto-merge's refusals for the missing
    permission in its repositories that ended before the grant (`found`) are decided again, once (`automerge.granted`,
    ADR-1759 section 3), and the hub's decisions are woken (`hubdecide.again`). `found` is per account the time of the
    verification that found its grant (`verify`): the provider's own right after `DfxAppProvider.verify`, a further
    one's right after `verify_further`, so a refusal that ends later in the pass is no refusal before this grant. A pass
    that finds no new grant does nothing, so no refusal is ordered again while the permission stays missing; an account
    whose grant is gone again before its statement passed is dropped, and one whose link stays `merging` on a refusal
    longer than `PENDING_FOR` after that verification as well. From memory, no call to GitHub (KONZEPT E-93)."""
    new = [account for account, level in after.items() if level == GRANTED and before.get(account) != GRANTED]
    _SEEN.clear()
    _SEEN.update(after)
    for account in new:
        _PENDING.setdefault(account, found[account])
    for account in [account for account in _PENDING if after.get(account) != GRANTED]:
        del _PENDING[account]
    if not _PENDING:
        return
    # auto-merge's own modules; the provider's module stays light
    from agent_hub.automerge import granted, hubdecide  # noqa: PLC0415

    changed, ended, now = 0, 0, context.clock()
    try:
        for account, since in sorted(_PENDING.items()):
            run = granted.decide_again(context.pool, [account], since)
            changed += run.changed
            if run.transit and now - since < PENDING_FOR:
                continue  # a link still `merging` keeps the grant for the next pass
            if run.transit:
                ended += 1  # `merging` for longer than the hub takes to take a refusal over: its wait ends
            del _PENDING[account]
    finally:  # also when a later account failed: the links already changed are decided at once
        if ended:
            LOG.warning("dfx_app.verify workflows_granted transit_ended=%d", ended)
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
