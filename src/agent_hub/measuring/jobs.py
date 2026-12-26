"""The job of the measuring runs (ADR-2852): `measuring.plan` plans the VMs of every started run
(`agent_hub.measuring.plan.plan_waiting`), one statement while none waits."""

from __future__ import annotations

from agent_hub.jobs import Job
from agent_hub.measuring.plan import plan_waiting

PLAN_SECONDS = 5.0

JOBS = (Job("measuring.plan", PLAN_SECONDS, plan_waiting, initial_delay_seconds=PLAN_SECONDS),)
