"""The jobs of auto-merge: `automerge.hub_decide` every `hubdecide.SWEEP_SECONDS`, the hub's own decision of finished
links (`agent_hub.automerge.hubdecide`, ADR-695 section 10 point 9), and at once after a write that may let a waiting
link pass (wakeable, `hubdecide.again`). It reads nothing while the hub hands no attempt to
its merge executor. `automerge.build_hours` every `buildhours.FLUSH_SECONDS` adds what the builds of the facts cost and
why they ran to `hub.core_pull_build_hour` (`agent_hub.automerge.buildhours`, ADR-2939). `automerge.merge_after` stores
by which level Review 2 follows the merge of the pull requests an event concerns, at once after it (wakeable,
`agent_hub.automerge.asked`, `agent_hub.automerge.mergestore`); its interval only repeats an ask that failed."""

from __future__ import annotations

from agent_hub.automerge import asked, buildhours, hubdecide, mergestore
from agent_hub.jobs import Job

JOBS = (
    Job(hubdecide.JOB, hubdecide.SWEEP_SECONDS, hubdecide.sweep, wakeable=True),
    Job(asked.JOB, mergestore.INTERVAL_SECONDS, mergestore.run_job, wakeable=True),
    Job(
        "automerge.build_hours",
        buildhours.FLUSH_SECONDS,
        buildhours.flush,
        initial_delay_seconds=buildhours.FLUSH_SECONDS,
    ),
)
