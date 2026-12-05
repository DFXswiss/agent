"""The start timeouts of the daemon (`agent_runner_device_start_timeouts_total`, alert
`agent-runner-agent-start-timeout`; HOT-42), kept on the daemon context like the other device counters (in memory, a
restart starts at 0)."""

from __future__ import annotations

from typing import Any

ATTRIBUTE = "_agent_start_timeouts"


def timeouts(context: Any) -> int:
    found = getattr(context, ATTRIBUTE, 0)
    return found if isinstance(found, int) else 0


def count(context: Any) -> None:
    setattr(context, ATTRIBUTE, timeouts(context) + 1)
