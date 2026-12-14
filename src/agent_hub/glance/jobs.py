"""The jobs of the glance area (ADR-027 section 4 `<area>/jobs.py:JOBS`).

`glance.stages` checks the stages of the merged core pull requests and finds their reverts every `PASS_SECONDS`
(`agent_hub.glance.check`), while the feature `task_glance` is on.
"""

from __future__ import annotations

from agent_hub.glance.check import PASS_SECONDS, check_stages
from agent_hub.jobs import Job

JOBS = (Job("glance.stages", PASS_SECONDS, check_stages, initial_delay_seconds=PASS_SECONDS),)
