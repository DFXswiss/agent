"""Jobs of the push area (ADR-027 section 4): bind the hub context for the push sender.

`push.bind_context` runs once right after the process starts its jobs and binds the context whose pool, clock and
public origin `agent_hub.push.sender` uses; later runs (hourly) only bind it again.
"""

from __future__ import annotations

from typing import Any

from agent_hub.jobs import Job
from agent_hub.push import sender

BIND_INTERVAL_SECONDS = 3600.0


def bind_context(context: Any) -> None:
    """Bind the context of this process for the push sender."""
    sender.bind(context)


JOBS = (Job("push.bind_context", BIND_INTERVAL_SECONDS, bind_context),)
