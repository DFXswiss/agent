"""Jobs of the consumption area (ADR-027 section 4): the cost warning per task (`agent_hub.consumption.warning`)."""

from __future__ import annotations

from agent_hub.consumption import warning
from agent_hub.jobs import Job

JOBS = (Job("consumption.cost_warning", warning.INTERVAL_SECONDS, warning.check),)
