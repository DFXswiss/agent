"""The stored answer of the fleet for the tests (`agent_hub.platform.fleet_store`): the hub builds
`GET /v1/platform/fleet` outside the request when a reader asks and serves the answer stored last, so a test that
changed the database lets a build begin and end after the change before it reads (`built`)."""

from __future__ import annotations

import time
from typing import Any

from agent_hub.platform import fleet_store

ROUTE = "/v1/platform/fleet"
WAIT_SECONDS = 30.0
"""How long `built` waits at most: a build of a test's platform takes far less than a second."""


def builds(browser: Any) -> fleet_store.Builds | None:
    """The fleet's builder of the app the platform admin's `browser` reads from, None before its first read."""
    found: fleet_store.Builds | None = getattr(browser.base.app.state, "fleet_builds", None)
    return found


def built(browser: Any, timeout: float = WAIT_SECONDS) -> None:
    """Return once the hub stored an answer whose build began after this call: a read then shows everything committed
    before the call. `browser` is a platform admin's, whose read asks for the build (its answer is not looked at: the
    first read of a database finds no answer yet). Fails when none is stored within `timeout`."""
    since = time.monotonic()
    deadline = since + timeout
    browser.get(ROUTE)
    while True:
        found = builds(browser)
        if found is not None and found.stored > since:
            return
        assert time.monotonic() < deadline, f"no build of the fleet's answer began and was stored within {timeout} s"
        time.sleep(0.01)
