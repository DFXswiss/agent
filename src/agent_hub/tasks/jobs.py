"""Background jobs of the tasks area (ADR-027 section 4): `tasks.counts`, the counts of the task counters the hub keeps
as tasks change (`agent_hub.tasks.kept`, ADR-108 section 1b, inventory V67)."""

from __future__ import annotations

from agent_hub.jobs import Job
from agent_hub.tasks import kept

JOBS = (Job("tasks.counts", kept.INTERVAL_SECONDS, kept.run, initial_delay_seconds=2.0),)
