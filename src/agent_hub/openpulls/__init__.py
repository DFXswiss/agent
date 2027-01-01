"""No open pull request without a working session (ADR-1517; feature `open_pull_guard`).

The hub guarantees for every open pull request of a core repository it keeps (ADR-1137) and links to a task - by the
task's own operation or by its title - that a session works on it, that the pull request waits for a person by the hub's
row of the wait (`agent_hub.personwaits`), or that the task shows a person why the hub's wakes changed nothing.

- `store`: the decision for one pull request (`step`) and the candidates of a pass (`candidates`).
- `wakes`: who has the next step of a pull request, its name, and how often one state wakes its task.
- `jobs`: the job `openpulls.step`, which decides right after an event or at a deadline, `openpulls.sweep`, the safety
  net of every minute, and `owed`, by which the job `coordinator.step` decides a pull request at once whose session is
  to be told that the hub no longer leads it.
- `noted`: what the events noted and when a pull request is due without one.
- `agent_hub.notices.pull`: the hub's notice of an order, which the device of the session hands as a prompt of the
  platform (ADR-1316 P4).
"""

SWEEP_JOB = "openpulls.sweep"
"""The name of the guard's job."""
