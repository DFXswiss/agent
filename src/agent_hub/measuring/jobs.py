"""The jobs of the measuring runs (ADR-2852): `measuring.night` starts the runs of the night
(`agent_hub.measuring.night.start_waiting`) and names the nights without one (`agent_hub.measuring.nights`),
`measuring.renew` starts a run of the rows that are about to be too old (`agent_hub.measuring.renewal.renew_waiting`),
`measuring.plan` plans the VMs of every started run (`agent_hub.measuring.plan.plan_waiting`), `measuring.place` places
them on devices, watches them and moves the runs on (`agent_hub.measuring.place.place_waiting`), `measuring.source`
fetches the download links of the VMs that wait for their source (`agent_hub.measuring.sources.fetch_waiting`), and
`measuring.publish` writes the pull request of a finished one (`agent_hub.measuring.publish.publish_waiting`). While no
run is under way each is a few statements over empty indexes."""

from __future__ import annotations

from agent_hub.jobs import Job
from agent_hub.measuring.night import start_waiting
from agent_hub.measuring.place import place_waiting
from agent_hub.measuring.plan import plan_waiting
from agent_hub.measuring.publish import publish_waiting
from agent_hub.measuring.renewal import renew_waiting
from agent_hub.measuring.sources import fetch_waiting

NIGHT_SECONDS = 60.0
RENEW_SECONDS = 300.0
"""The lead time of a renewal is hours, so a few minutes change nothing."""
PLAN_SECONDS = 5.0
PLACE_SECONDS = 5.0
SOURCE_SECONDS = 5.0
PUBLISH_SECONDS = 30.0

JOBS = (
    Job("measuring.night", NIGHT_SECONDS, start_waiting, initial_delay_seconds=NIGHT_SECONDS),
    Job("measuring.renew", RENEW_SECONDS, renew_waiting, initial_delay_seconds=NIGHT_SECONDS),
    Job("measuring.plan", PLAN_SECONDS, plan_waiting, initial_delay_seconds=PLAN_SECONDS),
    Job("measuring.place", PLACE_SECONDS, place_waiting, initial_delay_seconds=PLACE_SECONDS),
    Job("measuring.source", SOURCE_SECONDS, fetch_waiting, initial_delay_seconds=SOURCE_SECONDS),
    Job("measuring.publish", PUBLISH_SECONDS, publish_waiting, initial_delay_seconds=PUBLISH_SECONDS),
)
