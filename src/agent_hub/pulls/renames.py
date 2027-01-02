"""The hub follows a repository that was renamed on GitHub (ADR-1137, migration `20270101213700_repo_former_name`).

GitHub's ID of a repository stays when its name changes, and the hub keeps a repository's settings, grants, requests and
links by its name. `apply` moves them all to the new name in one transaction and keeps the old name with the ID, so a
later question by the old name finds the same repository (`agent_hub.repo_names`). Nothing is added to what a setting
or a grant allows, and nothing of it is lost.

Three ways lead there:

- **the event**: a `repository` delivery of the action `renamed` of an owner webhook (`from_delivery`, called by the
  relay before anything else reads the delivery), so the hub follows within the pass the delivery woke;
- **the comparison** (`compare`, by the job `pulls.covered_repos` every minute): the names the hub holds of each GitHub
  ID against the newest list of the installations. It repairs the renames of before this module, and a rename whose
  delivery never came; each one is logged as a defect of the event path (CONTRIBUTING.md, the hard rule of events);
- **the versioned list** (`from_list`, by the sync of the core repositories): where `core_repos.json` names a repository
  by the new name already and the hub still holds the row under the old one, the row is renamed and not listed anew.

**Another repository takes the old name.** Each repository is known by its ID. Once GitHub names the old name with
another ID (any `repository` delivery, or the comparison), the former name is marked taken: from then on it means the
other repository alone. Where the hub learns both at once, what was written under the name after it was taken stays with
it (`Moved.taken`). Where it does not know since when the name is taken (`Moved.unsure`), a grant or an order may be of
either repository: none of them moves (`Table.orders`), and the renamed repository gets its own anew.

**What keeps its name.** The covered repositories (`hub.covered_repo`): their job retires the old name and covers the
new one (ADR-4518). Rows no writer may change (`hub.merge_operation`, `hub.pull_record`), which are history. Where a row
of the new name exists already and the table allows one, that one counts and the old one keeps its name.

Every write runs under the lock of the list of the core repositories (`sync.LOCK_KEY`).
"""

from __future__ import annotations

import contextlib
import logging
from collections.abc import Collection, Iterable, Mapping
from dataclasses import dataclass, replace
from datetime import datetime, timedelta
from typing import Any, LiteralString
from uuid import UUID

from agent_hub import repo_names
from agent_hub.db.pool import transaction
from agent_hub.pulls.sync import LOCK_KEY
from agent_hub.webhooks.deliveries import MAX_BIGINT, action_of, repo_of

LOG = logging.getLogger("agent_hub.pulls")
EVENT, COMPARISON, LIST = "event", "comparison", "list"
FOUND = (
    "pulls.renames github_id=%s found by the comparison with the list of the installations:"
    " no repository delivery said it (a defect of the event path)"
)
"""The log line of a rename no delivery told."""
SETTLED = timedelta(seconds=repo_names.SETTLED_SECONDS)


@dataclass(frozen=True)
class Moved:
    """One rename of an organization's repository: GitHub's ID, both names in lower case, and since when another
    repository has the old name (None: none has)."""

    org_id: UUID
    github_id: int
    old: str
    new: str
    taken: datetime | None = None
    unsure: bool = False
    """`taken` is only when the hub learned of it: the name was taken before."""


@dataclass(frozen=True)
class Table:
    """A table that names a repository in its column `repo`, with the column of a row's time and the condition under
    which the row `o` of the new name leaves no place for the row `t` of the old one ('': none). `orders`: a row gives a
    right at the repository or orders something there, so it moves only where it is known to be of this repository."""

    name: LiteralString
    at: LiteralString
    held: LiteralString = ""
    orders: bool = False


TABLES = (
    Table("auto_merge_order", "set_at", orders=True),
    Table("merge_grant", "set_at", orders=True),
    Table("core_merge_rule", "set_at", "o.org_id = t.org_id AND o.base = t.base"),
    Table("core_branch_rule", "set_at", "o.org_id IS NOT DISTINCT FROM t.org_id"),
    Table("pr_link_pull", "named_at"),
    Table("pull_record_pull", "created_at", "o.org_id = t.org_id AND o.number = t.number"),
    Table(
        "merge_request",
        "created_at",
        "o.org_id = t.org_id AND ((o.number = t.number AND o.state IN ('queued', 'running')"
        " AND t.state IN ('queued', 'running')) OR (o.base = t.base AND o.state = 'running' AND t.state = 'running'))",
        orders=True,
    ),
    Table("ci_start", "created_at", orders=True),
    Table("base_take", "taken_at", orders=True),
    Table("ci_creation", "attempted_at"),
    Table("person_act", "created_at", orders=True),
    Table("person_pull", "asked_at", "o.org_id = t.org_id AND o.person_id = t.person_id AND o.number = t.number"),
    Table("workflow_run_request", "created_at", orders=True),
    Table("workflow_run_outside", "created_at"),
)
"""Every table with a repository's name that a later read or decision looks up; `hub.core_repo`, the overview setting,
the reach of the installation and the leads of an orchestrator have statements of their own below."""

