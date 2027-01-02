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
    """Whether the creation `row` (an SQL alias of `hub.core_pull_task` with `repo_id`, `number`, `pull_id` and `at`)
    is proven to be the creation of the present pull request of its number, so that it may count for an exemption
    (ADR-695, addendum of 2026-12-31). The hub keeps one pull request per repository name and number, so after the
    repository was replaced under the same name a creation of the old pull request, stored before or registered late
    after the replacement, would count for the new one. It never decides whether a row counts against an exemption:
    a row of anybody else always does, whatever pull request it names (`CORE`, `agent_hub.automerge.owners`).

    First the ID the reader keeps with its row (`hub.core_pull.github_id`, GitHub's ID of the present pull request,
    written with the rest of the row by every accepted delivery and read, as GitHub's answer names it, migration
    `20270101234500_merge_release_identity`): a creation that names another ID is never proven, whatever the mirror and
    the times say. An equal ID, or one missing on either side, proves nothing by itself: the rules below decide, so this
    comparison only ever takes a proof away. An equal ID is not enough, as a hub of the version before that migration
    writes a replacement over the row and leaves the ID of the old pull request in it.

    The mirror's row of the number (`hub.gh_pull`, by its unique key under the repository's GitHub ID) is compared only
    when GitHub's creation time is the reader's (`hub.core_pull.created_at`): after a replacement a delivery moves the
    reader's row at once, `hub.core_repo.github_id` only at the next successful read of the repository, so until then
    the mirror's row under the old GitHub ID is the old pull request and is not compared. The login takes no part in
    finding that row, so a mirror's row of another login still shows that the IDs differ. The creation is proven by its
    ID when its `pull_id` is the ID of that mirror's row and the row names the reader's author (`hub.core_pull.author`,
    case-insensitively, as `owners.AUTHOR` compares it). A known `pull_id` beside a found mirror's row is proven only
    so: another ID is never proven, whatever login that row names, and neither is the same ID of another login. Only
    where one of the two IDs is missing - a row of an older device or from before the ID was kept, or no mirror's row
    of that time yet - is it proven by what the hub proves itself: the hub received the end of the operation (`at`, the
    hub's receive time `hub.operation.finished_at`) no earlier than GitHub created the present pull request
    (`CREATION_SKEW` for the clocks), as no operation creates a pull request that does not exist yet, and the mirror
    holds no pull request of the row's `pull_id` that GitHub created at another time or by another login (by its
    primary key). Without the pull request's row it is not proven. Every decision reads it again, so a rightful
    creation the hub cannot compare yet counts once the mirror or the row arrives.

    One gap stays (ADR-695, addendum of 2027-01-02), only where the two IDs cannot tell the pull requests apart: the
    creation has none (an older device), the reader's row has none (nothing wrote it since that migration, or the newest
    accepted delivery or read named no usable ID), or the row still has the old pull request's (a hub of the version
    before wrote the replacement on it). A creation stored without an ID stays so; a row gets the present ID with the
    next delivery or read of the pull request this version accepts and that names a usable one: an older payload is
    skipped, and an answer without an ID leaves the row without one, or a read of the same node ID with the one it had.
    Then a creation without an ID, or of a pull request the mirror never
    held, is decided by the times, so an end the hub received late, or within `CREATION_SKEW` before GitHub created the
    replacement, is taken for the creation of the replacement; and nothing tells an old pull request the same login
    opened in the same second as the replacement from it. While the row has the old pull request's ID, the creation of
    the replacement, which names its own, is not proven either."""
    return (
        "EXISTS (SELECT 1 FROM hub.core_pull cc JOIN hub.core_repo cr ON cr.id = cc.repo_id LEFT JOIN hub.gh_pull cg"
        " ON cg.repository_id = cr.github_id AND cg.number = cc.number AND cg.owner = lower(split_part(cr.full_name,"
        " '/', 1)) AND cg.created_at = cc.created_at WHERE cc.repo_id = "
        + row
        + ".repo_id AND cc.number = "
        + row
        + ".number AND ("
        + row
        + ".pull_id = cc.github_id) IS NOT FALSE AND (("
        + row
        + ".pull_id = cg.id AND lower(cg.author_login) = lower(cc.author)) OR (("
        + row
        + ".pull_id IS NULL OR cg.id IS NULL) AND "
        + row
        + ".at >= cc.created_at - "
        + CREATION_SKEW
        + " AND NOT EXISTS (SELECT 1 FROM hub.gh_pull og WHERE og.id = "
        + row
        + ".pull_id AND og.owner = lower(split_part(cr.full_name, '/', 1)) AND (og.created_at <> cc.created_at"
        " OR lower(og.author_login) IS DISTINCT FROM lower(cc.author))))))"
    )


CORE: LiteralString = (
    "(SELECT COALESCE(bool_and(" + TASK + ") AND bool_or(" + creation_counts("by") + "), false)"
    " FROM hub.core_pull_task by WHERE by.repo_id = p.repo_id AND by.number = p.number AND by.role = 'created')"
)
"""Whether a core pull request comes from an admin (`p` its row of `hub.core_pull`): every creation of it names a
task of an admin, and at least one of them is proven to be the creation of the present pull request
(`creation_counts`). A creation of anybody else counts against it whatever pull request it names, so a row of another
incarnation of the repository under the same name can only take the exemption, never give it (ADR-695, addendum of
2026-12-31). One probe of the partial index `core_pull_task_created`, then the task, the membership and the pull
request by their keys."""
OUTSIDE: LiteralString = (
    "(SELECT COALESCE(bool_and(" + TASK + ") AND bool_or(ln.source = 'device'), false)"
    " FROM hub.pr_link_pull ln JOIN hub.pr_involvement by"
    " ON by.wg_id = ln.wg_id AND by.epoch = ln.epoch AND by.tag = ln.tag"
    " WHERE ln.repo = p.repo AND ln.number = p.number AND ln.org_id = p.org_id AND by.role = 'created')"
)
"""The same of a pull request outside the core repositories (`p` its row of `hub.pull_record_pull`), through the names
of its links (`pr_link_pull_number`) and their involvement rows (`pr_involvement_pull`); at least one of these names
must be a device's (module docstring)."""
