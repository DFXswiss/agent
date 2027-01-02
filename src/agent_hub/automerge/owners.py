"""Whose finished pull requests the hub merges at once (the owner's decision of 2026-12-28, ADR-695, addendum of the
same day, which quotes it): the hub merges at once whatever meets the conditions of a merge, and the pull requests the
owner opened, or a task they started opened, without any further hold unless they said otherwise; workflows, CI rules
and the guard's configuration make no difference for what comes from them.

**Who** is a setting of the organization, never a constant (CONTRIBUTING.md, "A rule about a repository, branch or
person is a setting"): `hub.org_merge_owner`, one row per person, ended but never deleted (E-66). A row counts only
while it is not ended and its person is an admin of the organization (`hub.org_member`) at the statement that decides,
so a role that was taken counts with the next decision. The migration `20261228161500_org_merge_owner` gave every
organization that is not private the person who created it, while that person is an active admin of it.

**Whose pull request** (`CORE`, the fact `FROM_OWNER`):

- (a) A task created it: every row of the role `created` of the pull request (`hub.core_pull_task`) names a task whose
  owner is such a person, as `agent_hub.automerge.admins.CORE` asks it of an admin. A task of a member that created it
  through a shared account is a `created` row of the member's task, so it never counts. A creation counts for the pull
  request only when it is proven to be the creation of its present incarnation (`admins.creation_counts`: GitHub's ID
  and creation time of the pull request, else the hub's receive time of the end; ADR-695, addenda of 2026-12-31 and
  2027-01-02, which name the gap that stays); a row of anybody else counts against it whatever pull request it names.
- (b) No task created it: the author GitHub names (`hub.gh_pull.author_id`, the mirror of the repository's owner) is the
  account that such a person confirmed as their own (`hub.github_account.confirmed_at`, the central executor opened the
  person's own sealed record). An account the person's client only named proves nothing, and an account another person
  confirmed as well is in doubt and counts for nobody. The mirror's row counts only with the reader's creation time and
  author's login of the present pull request, and never with another ID than the reader keeps (`AUTHOR`): the author of
  an older pull request of the same number, from before the repository was replaced under the same name, says nothing
  (ADR-695, addenda of 2026-12-31 and 2027-01-02). So a pull request the owner opened from their own account on
  github.com, without a task, is theirs while a recorded push of their task published its present head (below).
- **Written by somebody else**: in both ways no row of a writing role (`WRITES`: created, adopted, pushed, rebased,
  resolved_conflicts) may name a task whose owner is not such a person. A member's or another admin's session that
  pushed to, rebased or fixed the owner's pull request makes it nobody's, so the pull request keeps today's rules
  (`admins`, protected paths); a second task of the owner does not. The hub's own acts write no row and never count.
- **The content of the present head is the owner's, proven by the hub's own record** (`HEAD_OWN`; ADR-695, addendum of
  2026-12-29): the rows above name a push or rebase only once its device found the pull request, up to two days later,
  and they never see a write that did not report its end. So in both ways the exemption holds only while every commit
  reachable from the head and not in the default branch was made by a task of such a person: the recorded push of the
  head names its boundary commits (`hub.core_head_write`, `agent_hub.automerge.heads`), each of them is itself such a
  proven head (`hub.core_head_chain`), and no task of anybody else wrote to the branch since `RESOLVE_WINDOW` before it
  was opened. The hub records its own merge of the base itself, once it proved it (`agent_hub.automerge.takenin`). The
  absence of a record of somebody else proves nothing; a commit of anybody else stops the proof wherever it sits,
  whatever the branch's heads were in between. The merge is written for exactly the head decided (`sha` of
  GitHub's merge), so a head that moves meanwhile is never merged under the proof of the one before.
- **Outside the core repositories** it never holds (`OUTSIDE`): the hub keeps no record of the heads a branch had there,
  so it cannot prove that nobody else committed below the present head.
- In doubt it is nobody's: the fact is false wherever nobody read it (`conditions.Facts.from_owner`).

**What falls away** for such a pull request (`agent_hub.automerge.conditions`): `not_admin`, `not_eligible` (the class)
and `protected_path` (the built-in list and the repository's `auto_merge.protected_paths`). Everything else stays: the
reviews as the setting of the repository asks them (`mergerules`), the checks, no conflict, no requested change, the
text, the merge method, the workgroup's criteria and switch, never `staging` or `main`, the bases the hub merges into by
itself (`base_not_allowed`: the list says where the hub merges at all; without it a stacked pull request would be merged
into its parent's branch and void the parent's review), a fork (decision D3 of ADR-695:
the light checks cannot start on a fork's branch), and every other instruction of the person: `off` on any link, a draft
hold, `waits_for`, `earlier_open`, a link's conditions and the merge freeze.

**The setting**: `answer` for `GET /v1/orgs/{org}/merge-owners` (a member of the organization) and `put` for
`PUT /v1/orgs/{org}/merge-owners` (an admin, never a session): one person on or off. An unchanged save writes nothing; a
change writes the row (the trigger keeps the old one in `hub.row_history`) and the audit row `org.merge_owner` with the
person and the values before and after, in the chain at once while the global audit lock is free, else committed to wait
for its place (`agent_hub.audit.readwait.record`).
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from typing import Any, LiteralString
from uuid import UUID

import psycopg

from agent_hub.audit import readwait
from agent_hub.audit.chain import AuditRow
from agent_hub.audit.recorder import deferred, unchanged
from agent_hub.automerge import admins, heads
from agent_hub.crypto.encoding import format_time
from agent_hub.errors import HubError

Connection = psycopg.Connection[Any]
AUDIT = "org.merge_owner"
FROM_OWNER = "from_owner"
"""The fact (`agent_hub.automerge.conditions.Facts.from_owner`)."""
OWNERS_MAX = 100
"""The most persons an organization names (`put`) and an answer lists."""
LIFTED = ("not_admin", "not_eligible", "protected_path")
"""The conditions that hold no pull request of such a person (module docstring, `conditions.CHECKS`)."""

_COUNTS: LiteralString = (
    " AND mo.ended_at IS NULL AND om.kind = 'user' AND om.role = 'admin' AND om.removed_seq IS NULL"
)
_TASK: LiteralString = (
    "EXISTS (SELECT 1 FROM hub.task tk JOIN hub.org_merge_owner mo ON mo.org_id = p.org_id"
    " AND mo.person_id = tk.owner_id JOIN hub.org_member om ON om.org_id = mo.org_id AND om.principal_id = mo.person_id"
    " WHERE tk.id = by.task_id" + _COUNTS + ")"
)
"""The task of the row `by` belongs to such a person: the task, the setting and the membership by their keys."""
AUTHOR: LiteralString = (
    "EXISTS (SELECT 1 FROM hub.core_pull ac JOIN hub.core_repo rr ON rr.id = ac.repo_id JOIN hub.gh_pull g"
    " ON g.repository_id = rr.github_id AND g.number = ac.number AND g.owner = lower(split_part(rr.full_name, '/', 1))"
    " AND g.created_at = ac.created_at AND lower(g.author_login) = lower(ac.author)"
    " AND (g.id = ac.github_id) IS NOT FALSE"
    " JOIN hub.github_account a ON a.account_id = g.author_id AND a.confirmed_at IS NOT NULL"
    " JOIN hub.org_merge_owner mo ON mo.org_id = p.org_id AND mo.person_id = a.user_id"
    " JOIN hub.org_member om ON om.org_id = mo.org_id AND om.principal_id = mo.person_id"
    " WHERE ac.repo_id = p.repo_id AND ac.number = p.number" + _COUNTS + " AND NOT EXISTS (SELECT 1"
    " FROM hub.github_account d WHERE d.account_id = a.account_id AND d.user_id <> a.user_id"
    " AND d.confirmed_at IS NOT NULL))"
)
"""The author of the present core pull request `p` (with `org_id`, `repo_id` and `number`) is the confirmed own account
of such a person and of nobody else: the reader's row of the pull request by its unique key `(repo_id, number)`, so a
caller's narrower projection of the row serves, the repository by its key, the mirror's row by its unique key
`(repository_id, number, owner)`, the accounts by `github_account_number`, the setting and the membership by their keys.

