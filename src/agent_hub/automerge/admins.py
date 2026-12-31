"""Whose pull request the hub merges by itself (the owner's decision of 2026-12-26, ADR-695, addendum of the same day):
only that of an admin of the organization.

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
- **Outside the core repositories** the creation is known by the link's tag, and the tag's pull request by the name a
  device or a member gave it (`hub.pr_link_pull.source`). A member may name any pull request by hand
  (`agent_hub.pulls.linked`), so such a name alone proves no creation: at least one must be named by a device. A
  member's name still counts against an admin, never for one.

Such a pull request is not merged and not taken out of draft by the hub itself (`conditions.NOT_ADMIN`); an admin's
merge order (`agent_hub.automerge.orders`) or a person's own request still merges it. A merge rule whose `pulls` is
`admins` (`agent_hub.automerge.mergerules`, ADR-1153, amendment of 2026-12-26) asks the same of a pull request.
"""

from __future__ import annotations

from typing import LiteralString

FROM_ADMIN = "from_admin"
"""The fact (`agent_hub.automerge.conditions.Facts.from_admin`)."""
TASK: LiteralString = (
    "EXISTS (SELECT 1 FROM hub.task tk JOIN hub.org_member om ON om.principal_id = tk.owner_id"
    " WHERE tk.id = by.task_id AND om.org_id = p.org_id AND om.kind = 'user' AND om.role = 'admin'"
    " AND om.removed_seq IS NULL)"
)
"""The task of the row `by` belongs to an admin of the organization of `p` (`agent_hub.automerge.owners` reads it
too)."""
OWNER: LiteralString = (
    "SELECT tk.owner_id FROM hub.task tk JOIN hub.org_member om ON om.principal_id = tk.owner_id"
    " WHERE tk.id = %s AND om.org_id = %s AND om.kind = 'user' AND om.role = 'admin' AND om.removed_seq IS NULL"
)
"""The owner of a task when that person is an admin of the organization now, no row otherwise (the rule of `TASK`; both
by their keys). A session of such a task gives the review record of another task's pull request
(`agent_hub.operations.review_records`, ADR-4405)."""
CREATION_SKEW: LiteralString = "interval '60 seconds'"
"""How far the time the hub received a creation's end (`hub.core_pull_task.at`, `hub.operation.finished_at`, the hub's
clock) may lie before GitHub's creation time of the pull request (`hub.core_pull.created_at`, GitHub's clock) and still
be its creation: the clocks of the hub's processes and GitHub's differ (as `agent_hub.automerge.heads.SKEW_S`)."""


def creation_counts(row: LiteralString) -> LiteralString:
    """Whether the row `row` of `hub.core_pull_task` (an SQL alias with `role`, `repo_id`, `number`, `pull_id` and
    `at`) speaks of the present pull request of its number (ADR-695, addendum of 2026-12-31). The hub keeps one pull
    request per repository name and number, so after the repository was replaced under the same name a creation or
    adoption of the old pull request, stored before or registered late after the replacement, would count for the new
    one. A row of another role, or of a title, always counts. A creation or adoption counts when its `pull_id` is
    GitHub's ID of the pull request the hub mirrors for the number (`hub.gh_pull.id` under the repository's present
    GitHub ID, by its unique key), never when the two differ. Without one of them - a row of an older device or from
    before the ID was kept, or no mirror yet - it counts only by what the hub proves itself: the hub received the end of
    the operation (`at`, the hub's receive time `hub.operation.finished_at`) no earlier than GitHub created the present
    pull request (`hub.core_pull.created_at`, `CREATION_SKEW` for the clocks), as no operation creates or takes over a
    pull request that does not exist yet. Without the pull request's row it does not count: in doubt it is nobody's.
    Every decision reads it again, so a row the hub cannot compare yet counts once the mirror or the row arrives, and a
    rightful creation never loses the exemption for good. Two gaps stay, no worse than before: an end the hub received
    late still counts by the times for a replacement GitHub created before the report arrived; and until the next read
    of the repository moves `hub.core_repo.github_id`, the mirror's row of the old pull request matches the old ID
    (ADR-695, addendum of 2026-12-31)."""
    return (
        "(" + row + ".role IS NULL OR " + row + ".role NOT IN ('created', 'adopted') OR EXISTS (SELECT 1"
        " FROM hub.core_pull cc JOIN hub.core_repo cr ON cr.id = cc.repo_id LEFT JOIN hub.gh_pull cg"
        " ON cg.repository_id = cr.github_id AND cg.number = cc.number AND cg.owner = lower(split_part(cr.full_name,"
        " '/', 1)) WHERE cc.repo_id = " + row + ".repo_id AND cc.number = " + row + ".number AND (" + row + ".pull_id"
        " = cg.id OR (("
        + row
        + ".pull_id IS NULL OR cg.id IS NULL) AND "
        + row
        + ".at >= cc.created_at - "
        + CREATION_SKEW
        + "))))"
    )


CORE: LiteralString = (
    "(SELECT COALESCE(bool_and(" + TASK + "), false) FROM hub.core_pull_task by"
    " WHERE by.repo_id = p.repo_id AND by.number = p.number AND by.role = 'created' AND " + creation_counts("by") + ")"
)
"""Whether a core pull request comes from an admin (`p` its row of `hub.core_pull`): one probe of the partial index
`core_pull_task_created`, then the task and the membership by their keys; a creation of another incarnation of the
repository under the same name counts for nobody, apart from the gaps `creation_counts` names."""
OUTSIDE: LiteralString = (
    "(SELECT COALESCE(bool_and(" + TASK + ") AND bool_or(ln.source = 'device'), false)"
    " FROM hub.pr_link_pull ln JOIN hub.pr_involvement by"
    " ON by.wg_id = ln.wg_id AND by.epoch = ln.epoch AND by.tag = ln.tag"
    " WHERE ln.repo = p.repo AND ln.number = p.number AND ln.org_id = p.org_id AND by.role = 'created')"
)
"""The same of a pull request outside the core repositories (`p` its row of `hub.pull_record_pull`), through the names
of its links (`pr_link_pull_number`) and their involvement rows (`pr_involvement_pull`); at least one of these names
must be a device's (module docstring)."""
