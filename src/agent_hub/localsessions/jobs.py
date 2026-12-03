"""Jobs of the local sessions area (ADR-027 section 4): `localsessions.unreachable` fails every live local session whose
starter's agent has not called for `UNREACHABLE_SECONDS` (`agent_hub.sessions.localinput.unreachable_pass`; ADR-308,
second revision): the computer slept, lost its network or was switched off, and nobody else could tell."""

from __future__ import annotations

import logging
from typing import Any

from agent_hub.jobs import Job
from agent_hub.sessions.localinput import unreachable_pass

LOG = logging.getLogger("agent_hub.localsessions")
INTERVAL_SECONDS = 60.0


def unreachable(context: Any) -> int:
    """One pass; the number of local sessions it ended (logged when there were some)."""
    ended = unreachable_pass(context)
    if ended:
        LOG.info("localsessions.unreachable failed=%d", ended)
    return ended


JOBS = (Job("localsessions.unreachable", INTERVAL_SECONDS, unreachable, initial_delay_seconds=30.0),)
