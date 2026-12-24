"""The jobs of the records area (ADR-027 section 4 `<area>/jobs.py:JOBS`).

`records.contained` counts the open to-dos of the tasks each queued repository's open release pull requests contain
every `PASS_SECONDS` (`agent_hub.records.contained`, docs/platform/pull-request-records.md, "Releases"), while the
switch `task_todos` is on; off, it reads and writes nothing.
"""

from __future__ import annotations

from agent_hub.jobs import Job
from agent_hub.records.contained import PASS_SECONDS, count

JOBS = (Job("records.contained", PASS_SECONDS, count, initial_delay_seconds=PASS_SECONDS),)
