"""Whether a pull request comes from an admin of the organization, for the merge rules whose `pulls` is `admins`
(`agent_hub.automerge.mergerules`, ADR-1153, amendment of 2026-12-26).

- **The person** is the owner of the task that created the pull request: `hub.task.owner_id`, which every session of the
  task acts for and which never changes. The creation is the row of the role `created` that a device writes for the
  operation `github.create_pull_request` of a session, never for a pull request it only took over
  (`agent_runner.contexts.involvement`). A task that read, reviewed, pushed to, rebased or fixed the pull request says
  nothing, and neither does its title: everyone can write a prefix of somebody's task into a title.
- **The role** is the hub's verified membership (`hub.org_member`) at the time of the statement that decides, so a role
  that was given or taken counts with the next decision.
- **In doubt** it is no admin's: without a creation the hub knows - a person or a bot opened the pull request on GitHub
  - and with several creations of which one is not an admin's. The author GitHub shows says nothing to the hub: it is
  the shared account or the App, and the hub never sees which login belongs to a person (`agent_hub.github.identities`).
"""

from __future__ import annotations

from typing import LiteralString

_ADMIN: LiteralString = (
    "EXISTS (SELECT 1 FROM hub.task tk JOIN hub.org_member om ON om.principal_id = tk.owner_id"
    " WHERE tk.id = by.task_id AND om.org_id = p.org_id AND om.kind = 'user' AND om.role = 'admin'"
    " AND om.removed_seq IS NULL)"
)
CORE: LiteralString = (
    "(SELECT COALESCE(bool_and(" + _ADMIN + "), false) FROM hub.core_pull_task by"
    " WHERE by.repo_id = p.repo_id AND by.number = p.number AND by.role = 'created')"
)
"""Whether a core pull request comes from an admin (`p` its row of `hub.core_pull`): the pull request's own links by the
index `core_pull_task_pull`, then the task and the membership by their keys."""
