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
from agent_hub.jobs import Job

LOG = logging.getLogger("agent_hub.dfx_app")
INTERVAL_SECONDS = 300.0
DELAY_SECONDS = 20.0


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
    LOG.info(
        "dfx_app.verify ok app_id=%d installation_id=%d key=%s",
        provider.identity.app_id,
        provider.status()["installation_id"],
        provider.key_fingerprint,
    )
    return 1


JOBS = (Job("dfx_app.verify", INTERVAL_SECONDS, verify, initial_delay_seconds=DELAY_SECONDS),)
