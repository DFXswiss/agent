"""Jobs of the device area (ADR-027 section 4).

`device.bind_context` runs once right after the process starts its jobs and binds the context whose pool the
`log.appended` subscriber reads (`agent_hub.device.signals`); later runs (hourly) only bind it again.

`device.decision_carry` runs every 30 s: the open carries of a former operator root that devices asked for in their
outbox pushes (`hub.device_decision_carry`), each written in a transaction of its own and hinted to its device
(`agent_hub.device.decisions.carry_pass`, ADR-820), outside every request.
"""

from __future__ import annotations

from typing import Any

from agent_hub.device import decisions, signals
from agent_hub.jobs import Job

BIND_INTERVAL_SECONDS = 3600.0


def bind_context(context: Any) -> None:
    """Bind the context of this process for the reconcile subscriber."""
    signals.bind(context)


JOBS = (
    Job("device.bind_context", BIND_INTERVAL_SECONDS, bind_context),
    Job("device.decision_carry", decisions.CARRY_JOB_SECONDS, decisions.carry_pass, initial_delay_seconds=25.0),
)
