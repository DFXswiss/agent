"""The E-93 evaluation job (KONZEPT E-93 point 5, ADR-027 section 4 `<area>/jobs.py:JOBS`).

`evaluation.sweep` runs the periodic full evaluation of all open pull requests of the core repositories,
one pass every `EVALUATION_INTERVAL_SECONDS` (60 s) while the switch `e93_agent_db_authority` is on.
The evaluation reads only the Agent DB; it never calls GitHub.
"""

from __future__ import annotations

from agent_hub.evaluation import EVALUATION_INTERVAL_SECONDS, evaluation_pass
from agent_hub.jobs import Job

JOBS = (Job("evaluation.sweep", EVALUATION_INTERVAL_SECONDS, evaluation_pass),)