The mirror's row is the present pull request only when GitHub's creation time in it is the reader's
(`hub.core_pull.created_at`), as `admins.creation_counts` asks it, and when it names the reader's author
(`hub.core_pull.author`, case-insensitively; both keep a GitHub App's login with its suffix `[bot]`, as the webhook
payloads carry it and `graphql._login` adds it). After the repository was replaced under the same name a delivery
moves the reader's row at once, `hub.core_repo.github_id` only at the next successful read of the repository, so until
then the mirror's row under the old GitHub ID is the old pull request, whose author says nothing about the new one; an
old pull request GitHub created in the same second as the present one passes the comparison of the times, and the
comparison of the logins refuses it unless the same login opened both (follow-up of #4777, to-do 208). GitHub gives a
login that was given up to another account, so the same login is not always the same account: where the reader's row
keeps GitHub's ID of the present pull request (`hub.core_pull.github_id`), a mirror's row of another ID is refused as
well. Where the reader's row has no ID, or still the old pull request's (`admins.creation_counts` says when) while the
mirror's row is the old one too, the time and the login decide alone: the limit ADR-695 names (addendum of 2027-01-02).
Once the mirror holds the present pull request beside the old ID, the rightful author is refused as well, until an
accepted delivery or read renews or clears that ID. The mirror holds only what its projection of a delivery wrote
(`agent_hub.ghmirror.projector`): a read of the repository moves its GitHub ID but writes no mirror row, so without a
projected delivery of the present pull request the author is unknown and gives no exemption, however often the
repository is read.

The guard of open pull requests reads it as well, for whose pull requests its limit holds
(`agent_hub.openpulls.store`, "Own pull requests")."""
WRITES: LiteralString = "('created', 'adopted', 'pushed', 'rebased', 'resolved_conflicts')"
"""The roles of a task that wrote to the pull request's branch (ADR-650: `github.create_pull_request`, `github.push`,
`github.rebase`, `github.merge_base`). A row of one of them that names a task of anybody else makes the pull request
nobody's (module docstring, "Written by somebody else"). The hub's own acts for a pull request (its merge of the base,
its merge) write no row (`agent_hub.pulls.tasks`: only a device's operation and a title write one, a title's without a
role), so they never count against it."""
_BY_TASK: LiteralString = (
    "(SELECT x.task_id, bool_or(x.role = 'created') AS created_any, bool_or(x.role = 'created' AND "
    + admins.creation_counts("x")
    + ") AS created FROM hub.core_pull_task x WHERE x.repo_id = p.repo_id AND x.number = p.number AND x.role IN "
    + WRITES
    + " GROUP BY x.task_id) by"
)
"""The tasks that wrote to the core pull request `p`, once each, whether one of its rows is a creation
(`created_any`), and whether one is proven to be the creation of the present pull request (`created`,
`admins.creation_counts`): one range of `core_pull_task_pull`. Every row stays a write of its task: a row of another
incarnation of the repository under the same name, or one the hub cannot compare, still takes the pull request from
such a person when its task is anybody else's, and gives it to nobody (ADR-695, addendum of 2026-12-31)."""
_WROTE: LiteralString = "COALESCE(bool_and(" + _TASK + "), true)"
"""No task of anybody else wrote to it."""
RESOLVE_WINDOW: LiteralString = "interval '2 days'"
"""How long a device waits before it takes the pull request of another task for a push or rebase whose own task names
none (`agent_runner.contexts.involvement.RESOLVE_WINDOW`): a write from that long before the pull request was opened
may be the one its first head came from."""