KNOWN: LiteralString = (
    "SELECT present_name FROM hub.repo_former_name WHERE org_id = %(org)s AND full_name = %(old)s"
    " AND github_id = %(id)s"
)
KEEP: LiteralString = (
    "INSERT INTO hub.repo_former_name AS f (org_id, full_name, github_id, present_name, renamed_at, first_renamed_at,"
    " taken_at, source) VALUES (%(org)s, %(old)s, %(id)s, %(new)s, %(now)s, least(%(now)s, %(taken)s::timestamptz),"
    " %(taken)s, %(source)s)"
    " ON CONFLICT (org_id, full_name, github_id) DO UPDATE SET present_name = EXCLUDED.present_name,"
    " renamed_at = EXCLUDED.renamed_at, taken_at = EXCLUDED.taken_at, source = EXCLUDED.source"
)
"""A repository that leaves the name again keeps the time it left it first (`first_renamed_at`), which says who had the
name first (`repo_names.listed`)."""
MOVE_ON: LiteralString = (
    "UPDATE hub.repo_former_name SET present_name = %(new)s WHERE org_id = %(org)s AND github_id = %(id)s"
    " AND present_name <> %(new)s"
)
"""The older names of the repository follow its newest one."""
TAKEN: LiteralString = (
    "UPDATE hub.repo_former_name SET taken_at = %(now)s WHERE full_name = %(name)s AND github_id <> %(id)s"
    " AND taken_at IS NULL AND (%(org)s::uuid IS NULL OR org_id = %(org)s) RETURNING org_id"
)
"""Another repository has the former name now, by GitHub's ID."""
LOCK_REPOS: LiteralString = "SELECT id FROM hub.core_repo WHERE org_id = ANY(%s::uuid[]) ORDER BY id FOR NO KEY UPDATE"
"""Every repository row of the organizations, in the order of their IDs, in which every writer of several takes them
(`agent_hub.pulls.locks`, point 2): one transaction may rename several repositories, in any order."""
ROWS: LiteralString = (
    "SELECT id, full_name, github_id, listed_at, unlisted_at FROM hub.core_repo WHERE org_id = %(org)s"
    " AND full_name IN (%(old)s, %(new)s) ORDER BY listed_at, id"
)
"""The rows of both names, the one listed first before the others; locked before (`_lock`)."""
UNLIST: LiteralString = "UPDATE hub.core_repo SET unlisted_at = %(now)s WHERE id = %(row)s"
UNLIST_BRANCHES: LiteralString = (
    "UPDATE hub.core_branch SET unlisted_at = %(now)s WHERE repo_id = %(row)s AND unlisted_at IS NULL"
)
RELIST: LiteralString = "UPDATE hub.core_repo SET listed_at = %(now)s, unlisted_at = NULL WHERE id = %(row)s"
NAME: LiteralString = "UPDATE hub.core_repo SET full_name = %(new)s, github_id = %(id)s WHERE id = ANY(%(rows)s)"
OVERVIEW: LiteralString = "SELECT repos FROM hub.core_pull_overview WHERE org_id = %(org)s FOR UPDATE"
OVERVIEW_SET: LiteralString = "UPDATE hub.core_pull_overview SET repos = %(repos)s WHERE org_id = %(org)s"
REACH: LiteralString = (
    "UPDATE hub.installation_reach SET repos = coalesce((SELECT array_agg(DISTINCT n ORDER BY n)"
    " FROM unnest(array_replace(repos, %(old)s, %(new)s)) AS n), '{}'),"
    " read_only = coalesce((SELECT array_agg(DISTINCT n ORDER BY n)"
    " FROM unnest(array_replace(read_only, %(old)s, %(new)s)) AS n), '{}')"
    " WHERE org_id = %(org)s AND (%(old)s = ANY(repos) OR %(old)s = ANY(read_only))"
)
"""GitHub's last answer on the reach of the installation with the new name, until the next one names it itself. The
names the installation may only read (`read_only`) follow in the same statement, so a renamed repository keeps what the
answer said of it: one the installation may only read has no writer under its new name either."""
LEADS: LiteralString = (
    "UPDATE hub.orchestrator_lead t SET repo = %(new)s, target = %(new)s || '#' || t.number WHERE t.repo = %(old)s"
    " AND (%(taken)s::timestamptz IS NULL OR t.since < %(taken)s) AND NOT EXISTS (SELECT 1 FROM hub.orchestrator_lead o"
    " WHERE o.user_id = t.user_id AND o.target = %(new)s || '#' || t.number)"
)
"""A lead names its user and no organization; GitHub's name of a repository is the same for every one."""


