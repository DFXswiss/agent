"""The job `dfx_app.verify` (ADR-1759 section 2): every 300 seconds, first after 20, it builds the provider of the
hub process once (`shared.build`) and verifies the identity binding (`DfxAppProvider.verify`) in the background, so
no token is ever minted on a stale binding and no Agent API request waits for GitHub (ADR-1191). Without the App's
settings it does nothing. Its line names the App, the installation and the key's fingerprint, or the refusal's code;
never a key or a token."""

from __future__ import annotations

import logging
from typing import Any

from agent_hub.dfx_app import shared
from agent_hub.dfx_app.provider import DfxAppError
from agent_hub.jobs import Job

LOG = logging.getLogger("agent_hub.dfx_app")
INTERVAL_SECONDS = 300.0
DELAY_SECONDS = 20.0


def verify(context: Any) -> int:
    """One verification; 1 when it passed, 0 without settings or on a refusal."""
    provider = shared.current()
    if provider is None:
        provider = shared.build(context.config, context.pool)
        if provider is None:
            return 0
        shared.configure(provider)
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
    return 1


JOBS = (Job("dfx_app.verify", INTERVAL_SECONDS, verify, initial_delay_seconds=DELAY_SECONDS),)