def _owner_task(task: LiteralString) -> LiteralString:
    """The task `task` (an SQL expression) belongs to such a person, as `_TASK` asks it of a writing row."""
    return (
        "EXISTS (SELECT 1 FROM hub.task tk JOIN hub.org_merge_owner mo ON mo.org_id = p.org_id"
        " AND mo.person_id = tk.owner_id JOIN hub.org_member om ON om.org_id = mo.org_id"
        " AND om.principal_id = mo.person_id WHERE tk.id = " + task + _COUNTS + ")"
    )


CHAIN_MAX = 200
"""The most heads the proof of a head holds (`hub.core_head_chain`, migration `20261229120000_owner_head_writes`): a
head whose proof needs more has none; a head reached on two ways counts twice."""
HEAD_OWN: LiteralString = (
    "(SELECT NOT EXISTS (SELECT 1 FROM (SELECT DISTINCT"
    " hw.task_id FROM hub.core_head_write hw WHERE hw.repo_id = c.repo_id AND hw.branch = c.head"
    " AND hw.at >= c.created_at - "
    + RESOLVE_WINDOW
    + ") w WHERE NOT "
    + _owner_task("w.task_id")
    + ") AND COALESCE((SELECT bool_and("
    + _owner_task("h.task_id")
    + ") FROM unnest(hub.core_head_chain(c.repo_id, c.head, c.head_sha)) h (task_id)), false)"
    " FROM hub.core_pull c WHERE c.repo_id = p.repo_id AND c.number = p.number)"
)
"""The present head of the core pull request `p` (with `org_id`, `repo_id` and `number`; its row `c` by the unique key
`(repo_id, number)`, so a caller's narrower projection of the row serves) is proven to be such a person's work (module
docstring; `agent_hub.automerge.heads`): the head and each of its boundaries, recursively, have a recorded push with
boundaries, every task of those is such a person's (`hub.core_head_chain`, null on a break, so false), and no task of
anybody else wrote to its branch since `RESOLVE_WINDOW` before it was opened. Without a record of the head it is false.
The function follows heads by `core_head_write_head`, at most `CHAIN_MAX`, each distinct task asked once by the keys of
`_TASK`; the branch is one range of `core_head_write_branch`, which carries the task. The branch is asked first and the
way back only after it (`AND` ends at the first false), with the same answer, so a write of anybody else to this branch
costs no walk. A boundary another branch's push of anybody else recorded is found only by the walk, whose tasks are
asked after it: `CHAIN_MAX` bounds it there as for the owner's own heads, and every list that asks it is measured with
`unlinked.PER_PASS` walks of that length (`test_the_lists_with_several_deep_proofs_are_measured`)."""
CORE: LiteralString = (
    "((SELECT CASE WHEN COALESCE(bool_or(by.created), false) THEN bool_and("
    + _TASK
    + ") ELSE "
    + AUTHOR
    + " AND "
    + _WROTE
    + " END FROM "
    + _BY_TASK
    + ") AND "
    + HEAD_OWN
    + ")"
)
"""Whether the core pull request `p` (its row of `hub.core_pull`) is such a person's (module docstring, (a) and (b)):
every task that wrote to it is such a person's, and a task's creation is proven to be that of the present pull request
or the author is such a person's account; the range of `_BY_TASK`, then the keys above; and its present head is proven
to be such a person's (`HEAD_OWN`), probed only for a pull request the rows of `_BY_TASK` find to be such a person's
(`AND` ends at the first false)."""
ADMIN_OR_OWNER: LiteralString = (
    "(SELECT CASE WHEN COALESCE(bool_or(by.created), false) THEN bool_and("
    + admins.TASK
    + ") FILTER (WHERE by.created_any) ELSE "
    + AUTHOR
    + " AND "
    + _WROTE
    + " AND "
    + HEAD_OWN
    + " END FROM "
    + _BY_TASK
    + ")"
)
"""`admins.CORE OR CORE` in one read of the writing rows, for the statements that only choose whom the hub may merge
by itself (`hubdecide.BY_ADMIN`, `mergerules.FACT`, `reads`, `prflow.ready`): a task of such a person is always an
admin's (a row counts only while its person is an admin), so with a proven creation it is `admins.CORE` - every
creation, proven or not, names an admin's task - which a push of somebody else never changed, and without one it is
(b), where every task that wrote, a creating one too, must be such a person's. A member's pull request costs one range
of `_BY_TASK`."""
OUTSIDE: LiteralString = "false"
"""The same of a pull request outside the core repositories (`p` its row of `hub.pull_record_pull`): never (module
docstring, "Outside the core repositories"). The hub keeps no record of the heads a branch had there
(`hub.core_head_write` names only listed core repositories), so it can prove no head on top of which nobody else
committed; the names of the links and the task of the newest registered write (`p.task_id`) show who pushed last, not
who wrote what that push carried. The column stays in every statement that reads it, so a later record of those heads
changes one expression."""
NAMED_SINCE: LiteralString = (
    "EXISTS (SELECT 1 FROM hub.pr_link_pull ln JOIN hub.pr_involvement by"
    " ON by.wg_id = ln.wg_id AND by.epoch = ln.epoch AND by.tag = ln.tag"
    " JOIN hub.task tk ON tk.id = by.task_id"
    " JOIN hub.org_merge_owner mo ON mo.org_id = p.org_id AND mo.person_id = tk.owner_id"
    " WHERE ln.repo = p.repo AND ln.number = p.number AND ln.org_id = p.org_id AND by.role = 'created'"
    " AND mo.ended_at IS NULL AND mo.set_at > p.merge_built_at)"
)
"""The person of a creating task of the pull request `p` outside the core repositories (its row of
`hub.pull_record_pull`, with `merge_built_at`) was named after the row's last build: the names of its links as
`OUTSIDE` reads them, the task and the setting by their keys. A build held for a person before the naming is built
again once (`agent_hub.records.outside_merge.BUILD_DUE`); one held after it, a fork or a base outside the list, stays
with that person."""