def _moving(table: Table) -> LiteralString:
    """The statement that moves the rows of `table` to the new name."""
    column: LiteralString = "lower(t.repo)" if table.name == "ci_creation" else "t.repo"
    found: LiteralString = (
        "UPDATE hub." + table.name + " t SET repo = %(new)s WHERE " + column + " = %(old)s AND (t.org_id = %(org)s"
        " OR t.org_id IS NULL) AND (%(taken)s::timestamptz IS NULL OR t." + table.at + " < %(taken)s)"
    )
    if table.held:
        found += " AND NOT EXISTS (SELECT 1 FROM hub." + table.name
        found += " o WHERE o.repo = %(new)s AND " + table.held + ")"
    return found


def _lock(connection: Any, orgs: Collection[UUID]) -> None:
    """The lock of the list, then the repository rows of the organizations (`LOCK_REPOS`), as the sync of the list takes
    them; reentrant within the transaction."""
    connection.execute("SELECT pg_catalog.pg_advisory_xact_lock(%s)", (LOCK_KEY,))
    connection.execute(LOCK_REPOS, (list(orgs),))


def _rename_rows(connection: Any, asked: Mapping[str, Any]) -> bool:
    """Give the organization's rows of the core repository the new name, listed or not, so its pull requests, checks
    and rules stay with it; False where another repository's listed row holds the new name."""
    rows = connection.execute(ROWS, asked).fetchall()
    ident, old = asked["id"], asked["old"]
    mine = [row for row in rows if row[1] == old and row[2] in (None, ident)]
    there = next((row for row in rows if row[1] != old and row[4] is None), None)
    if not mine:
        return True
    if there is not None:
        if there[2] not in (None, ident):
            return False
        # a listing of the new name made before the hub knew the rename: the older row with its history takes its place
        kept = next((row for row in mine if row[4] is None or row[4] == there[3]), None)
        if kept is not None:
            connection.execute(UNLIST, {**asked, "row": there[0]})
            connection.execute(UNLIST_BRANCHES, {**asked, "row": there[0]})
            if kept[4] is not None:
                connection.execute(RELIST, {**asked, "row": kept[0]})
    connection.execute(NAME, {**asked, "rows": [row[0] for row in mine]})
    return True


def _overview(connection: Any, asked: Mapping[str, Any]) -> None:
    """The overview setting names the repository by its new name, once and at the old place."""
    row = connection.execute(OVERVIEW, asked).fetchone()
    if row is None or asked["old"] not in [name.lower() for name in row[0]]:
        return
    names: dict[str, str] = {}
    for name in row[0]:
        found = asked["new"] if name.lower() == asked["old"] else name
        names.setdefault(found.lower(), found)
    connection.execute(OVERVIEW_SET, {**asked, "repos": list(names.values())})


def apply(connection: Any, moved: Moved, now: datetime, source: str) -> bool:
    """Move everything the organization keeps of the repository to its new name in the caller's transaction; whether it
    did. Nothing is done for a rename the hub knows already, also one GitHub delivers again after a later rename, and
    while another repository's listed row holds the new name: the comparison renames that one first."""
    asked = {
        "org": moved.org_id,
        "id": moved.github_id,
        "old": moved.old,
        "new": moved.new,
        "now": now,
        "taken": moved.taken,
        "source": source,
    }
    _lock(connection, [moved.org_id])
    known = connection.execute(KNOWN, asked).fetchone()
    if moved.old == moved.new or (known is not None and known[0] != moved.old):
        return False
    if not _rename_rows(connection, asked):
        return False
    connection.execute(MOVE_ON, asked)
    connection.execute(KEEP, asked)
    connection.execute(TAKEN, {**asked, "name": moved.new})
    repo_names.load(connection)  # before the commit: a rule of the repository holds under both names all the time
    for table in TABLES:
        if not (moved.unsure and table.orders):
            connection.execute(_moving(table), asked)
    if not moved.unsure:
        connection.execute(LEADS, asked)
    _overview(connection, asked)
    if moved.taken is None:
        connection.execute(REACH, asked)
    LOG.info("pulls.renames github_id=%s source=%s", moved.github_id, source)
    return True


