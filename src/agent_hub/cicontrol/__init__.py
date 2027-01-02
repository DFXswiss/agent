"""The CI controller of the hub (ADR-1316 P11a and P11b): it follows the pull requests whose checks the platform runs
itself, queues the checks of `.agent/ci.json` and writes their check runs with the App of DFX Agent (ADR-4550). The
checks run on the platform's devices (`agent_runner.ci.placed`)."""

from __future__ import annotations

PLAN_JOB = "cicontrol.plan"
"""The job an event wakes that changes which checks a head has (`agent_hub.jobs.wake`)."""
STATUSES_JOB = "cicontrol.statuses"
"""The job an event wakes that changes what a head shows on GitHub: a check began or ended."""
LINKS_JOB = "cicontrol.links"
"""The job the synchronizer wakes once it kept the merge base a check waits for (`agent_hub.pulls.mergebase`)."""
