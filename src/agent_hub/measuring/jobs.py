"""The jobs of the measuring runs (ADR-2852): `measuring.night` starts the runs of the night
(`agent_hub.measuring.night.start_waiting`), names the nights without one (`agent_hub.measuring.nights`) and notices a
run that stands still (`agent_hub.measuring.standstill.watch`),
`measuring.renew` starts a run of the rows that are about to be too old (`agent_hub.measuring.renewal.renew_waiting`)
and tells the admins of those nobody renews in time (`agent_hub.measuring.expiry.warn_waiting`; what an event changes
about them the admins hear at once, `agent_hub.measuring.signals`, so the job brings what the time alone changes),
`measuring.plan` plans the VMs of every started run (`agent_hub.measuring.plan.plan_waiting`), `measuring.place` places
them on devices, watches them and moves the runs on (`agent_hub.measuring.place.place_waiting`), `measuring.source`
fetches the download links of the VMs that wait for their source (`agent_hub.measuring.sources.fetch_waiting`), and
`measuring.publish` writes the pull request of a finished one (`agent_hub.measuring.publish.publish_waiting`). While no
run is under way each is a few statements over empty indexes."""

from __future__ import annotations

from typing import Any

from agent_hub.jobs import Job, next_pass
from agent_hub.measuring import expiry
from agent_hub.measuring.night import start_waiting
from agent_hub.measuring.place import place_waiting
from agent_hub.measuring.plan import plan_waiting
from agent_hub.measuring.publish import publish_waiting
from agent_hub.measuring.renewal import renew_waiting
from agent_hub.measuring.sources import fetch_waiting
from agent_hub.measuring.standstill import watch

NIGHT_SECONDS = 60.0
RENEW = "measuring.renew"
RENEW_SECONDS = expiry.EVERY.total_seconds()
"""The lead time of a renewal is hours, so a few minutes change nothing."""
PLAN_SECONDS = 5.0
PLACE_SECONDS = 5.0
SOURCE_SECONDS = 5.0
PUBLISH_SECONDS = 30.0


def night(context: Any) -> int:
    """The job `measuring.night`; the number of runs it started. It looks for a run that stands still last, and also
    after a failure of the starts, so neither takes the other away. The end of a standstill does not wait for it
    (`agent_hub.measuring.signals`); one it still finds `watch` logs as a defect of that path."""
    try:
        return start_waiting(context)
    finally:
        watch(context)


def renew(context: Any) -> int:
    """The job `measuring.renew`; the number of runs it started. It warns last, of what these starts left, and also
    after a failure of them. Its next pass comes soon when a warning is left to it (`expiry.SETTLES`)."""
    try:
        return renew_waiting(context)
    finally:
        _told, left = expiry.warn_waiting(context, passing=True)
        if left:
            next_pass(RENEW, expiry.SETTLES.total_seconds())


JOBS = (
    Job("measuring.night", NIGHT_SECONDS, night, initial_delay_seconds=NIGHT_SECONDS),
    Job(RENEW, RENEW_SECONDS, renew, initial_delay_seconds=NIGHT_SECONDS, wakeable=True),
    Job("measuring.plan", PLAN_SECONDS, plan_waiting, initial_delay_seconds=PLAN_SECONDS),
    Job("measuring.place", PLACE_SECONDS, place_waiting, initial_delay_seconds=PLACE_SECONDS),
    Job("measuring.source", SOURCE_SECONDS, fetch_waiting, initial_delay_seconds=SOURCE_SECONDS),
    Job("measuring.publish", PUBLISH_SECONDS, publish_waiting, initial_delay_seconds=PUBLISH_SECONDS),
)
