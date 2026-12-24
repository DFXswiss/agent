"""Jobs of the reports area (ADR-027 section 4; ADR-906 section 7, work package WM-12): `reports.project`, which
applies the audit rows to the projections the reports read (`agent_hub.reports.projection`)."""

from __future__ import annotations

from agent_hub.jobs import Job
from agent_hub.reports import projection

JOBS = (Job("reports.project", projection.CHECK_SECONDS, projection.run),)