_LIVE: LiteralString = (
    "SELECT " + CORE + " FROM hub.core_repo r JOIN hub.core_pull p ON p.repo_id = r.id AND p.number = %(number)s"
    " WHERE r.org_id = %(org)s AND r.full_name = %(repo)s AND r.unlisted_at IS NULL AND r.coordinated"
)
"""Whether the core pull request `repo` `number` of the organization `org` is such a person's now (`CORE`): the
repository by `core_repo_listed_name`, the pull request by its unique key; no row for a pull request the hub does not
keep."""
_LIVE_OUTSIDE: LiteralString = (
    "SELECT " + OUTSIDE + " FROM hub.pull_record_pull p WHERE p.org_id = %(org)s AND p.repo = %(repo)s"
    " AND p.number = %(number)s"
)
"""The same of a pull request outside the core repositories (`OUTSIDE`), by `pull_record_pull_key`."""


def holds(
    connection: Connection,
    *,
    org: UUID,
    repo: str,
    number: int,
    now: datetime,
    marked: list[UUID],
    outside: bool = False,
) -> bool:
    """Whether the pull request is such a person's at this statement (`CORE`, `OUTSIDE` outside the core repositories):
    the merge executor asks it right before it writes a merge whose assessment lifted the exemption, and at every look
    at such a merge in GitHub's merge queue (`agent_hub.merging.executor`); a pull request the hub does not keep is
    nobody's. First, in the same transaction and at the hub's time `now`, the sign of every newest kept read of the
    default branch older than `heads.MAX_AGE_S` (`heads.expire`), so the executor sees that age itself, whether the
    reader runs or not (Review 2 of #4457, point 5); the repositories it marked go into `marked`, whose stored answers
    the caller asks for after its commit (`asked.after_commit`)."""
    marked.extend(heads.expire(connection, now))
    statement = _LIVE_OUTSIDE if outside else _LIVE
    found = connection.execute(statement, {"org": org, "repo": repo, "number": number}).fetchone()
    return found is not None and found[0] is True