# ------------------------------------------------------------------------------------------------------- the event

HOLDERS: LiteralString = (
    "SELECT org_id FROM hub.core_repo WHERE full_name = %(old)s AND (github_id IS NULL OR github_id = %(id)s)"
    " UNION SELECT org_id FROM hub.covered_repo WHERE full_name = %(old)s AND (github_id IS NULL OR github_id = %(id)s)"
    " UNION SELECT r.org_id FROM hub.installation_reach r WHERE %(old)s = ANY(r.repos) AND NOT EXISTS (SELECT 1"
    " FROM hub.core_repo c WHERE c.org_id = r.org_id AND c.full_name = %(old)s AND c.github_id <> %(id)s)"
    " AND NOT EXISTS (SELECT 1 FROM hub.covered_repo c WHERE c.org_id = r.org_id AND c.full_name = %(old)s"
    " AND c.github_id <> %(id)s) ORDER BY org_id"
)
"""The organizations that hold the old name for this repository and for no other one."""
OWNER: LiteralString = "SELECT owner FROM hub.github_hook WHERE id = %s AND kind = 'owner'"


def _before(payload: Mapping[str, Any]) -> str | None:
    """The name a `renamed` delivery says the repository had, without its owner."""
    found: Any = payload
    for key in ("changes", "repository", "name", "from"):
        found = found.get(key) if isinstance(found, dict) else None
    return found.lower() if isinstance(found, str) and 0 < len(found) <= 100 and "/" not in found else None


def from_delivery(
    connection: Any, hook_id: UUID | None, payload: Mapping[str, Any], *, at: datetime, now: datetime
) -> list[UUID]:
    """What a `repository` delivery received at `at` says of a name: the organizations whose names changed, by a rename
    or because another repository took a former name. Only an owner webhook speaks for a repository, and only for one of
    its owner. In the caller's transaction."""
    repository, new = payload.get("repository"), repo_of(payload)
    ident = repository.get("id") if isinstance(repository, dict) else None
    if new is None or type(ident) is not int or not 0 < ident <= MAX_BIGINT:
        return []
    hook = connection.execute(OWNER, (hook_id,)).fetchone()
    owner = new.partition("/")[0]
    if hook is None or str(hook[0]).lower() != owner:
        return []
    action = action_of(payload)
    orgs: dict[UUID, None] = {}
    if action == "renamed" and (name := _before(payload)) is not None:
        old = f"{owner}/{name}"
        holders = [row[0] for row in connection.execute(HOLDERS, {"old": old, "id": ident}).fetchall()]
        if holders:
            _lock(connection, holders)  # of all of them at once, before the first is renamed
        for org_id in holders:
            if apply(connection, _moved(connection, Moved(org_id, ident, old, new), now), at, EVENT):
                orgs[org_id] = None
    if action != "deleted":
        taken = connection.execute(TAKEN, {"now": now, "name": new, "id": ident, "org": None}).fetchall()
        orgs.update(dict.fromkeys(row[0] for row in taken))
    return list(orgs)


def from_delivery_safely(
    connection: Any, hook_id: UUID | None, payload: Mapping[str, Any], *, at: datetime, now: datetime
) -> list[UUID]:
    """`from_delivery` in a savepoint: a failure rolls back what it wrote alone and is logged, and the comparison
    follows the rename within a minute."""
    try:
        with connection.transaction():
            return from_delivery(connection, hook_id, payload, at=at, now=now)
    except Exception as exc:
        LOG.warning("pulls.renames event=repository failed (%s)", type(exc).__name__)
        with contextlib.suppress(Exception), connection.transaction():
            repo_names.load(connection)  # what `apply` read before the failure is taken back
        return []


# -------------------------------------------------------------------------------------- the comparison and the list

