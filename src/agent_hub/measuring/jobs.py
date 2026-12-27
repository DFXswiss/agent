"""The jobs of the measuring runs (ADR-2852): `measuring.plan` plans the VMs of every started run
(`agent_hub.measuring.plan.plan_waiting`), `measuring.place` places them on devices, watches them and moves the runs on
(`agent_hub.measuring.place.place_waiting`), and `measuring.publish` writes the pull request of a finished one
(`agent_hub.measuring.publish.publish_waiting`). While no run is under way each is a few statements over empty
indexes."""

from __future__ import annotations

from agent_hub.jobs import Job
from agent_hub.measuring.place import place_waiting
from agent_hub.measuring.plan import plan_waiting
from agent_hub.measuring.publish import publish_waiting

PLAN_SECONDS = 5.0
PLACE_SECONDS = 5.0
PUBLISH_SECONDS = 30.0

JOBS = (
    Job("measuring.plan", PLAN_SECONDS, plan_waiting, initial_delay_seconds=PLAN_SECONDS),
    Job("measuring.place", PLACE_SECONDS, place_waiting, initial_delay_seconds=PLACE_SECONDS),
    Job("measuring.publish", PUBLISH_SECONDS, publish_waiting, initial_delay_seconds=PUBLISH_SECONDS),
)
