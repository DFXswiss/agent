"""The jobs a build of merge facts depends on, apart from every other job and request (ADR-4716).

The webhook mirror answers the reads of a build only while its projector follows the deliveries within two seconds and
the repository was reconciled at most 120 seconds ago.
`LANE_JOBS` names the jobs that keep this so, and the fold of the executors' reports, which fell behind for the same
reason.
They run in a process of their own, the mirror process (`agent_hub.mirror.server`, `python -m agent_hub.mirror.server`),
and in the hub while there is no mirror process (`agent_hub.mirror.standin`).

- `agent_hub.mirror.lane`: one thread per job, so none of them waits for another job.
- `agent_hub.mirror.duty`: which process runs each job now, by locks of the database's sessions.
- `agent_hub.mirror.link`: what the two processes tell each other.
- `agent_hub.mirror.quota`: the GitHub quota they share.
- `agent_hub.mirror.figures`: the ages an operator and the alert rules read.
"""

from __future__ import annotations

LANE_JOBS = (
    "ghmirror.project",
    "ghmirror.compare",
    "deliveryledger.compare",
    "pulls.reconcile",
    "github_budgets.fold",
)
"""The jobs with a thread and a duty of their own. The place of a name is part of its lock (`duty.key_of`): a new one
goes to the end."""