HELD: LiteralString = (
    "SELECT h.full_name, h.github_id, f.present_name, f.taken_at, (SELECT max(n.renamed_at) FROM hub.repo_former_name n"
    " WHERE n.org_id = %(org)s AND n.github_id = h.github_id) FROM (SELECT full_name, github_id FROM hub.core_repo"
    " WHERE org_id = %(org)s AND full_name IS NOT NULL AND github_id IS NOT NULL UNION SELECT full_name, github_id"
    " FROM hub.covered_repo WHERE org_id = %(org)s AND github_id IS NOT NULL UNION SELECT full_name, github_id"
    " FROM hub.repo_former_name WHERE org_id = %(org)s UNION SELECT present_name, github_id"
    " FROM hub.repo_former_name WHERE org_id = %(org)s) h LEFT JOIN hub.repo_former_name f ON f.org_id = %(org)s"
    " AND f.full_name = h.full_name AND f.github_id = h.github_id ORDER BY h.full_name, h.github_id"
)
"""Every name the organization holds with GitHub's ID, and what the hub knows of it as a former name."""
NAME_TAKEN: LiteralString = (
    "SELECT name_taken_at FROM hub.covered_repo WHERE org_id = %(org)s AND full_name = %(old)s AND github_id <> %(id)s"
    " AND state <> 'retired'"
)
"""Since when another repository is known to have the old name."""


def compare(connection: Any, org_id: UUID, facts: Mapping[str, Any], now: datetime) -> bool:
    """Compare the names the organization holds with the newest list of the installations (`facts`, GitHub's facts of
    each repository by its present name) in the caller's transaction; whether a name changed. A list GitHub was asked
    for before the newest rename of a repository, or less than `SETTLED` after it, says nothing of that one. A name
    the list gives another ID is taken. A rename whose new name another row still holds waits for that one's rename.
    Two repositories that swapped their names need the deliveries, which name the steps between."""
    present = {fact.github_id: (name, fact.asked_at) for name, fact in facts.items() if fact.github_id is not None}
    changed = False
    waiting: list[Moved] = []
    for old, ident, known, taken, renamed in connection.execute(HELD, {"org": org_id}).fetchall():
        holder = facts.get(old)
        other = holder is not None and holder.github_id not in (None, ident)
        if holder is not None and other and known is not None and taken is None and _newer(holder.asked_at, renamed):
            asked = {"now": now, "name": old, "id": holder.github_id, "org": org_id}
            changed = bool(connection.execute(TAKEN, asked).rowcount) or changed
        name, asked_at = present.get(ident, (old, None))
        if name == old or known not in (None, old) or not _newer(asked_at, renamed):
            continue
        waiting.append(_moved(connection, Moved(org_id, ident, old, name), now, other=other))
    while waiting:
        left = [moved for moved in waiting if not _found(connection, moved, now)]
        if len(left) == len(waiting):
            break
        changed, waiting = True, left
    return changed


def _moved(connection: Any, moved: Moved, now: datetime, *, other: bool = False) -> Moved:
    """The rename `moved` with the time since which another repository has the old name, as the organization knows it;
    `other`: GitHub's list says that one has it."""
    asked = {"org": moved.org_id, "old": moved.old, "id": moved.github_id}
    row = connection.execute(NAME_TAKEN, asked).fetchone()
    if row is None and not other:
        return moved
    since = None if row is None else row[0]
    return replace(moved, taken=since or now, unsure=since is None)


def _newer(asked_at: datetime | None, renamed: datetime | None) -> bool:
    """Whether a list GitHub was asked for at `asked_at` decides over a rename the hub learned at `renamed`."""
    return renamed is None or (asked_at is not None and asked_at >= renamed + SETTLED)


def _found(connection: Any, moved: Moved, now: datetime) -> bool:
    """`apply` of a rename the comparison found, logged as the defect it is."""
    done = apply(connection, moved, now, COMPARISON)
    if done:
        LOG.warning(FOUND, moved.github_id)
    return done


RELISTED: LiteralString = (
    "SELECT r.full_name, r.github_id, c.full_name FROM hub.core_repo r JOIN hub.covered_repo c ON c.org_id = r.org_id"
    " AND c.github_id = r.github_id AND c.full_name <> r.full_name AND c.state <> 'retired'"
    " WHERE r.org_id = %(org)s AND r.unlisted_at IS NULL AND c.full_name = ANY(%(names)s)"
    " AND r.full_name <> ALL(%(names)s) ORDER BY r.full_name"
)


