"""Background jobs of the costs area (ADR-027 section 4): `costs.days`, the fold of new differences, the backfill, the
check and the repair of the computed costs kept per UTC day (`agent_hub.costs.kept`, ADR-1010 section 4a), and
`costs.openers`, the opener of the tasks stored without one (`agent_hub.costs.openers`, ADR-1010 section 3)."""

from __future__ import annotations

from agent_hub.costs import kept, openers
from agent_hub.jobs import Job

JOBS = (
    Job("costs.days", kept.INTERVAL_SECONDS, kept.run, initial_delay_seconds=5.0),
    Job("costs.openers", openers.INTERVAL_SECONDS, openers.run, initial_delay_seconds=10.0),
)
