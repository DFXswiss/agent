"""The hub's supervision of unfinished pull request work of a task (ADR-1490; feature `pull_supervision`).

A main session that ends its turn normally while a pull request the task changed for the newest instruction of a person
still lacks a clean Review 1 or Review 2 at its current head is woken once by the hub, with a text the hub writes; a
session that stops again without progress, a wake that never reached it and a third case under the same instruction
are shown to people as the attention record `blocked/pulls_unfinished` instead of what the pull request lacks.

- `facts`: what the hub holds of a task, read from its own tables only (the task, its newest main session, the newest
  input of a person, the attention record it derives, ADR-1137's pull requests with their task links and reviews).
- `rules`: the pure decision (`decide`) on those facts and the task's earlier supervision rows.
- `store`: the append-only rows of `hub.task_supervision`, the decision of one task in its own transaction (`step`) and
  the device's outcome of a wake (`delivered`).
- `texts`: the text and sender line of a wake.
- `todos`: the wakes for the open to-dos of a task whose pull requests all ended (ADR-4681), with the same rows, bound,
  notices and escalation; they follow the feature `task_todos`.
- `jobs`: the jobs `supervision.sweep` and `supervision.todos`.

The wake reaches the session as a notice of the kind `supervision` (`agent_hub.notices.supervision`, ADR-1316 P4).
"""