def from_list(connection: Any, org_id: UUID | str, names: Iterable[str], now: datetime) -> bool:
    """Rename the listed rows whose repository the versioned list names by a name GitHub gives it now (`names`, in lower
    case) and no longer by the one of the row; whether there were any. In the transaction of the sync."""
    ident = UUID(str(org_id))
    rows = connection.execute(RELISTED, {"org": ident, "names": sorted(set(names))}).fetchall()
    found = [
        apply(connection, _moved(connection, Moved(ident, github_id, old, new), now), now, LIST)
        for old, github_id, new in rows
    ]
    return any(found)


FORMER_MAX = 200
"""The former names `GET /v1/me` names per organization at most, the newest first: `maxItems` of its contract."""
FORMER: LiteralString = (
    "COALESCE((SELECT jsonb_agg(jsonb_build_array(f.full_name, f.present_name, f.renamed_at, f.taken_at)"
    " ORDER BY f.renamed_at DESC, f.full_name) FROM (SELECT f.* FROM hub.repo_former_name f WHERE f.org_id = o.id"
    " AND f.full_name <> f.present_name AND (m.role = 'admin' OR EXISTS (SELECT 1 FROM hub.core_repo r"
    " WHERE r.org_id = o.id AND r.full_name = f.present_name AND r.unlisted_at IS NULL) OR EXISTS (SELECT 1"
    " FROM hub.covered_repo r WHERE r.org_id = o.id AND r.full_name = f.present_name"
    " AND r.state IN ('covered', 'archived'))) ORDER BY f.renamed_at DESC, f.full_name LIMIT 200) f), '[]'::jsonb)"
)
"""The former names of the repositories of the organization `o` for its member `m`, `FORMER_MAX` at most, for a client
that computes the sealed tag of a pull request under each of them. A repository the hub does not read is named to an
admin only, as everywhere (ADR-3765)."""
TAGS: LiteralString = (
    "SELECT epoch, tag FROM hub.pr_link_pull WHERE wg_id = %s AND repo = %s AND number = %s"
    " ORDER BY epoch, tag LIMIT 64"
)
TWICE: LiteralString = (
    "SELECT n.wg_id, array_agg(n.epoch ORDER BY n.epoch, n.tag), array_agg(n.tag ORDER BY n.epoch, n.tag)"
    " FROM hub.pr_link_pull n WHERE n.org_id = %(org)s AND n.repo IN (SELECT f.present_name"
    " FROM hub.repo_former_name f WHERE f.org_id = %(org)s AND f.full_name <> f.present_name)"
    " GROUP BY n.wg_id, n.repo, n.number HAVING count(*) > 1 ORDER BY n.wg_id, n.repo, n.number"
)


def tags(connection: Any, wg_id: UUID, pull: tuple[str, int]) -> list[tuple[int, str]]:
    """The tags the workgroup's links of a pull request have under the former names of its repository as well, as the
    devices named them in the clear; none, and no statement, for a repository that was never renamed."""
    name = repo_names.present(pull[0])
    if not repo_names.renamed(name):
        return []
    return [(int(epoch), str(tag)) for epoch, tag in connection.execute(TAGS, (wg_id, name, pull[1])).fetchall()]


def mark(context: Any, org_id: UUID) -> None:
    """Mark the links of one pull request that were made under the old and the new name of its repository as the same
    (`agent_hub.contexts.same`), so it counts once; each pull request in a transaction of its own."""
    from agent_hub.contexts import same  # noqa: PLC0415 - the contexts area imports the pulls area

    with context.pool.connection() as connection:
        found = connection.execute(TWICE, {"org": org_id}).fetchall()
    for wg_id, epochs, names in found:
        with transaction(context.pool) as connection:
            changes = same.record(connection, wg_id, list(zip(epochs, names, strict=True)))
            same.audit(connection, wg_id, same.Actor("hub", None, org_id), changes, now=context.clock())


def after(context: Any, orgs: Collection[UUID]) -> None:
    """After the commit of a change of names: this process reads them anew, and what the pages and the links show of
    the organizations is worked out again at once, with the frame their browsers read by."""
    from agent_hub.automerge import asked  # noqa: PLC0415 - auto-merge imports the pulls area
    from agent_hub.contexts import linkstates  # noqa: PLC0415 - the contexts area imports the pulls area
    from agent_hub.records import outside_hold  # noqa: PLC0415 - as the contexts area

    if not orgs:
        return
    with context.pool.connection() as connection:
        repo_names.load(connection)
    for org_id in orgs:
        mark(context, org_id)
        asked.org(org_id, tell=True)
    outside_hold.wake()
    linkstates.wake()
