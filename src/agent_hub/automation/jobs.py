"""Jobs of the automation area (ADR-027 section 4; ADR-906 section 8, work package WM-14): `automation.rules`, the job
that runs the rules (`agent_hub.automation.engine`). The due days are found by the one job of WM-09 (`dates.due`),
whose events this job reads; it builds no second one."""

from __future__ import annotations

from agent_hub.automation import engine
from agent_hub.jobs import Job

JOBS = (Job("automation.rules", engine.INTERVAL_SECONDS, engine.run),)