_LIST: LiteralString = (
    "SELECT mo.person_id, mo.ended_at IS NULL, mo.ended_at IS NULL AND COALESCE(om.kind = 'user' AND om.role = 'admin'"
    " AND om.removed_seq IS NULL, false), mo.set_by, mo.set_at, count(*) OVER ()"
    " FROM hub.org_merge_owner mo LEFT JOIN hub.org_member om ON om.org_id = mo.org_id"
    " AND om.principal_id = mo.person_id WHERE mo.org_id = %s"
    " ORDER BY mo.ended_at IS NOT NULL, mo.set_at DESC, mo.person_id LIMIT %s"
)
"""The persons of the organization, the current ones first, at most `OWNERS_MAX`: one range of the primary key, each
membership by its key."""
_LOCKED: LiteralString = (
    "SELECT ended_at IS NULL FROM hub.org_merge_owner WHERE org_id = %s AND person_id = %s FOR UPDATE"
)
"""The person's row, locked for this save: a save of the same person waits for this one's commit."""
_NEW: LiteralString = "SELECT pg_catalog.pg_advisory_xact_lock(hashtextextended(%s::text, 695))"
"""The lock of the organization's new rows, held to the commit, so two first saves of one organization meet here and the
count holds `OWNERS_MAX` (as `mergerules._NEW`)."""
_COUNT: LiteralString = "SELECT count(*) FROM hub.org_merge_owner WHERE org_id = %s"
_ADMIN: LiteralString = (
    "SELECT EXISTS (SELECT 1 FROM hub.org_member WHERE org_id = %s AND principal_id = %s AND kind = 'user'"
    " AND role = 'admin' AND removed_seq IS NULL)"
)
_FIRST: LiteralString = "INSERT INTO hub.org_merge_owner (org_id, person_id, set_by, set_at) VALUES (%s, %s, %s, %s)"
_START: LiteralString = (
    "UPDATE hub.org_merge_owner SET set_by = %s, set_at = %s, ended_at = NULL WHERE org_id = %s AND person_id = %s"
)
_END: LiteralString = (
    "UPDATE hub.org_merge_owner SET set_by = %s, set_at = %s, ended_at = %s WHERE org_id = %s AND person_id = %s"
)


