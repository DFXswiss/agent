"""Jobs of the notifications area (ADR-027 section 4): bind the hub context for the notification subscribers.

`notifications.bind_context` runs once right after the process starts its jobs and binds the context whose pool the
subscribers of `agent_hub.notifications.signals` use; later runs (hourly) only bind it again. A process that runs
its jobs binds the same context already before its live service starts (`agent_hub.app`), so the signal of a device
that connects right after the start finds its subscribers at work (ADR-4581).

`notifications.wake_steps` follows the wakes of the tasks whose step ended until they are delivered or given up
(`agent_hub.notifications.steps`, ADR-4685).
"""

from __future__ import annotations

from typing import Any

from agent_hub.jobs import Job
from agent_hub.notifications import signals, steps

BIND_INTERVAL_SECONDS = 3600.0
WAKE_INTERVAL_SECONDS = 30.0


def bind_context(context: Any) -> None:
    """Bind the context of this process for the notification subscribers."""
    signals.bind(context)


JOBS = (
    Job("notifications.bind_context", BIND_INTERVAL_SECONDS, bind_context),
    Job("notifications.wake_steps", WAKE_INTERVAL_SECONDS, steps.wake_due, initial_delay_seconds=30.0),
)
