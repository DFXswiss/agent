"""The job of the mirror's installations (ADR-027 section 4 `<area>/jobs.py:JOBS`; ADR-2032 package S5, first part).

`ghinstall.pass` runs every `PASS_SECONDS`: while the switch `github_mirror_refs` is on it walks the stored deliveries
of the App's installations (`agent_hub.ghinstall.walk`) and, once the walk reached the newest one, compares each answer
of the installation's read not compared yet (`agent_hub.ghinstall.compare`). Off, it reads and writes nothing, the
read's answers are not kept and the textfile names none of its figures; the rows stay, and the walk goes on from its
position when the switch is on again.
"""

from __future__ import annotations

from typing import Any

from agent_hub.features import GITHUB_MIRROR_REFS
from agent_hub.ghinstall import compare, walk
from agent_hub.ghinstall.figures import FIGURES
from agent_hub.ghinstall.observed import OBSERVED
from agent_hub.jobs import Job

PASS_SECONDS = 5.0
"""A pass every five seconds: the read answers every 300 seconds, and the deliveries of these events are rare."""


def run_job(context: Any) -> None:
    """One pass (module docstring)."""
    on = context.config.features.enabled(GITHUB_MIRROR_REFS)
    OBSERVED.switch(on)
    FIGURES.switch(on)
    if not on:
        return
    if walk.drain(context):
        compare.drain(context)


JOBS = (Job("ghinstall.pass", PASS_SECONDS, run_job, initial_delay_seconds=PASS_SECONDS),)