@dataclass(frozen=True)
class Owner:
    """One save: the person and whether the hub merges their pull requests at once."""

    person: UUID
    merges: bool


def answer(connection: Connection, org_id: UUID, limit: int = OWNERS_MAX) -> dict[str, Any]:
    """The answer of `GET` and `PUT /v1/orgs/{org}/merge-owners`: the named persons, the current ones first, with
    whether a row counts now (`counts`: not ended and an admin of the organization), and how many there are."""
    rows = connection.execute(_LIST, (org_id, limit)).fetchall()
    return {
        "owners": [
            {
                "person_id": str(person),
                "merges": bool(merges),
                "counts": bool(counts),
                "set_by": None if set_by is None else str(set_by),
                "set_at": format_time(set_at),
            }
            for person, merges, counts, set_by, set_at, _total in rows
        ],
        "total": rows[0][5] if rows else 0,
    }


def _refused(pointer: str) -> HubError:
    return HubError("params_invalid", detail={"pointers": [pointer]})


def _write(connection: Connection, org_id: UUID, user: UUID, owner: Owner, now: datetime) -> bool | None:
    """Write the save; the value before (whether the hub merged at once), None when nothing changed."""
    key = (org_id, owner.person)
    row = connection.execute(_LOCKED, key).fetchone()
    if row is None:
        if not owner.merges:
            return None  # nobody named needs no row
        connection.execute(_NEW, (str(org_id),))
        row = connection.execute(_LOCKED, key).fetchone()  # another first save of it may have committed meanwhile
    if row is None:
        count = connection.execute(_COUNT, (org_id,)).fetchone()
        if count is not None and count[0] >= OWNERS_MAX:
            raise _refused("")
        connection.execute(_FIRST, (*key, user, now))
        return False
    before = row[0] is True
    if before == owner.merges:
        return None
    if owner.merges:
        connection.execute(_START, (user, now, *key))
    else:
        connection.execute(_END, (user, now, now, *key))
    return before


def put(connection: Connection, org_id: UUID, user: UUID, owner: Owner, *, now: datetime) -> bool:
    """`PUT /v1/orgs/{org}/merge-owners` in the caller's transaction, after the caller checked the admin right and that
    no session asks (module docstring); True when the setting changed. Only an admin of the organization is named
    (`400 params_invalid` at `/person_id` otherwise); ending a row is always possible. It waits only for another save
    of the same person or, for a new row, of another new one of the organization."""
    if owner.merges:
        admin = connection.execute(_ADMIN, (org_id, owner.person)).fetchone()
        if admin is None or admin[0] is not True:
            raise _refused("/person_id")
    before = _write(connection, org_id, user, owner, now)
    if before is None:
        unchanged()
        return False
    waiting = readwait.record(
        connection,
        AuditRow(
            at=now,
            actor_kind="user",
            actor_id=user,
            action=AUDIT,
            result="ok",
            org_id=org_id,
            target_kind="org",
            target_id=str(org_id),
            detail={"person_id": str(owner.person), "before_merges": before, "merges": owner.merges},
        ),
    )
    if waiting is not None:
        deferred()  # the row is committed with the change and waits for its place (`readwait`)
    return True
