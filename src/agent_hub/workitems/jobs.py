"""Background jobs of the issue types area (ADR-027 section 4): `workitems.follow`, the sub-tasks that follow their
parent to another topic after the request (`agent_hub.workitems.follow`, inventory V39)."""

from __future__ import annotations

from agent_hub.jobs import Job
from agent_hub.workitems import follow

JOBS = (Job("workitems.follow", follow.INTERVAL_SECONDS, follow.run),)
