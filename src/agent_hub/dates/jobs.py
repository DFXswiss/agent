"""Jobs of the dates area (ADR-027 section 4; ADR-906 section 9, work package WM-09): `dates.due`, the one job that
finds the tasks whose due day is reached (`agent_hub.dates.due`)."""

from __future__ import annotations

from agent_hub.dates import due
from agent_hub.jobs import Job

JOBS = (Job("dates.due", due.INTERVAL_SECONDS, due.run),)
