"""The jobs of the evaluation area (ADR-027 section 4 `<area>/jobs.py:JOBS`).

`evaluation.decide` keeps the stored decision of every open pull request of a core repository every
`INTERVAL_SECONDS` (`agent_hub.evaluation.decide`, KONZEPT E-93, ADR-1869 part 1), while the switch
`e93_agent_db_authority` is on; off, it reads and writes nothing. A new review record (`decide.again`) and a changed
release of a pull request or a task (`agent_hub.automerge.routes`, ADR-1153) begin its next pass at once (wakeable).
"""

from __future__ import annotations

from agent_hub.evaluation.decide import INTERVAL_SECONDS, JOB, sweep
from agent_hub.jobs import Job

JOBS = (Job(JOB, INTERVAL_SECONDS, sweep, initial_delay_seconds=INTERVAL_SECONDS, wakeable=True),)
