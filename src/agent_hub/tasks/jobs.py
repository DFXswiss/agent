"""Background jobs of the tasks area (ADR-027 section 4): `tasks.counts`, the counts of the task counters the hub keeps
as tasks change (`agent_hub.tasks.kept`, ADR-108 section 1b, inventory V67), and `tasks.repair_starts`, the start of the
tasks that repair an entry of a repository's lists (`agent_hub.tasks.repair_starts`, ADR-5456). The first pass of the
latter comes soon after a start of the hub, before `attention.recheck`: it takes over the waits a hub without
`hub.task_attention.repair_since` wrote."""

from __future__ import annotations

from agent_hub.jobs import Job
from agent_hub.tasks import kept, repair_starts

JOBS = (
    Job("tasks.counts", kept.INTERVAL_SECONDS, kept.run, initial_delay_seconds=2.0),
    Job(
        repair_starts.JOB,
        repair_starts.INTERVAL_SECONDS,
        repair_starts.run,
        initial_delay_seconds=5.0,
        wakeable=True,
    ),
)
