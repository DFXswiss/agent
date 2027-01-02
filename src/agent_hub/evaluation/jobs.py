"""The jobs of the evaluation area (ADR-027 section 4 `<area>/jobs.py:JOBS`).

`evaluation.decide` keeps the stored decision of every open pull request of a core repository every
`INTERVAL_SECONDS` (`agent_hub.evaluation.decide`, KONZEPT E-93, ADR-1869 part 1), while the switch
`e93_agent_db_authority` is on; off, it reads and writes nothing. A new review record and a changed release of a pull
request or a task (ADR-1153) begin its next pass at once (wakeable, `decide.again`), a change that outdates kept facts
within `decide.SPACING_SECONDS` (`decide.outdated`), and the end of the validity of the next stored view when it comes
(`decide.run`).

`evaluation.hold` stores what holds the merge of each of them, which every page reads (`agent_hub.evaluation.hold`,
KONZEPT E-101, ADR-1869 section 7), in every state of the switches. Each change of a decision begins its next
pass, as does every other event that changes its answer; the events of `hold.SPACING_SECONDS` are one pass.
"""

from __future__ import annotations

from agent_hub.evaluation import hold
from agent_hub.evaluation.decide import INTERVAL_SECONDS, JOB, run
from agent_hub.jobs import Job

JOBS = (
    Job(JOB, INTERVAL_SECONDS, run, initial_delay_seconds=INTERVAL_SECONDS, wakeable=True),
    Job(hold.JOB, hold.INTERVAL_SECONDS, hold.run_job, wakeable=True, spacing_seconds=hold.SPACING_SECONDS),
)
