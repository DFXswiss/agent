"""The beat of the fleet's answer for the tests (`agent_hub.platform.routes._fleet_ticks`): the hub builds
`GET /v1/platform/fleet` outside the request at most once per `routes.FLEET_TICK_SECONDS` and serves the newest answer
built, so a test that changed the database waits for the next build before it reads (`built`)."""

from __future__ import annotations

import time

from agent_hub.platform import routes

WAIT_SECONDS = 30.0
"""How long `built` waits at most: a build of a test's platform takes far less than a second."""


def built(timeout: float = WAIT_SECONDS) -> None:
    """Return once every hub of this process that builds the fleet's answer finished a build that began after this
    call: a read then shows everything committed before the call. Fails when none builds, or none finishes in
    `timeout`."""
    since = time.monotonic()
    deadline = since + timeout
    while True:
        states = list(routes._FLEET.values())
        if states and all(state.kept is not None and state.kept.began > since for state in states):
            return
        assert time.monotonic() < deadline, f"no build of the fleet's answer began and finished within {timeout} s"
        time.sleep(0.01)
