"""No open pull request without a working session (ADR-1517; feature `open_pull_guard`).

The owner on 2026-12-17, about open draft pull requests that stood still for hours while no open task worked on them:
"das darf nicht passieren". The hub guarantees for every open pull request of a core repository it keeps (ADR-1137)
and links to a task - by the task's own operation or by its title - that a session works on it, or that the pull
request waits for a person by the hub's row of the wait (`agent_hub.personwaits`).

- `store`: the decision for one pull request (`step`) and the candidates of a pass (`candidates`).
- `jobs`: the job `openpulls.sweep`, every minute, and at once when a task leaves the working mode `coordinator`.
- `agent_hub.notices.pull`: the hub's notice of an order, which the device of the session hands as a prompt of the
  platform (ADR-1316 P4).
"""

SWEEP_JOB = "openpulls.sweep"
"""The name of the guard's job, which the code that switches the mode `coordinator` off wakes (`agent_hub.jobs.wake`)."""
