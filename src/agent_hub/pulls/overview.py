"""The open pull request overview of an organization (ADR-1516): its setting and the counts of its page.

- `hub.core_pull_overview` holds at most one row per organization: the ordered list of its repositories. There is no
  default and no list in the code: without a row the setting is empty and the page shows no repository.
- The answer of `GET /v1/orgs/{org}/pull-overview` (a member of the organization), `{repos, set_at, list_pending}`, is
  read in one statement with the state of the reader's list (`agent_hub.pulls.sync.answer`).
- `put(connection, org, user, repos, now=...)`: `PUT /v1/orgs/{org}/pull-overview` (an admin of the organization): the
  list is checked (`check`: `owner/name`, each once in any case, at most `MAX_REPOS`); an unchanged list writes
  nothing; a change writes the row (the trigger keeps the old one in `hub.row_history`, E-66) and the audit row
  `org.pull_overview` with the number of entries before and after (flat metadata; the old list itself is the kept
  row of `hub.row_history`), in the chain at once while the global audit lock is free, else committed to wait for its
  place (`agent_hub.audit.readwait.record`, ADR-1191 V51). The caller sends the frame `pulls` after the commit; the
  job `pulls.sync_overview` writes the reader's list within a second (`agent_hub.pulls.sync.sync_overview`), so the
  save waits neither for the audit lock (it only tries it) nor for the lock of that list (it never takes it). It can
  wait for a row another transaction changed and has not committed: another save of the same organization that holds
  the setting's row (`_LOCKED`) or inserts the first one (`_FIRST`) (Review 2 of #1889). The first save also stores
  the setting as the reads below answer it before the first pass (`shown.first`); their rows and figures follow with
  the next pass of `coordinator.next_steps`, which sends the frame `pulls` again. While another transaction holds the
  organization's row of `hub.core_pull_counted` (a pass in `shown.settle`, not committed yet, or any other lock) the
  first save leaves that row out and waits for it no longer than `shown.FIRST_WAIT_MS` (Review 2 of #4622, ADR-1191
  V51). Without a row the reads answer the stored setting with nothing counted (`shown.counted`), so the page reads
  the new setting after the save's frame when nobody writes the row: a lock that wrote nothing, or a pass that rolled
  back (Review 2 of #4651, CONTRIBUTING E-105). A row that exists is read as it is, and it may not hold the new
  setting yet: the row a pass stored before any setting, which the first save's insert leaves as it is, and the row
  a pass that held it commits from its snapshot without the new setting (Review 2 of #4672). So every save that
  changed the setting wakes the job `coordinator.saved_settings` after its commit (`nextstore.saved`): it settles
  that one organization from the stored state of any hub's passes (`nextstore.settle_saved`) and sends
  the frame `pulls` again, so the page reads the new setting with its counts within one second, pushed by the save
  and not by a timer (CONTRIBUTING E-105). Its size lies beside its names: the statement that
  writes them sets `size` (the trigger of migration `20261231082400_pull_overview_size`), so these reads count nothing
  either (Review 2 of #4672). The entry of each name, not counted and marked as without a current count, lies there
  as well (`unsettled`, the trigger of migration `20270101235000_pull_overview_unsettled`), so these reads build and
  mark no entry (Review 2 of #5076).

The two reads below answer stored rows and figures only (ADR-1516 section 13, KONZEPT E-101): the job
`coordinator.next_steps` works them out and stores them (`agent_hub.pulls.shown`), and no request counts, adds up or
compares a time.

- `counts(...)`: `GET /v1/orgs/{org}/pulls/open-counts` (a member of the organization): per repository of the setting,
  in its order, the number of pull requests GitHub lists as open (drafts, every author, every base, with or without a
  task, also the ones a person ignores). The count is null - "not available", never a false zero - while the
  repository has no current count (`shown.settle`). `total` counts all of them (null while no repository has one) and
  `uncounted` the repositories whose count is null; `figures` splits the total by kind, state, next actor and task, and
  `counted_at` says when the hub last checked all of it. With `limit` (1 to `MAX_REPOS`,
  contracts/changes/LISTS-OPEN-PULLS.md) the answer holds only the first repositories of the setting, for the preview of
  a page, and adds `repos_total`; the figures stay those of the whole setting. With `show=uncounted`
  (contracts/changes/PULLS-UNCOUNTED-REPOS.md) `repos` holds only the repositories `uncounted` counts, in the setting's
  order, as the pass stored them (`shown.UNCOUNTED`); every figure stays that of the whole setting. That answer adds
  `uncounted_named`: false while the stored row is one from before the mark, so an empty `repos` that names nothing is
  told apart from one that says that every repository has a count. The row stores that statement itself, set by the
  statement that writes its entries (`shown.NAMED`), and the request selects it (Review 2 of #5365).
- `open_list(...)`: `GET /v1/orgs/{org}/pulls/open-list` (a member of the organization, owner decision of 2026-12-19 on
  the one entry "Pull Requests"): the open pull requests of one repository of the setting, exactly the rows its count of
  `counts` counts, newest number first, at most `OPEN_LIST_MAX` per page; `after` is the number of the last row of the
  page before. The repository must be an entry of the setting (any case), else `404 not_found`: the read is scoped to
  the setting and never names a repository of the organization the setting does not name. Each row holds GitHub's facts
  only - number, title, author, draft, base, release, created and updated time - and whether the caller ignores it; no
  task, workgroup or review, so the read widens neither the access to a workgroup nor to coordination. While its count
  is null the read answers `open` null and no row, never a row that looks current and is not.

The repositories of both reads are more than the setting's (`shown.setting`): after its own, in its order, the core
repositories it does not name and then every other repository of a GitHub owner with an active webhook into the hub.
`MAX_REPOS` bounds the setting an admin saves, not the answers. Those the hub cannot count at all - archived,
or closed to its App - are in no total: `unreadable_total` says how many they are and `unreadable` names each
with its reason, to an admin of the organization only (ADR-3765); every other member gets null there. The same holds
for `pending_total` and `pending`, the covered ones the hub has not read completely yet (`shown.outside`).

The scope: both reads, the full list and the history take an optional `wg` and `person`. A pull request belongs to the
workgroup of its responsible task (ADR-1137 section 6) and to that task's responsible person - the task's person, else
its owner, an agent read as its user (`shown.PERSON`).

- With `form=3` (`every.FORM`) a person counts over every workgroup the caller reads (`whose`,
  `agent_hub.pulls.persons`, ADR-1516 section 16), and `person` may also be `none` (without a responsible person) or
  `hidden` (the responsible task lies in a workgroup the caller does not read). `counts` answers the bars of the page
  in `people`: one per person with a pull request, whose numbers add up to `total`.
- With `form=2` a person without `wg` is that person in the organization's default workgroup (`scope`, `shown.Scope`):
  the form of a page that was open during the deployment.
- A `wg` the caller does not read is `404 not_found`, so a scope reveals nothing of another workgroup.

The age (ADR-1516 section 11, the feature `pulls_age_filter`): both reads take an optional `older`, one of
`agent_hub.pulls.age.AGES`, and then hold only the pull requests whose stored age class reaches it.

Only the organization's own rows count, so a setting of another organization that names the same repository reads
nothing of the core organization (ADR-1516 section 3).
"""

from __future__ import annotations

import re
from collections.abc import Mapping, Sequence
from datetime import datetime
from typing import Any, LiteralString
from uuid import UUID

import psycopg

from agent_hub.audit import readwait
from agent_hub.audit.chain import AuditRow
from agent_hub.audit.recorder import deferred, unchanged
from agent_hub.crypto.encoding import format_time
from agent_hub.errors import HubError
from agent_hub.pulls import age, persons, shown
from agent_hub.pulls.ignores import IGNORED

Connection = psycopg.Connection[Any]
AUDIT = "org.pull_overview"
MAX_REPOS = 50
REPO_RE = re.compile(r"[A-Za-z0-9](?:[A-Za-z0-9-]{0,38})/[A-Za-z0-9._-]{1,100}")
"""`owner/name` as GitHub allows them (the pattern of `agent_hub.pulls.core_repos.REPO_RE`)."""
STALE_SECONDS = shown.STALE_SECONDS

OPEN_LIST_MAX = 50
"""The rows of one page of `open_list`."""
AFTER_NONE = 2**31
"""`after` of the first page: above every number a pull request can have (`agent_hub.pulls.routes.NUMBER_MAX`)."""


READABLE: LiteralString = (
    "SELECT a.wg_id FROM hub.wg_access a JOIN hub.wg w ON w.id = a.wg_id"
    " JOIN hub.org_member m ON m.org_id = w.org_id AND m.principal_id = a.user_id AND m.removed_seq IS NULL"
    " WHERE w.org_id = %s AND a.user_id = %s AND a.revoked_seq IS NULL"
)
"""The workgroups of the organization the caller reads by the caller's own access (`hub.wg_access`, an admin's
inherited read rows included, and only while the caller is a member of the organization): one statement, whatever
the number of workgroups - the own-access condition of `agent_hub.orgs.rights.readable_wgs` (`_READERS`) and the set
the live channel reads (`agent_hub.stream.sse.readable_scopes`). A support release gives no workgroup here: the
filter is a member's, and it may only ever narrow what is attributed, never widen it."""
DEFAULT_WG: LiteralString = "SELECT w.id FROM hub.wg w WHERE w.org_id = %s AND w.is_default"


def readable(connection: Connection, org_id: UUID, user: UUID) -> list[UUID]:
    """The workgroups of the organization the caller reads (`READABLE`): only their tasks name a person for the filter,
    so no pull request is attributed through a workgroup the caller cannot read."""
    return sorted(UUID(str(row[0])) for row in connection.execute(READABLE, (org_id, user)).fetchall())


def reader(connection: Connection, org_id: UUID, user: UUID) -> persons.Reader:
    """The caller as the figures per person know them: the workgroups they read at this moment."""
    return persons.reader(connection, org_id, readable(connection, org_id, user))


def whose(connection: Connection, org_id: UUID, user: UUID, who: str) -> persons.Whose:
    """The scope of a read for `who`, a person's ID or one of `persons.GROUPS`, over every workgroup the caller reads
    (module docstring)."""
    return persons.Whose(reader(connection, org_id, user), who)


def scope(connection: Connection, org_id: UUID, user: UUID, wg: UUID | None, person: UUID | None) -> shown.Scope:
    """The scope of a read within one workgroup, or of the whole setting (module docstring), after the caller's read
    right was checked: `not_found` for a workgroup the caller does not read, whether or not it exists."""
    if wg is None and person is None:
        return shown.WHOLE
    if wg is None:
        row = connection.execute(DEFAULT_WG, (org_id,)).fetchone()
        wg = None if row is None else UUID(str(row[0]))
    if wg not in readable(connection, org_id, user):
        raise HubError("not_found")
    return shown.Scope(wg, person)


_LOCKED: LiteralString = "SELECT repos FROM hub.core_pull_overview WHERE org_id = %s FOR UPDATE"
"""The organization's setting, locked for this save: a save of the same organization waits for this one's commit."""
_FIRST: LiteralString = (
    "INSERT INTO hub.core_pull_overview (org_id, repos, set_by, set_at) VALUES (%s, %s, %s, %s)"
    " ON CONFLICT (org_id) DO NOTHING RETURNING org_id"
)
"""The organization's first setting. While no row exists `_LOCKED` locks nothing, so two first saves of one
organization meet here: the second one's insert waits for the first one's commit and inserts nothing, and that save
then reads and locks the first one's row (`put`), so its audit row counts the entries before it and an equal list is
no change."""


def setting(connection: Connection, org_id: UUID | str) -> list[str]:
    """The repositories of the organization's setting in its order; empty without a row."""
    row = connection.execute("SELECT repos FROM hub.core_pull_overview WHERE org_id = %s", (org_id,)).fetchone()
    return [] if row is None else list(row[0])


def check(repos: Sequence[str]) -> list[str]:
    """The list as it is stored, or `400 params_invalid` with the pointer of every entry that is no `owner/name` or
    names a repository an earlier entry names (any case), and of the list when it is too long."""
    if len(repos) > MAX_REPOS:
        raise HubError("params_invalid", detail={"pointers": ["/repos"]})
    wrong: list[str] = []
    seen: set[str] = set()
    for index, name in enumerate(repos):
        if REPO_RE.fullmatch(name) is None or name.lower() in seen:
            wrong.append(f"/repos/{index}")
        seen.add(name.lower())
    if wrong:
        raise HubError("params_invalid", detail={"pointers": wrong})
    return list(repos)


def put(connection: Connection, org_id: UUID, user: UUID, repos: Sequence[str], *, now: datetime) -> bool:
    """`PUT /v1/orgs/{org}/pull-overview` in the caller's transaction, after the caller checked the admin right
    (module docstring); True when the list changed. It never waits for the audit lock and never takes the lock of the
    reader's list (ADR-1191 V51): the audit row goes through `agent_hub.audit.readwait.record`, which only tries the
    audit lock and, when it got it, holds it until the commit. It can wait for a row another transaction changed:
    another save of the same organization (the setting's row or its first insert), run in
    `tests/platform/hub/pulls/routes/test_pull_overview_lock_timing.py` (Review 2 of #1889). For a pass of
    `coordinator.next_steps` that holds the organization's row of `hub.core_pull_counted`, or any other lock of it,
    the first save does not wait: it leaves the row out, and the reads answer the setting without it (`shown.first`,
    `shown.counted`, module docstring)."""
    wanted = check(repos)
    row = connection.execute(_LOCKED, (org_id,)).fetchone()
    if row is None and connection.execute(_FIRST, (org_id, wanted, user, now)).fetchone() is not None:
        before: list[str] | None = None  # the organization's first setting, written by this save
        shown.first(connection, org_id, wanted)
    else:
        if row is None:  # another first save of the organization committed meanwhile: its row, locked now
            row = connection.execute(_LOCKED, (org_id,)).fetchone()
            assert row is not None
        before = list(row[0])
        if before == wanted:
            unchanged()
            return False
        connection.execute(
            "UPDATE hub.core_pull_overview SET repos = %s, set_by = %s, set_at = %s WHERE org_id = %s",
            (wanted, user, now, org_id),
        )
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
            detail={"before_count": len(before or []), "count": len(wanted)},
        ),
    )
    if waiting is not None:
        deferred()  # the row is committed with the change and waits for its place (`readwait`)
    return True


NO_JIT: LiteralString = "SET LOCAL jit = off"
"""Run before a read with estimates that can pass `jit_above_cost`, in its transaction (`SET LOCAL` ends with it):
compiling a statement took 190 to 1,400 ms on a work VM of 1 core while the read itself takes a few milliseconds
(ADR-1191 V47; as `agent_hub.monitoring.capacity._no_jit` and `agent_hub.tasks.people` found for their reads)."""


def time_of(at: datetime | None) -> str | None:
    """A stored time in the format of the API, None without one."""
    return None if at is None else format_time(at)


def _split(figures: Mapping[tuple[str, str, str], int], kind: str) -> dict[str, Any]:
    """The stored figures of one kind as `figures` of `counts` holds them."""
    return {
        "open": figures.get((kind, shown.OPEN, ""), 0),
        "states": {state: figures.get((kind, shown.STATE, state), 0) for state in shown.STATES},
        "next": {actor: figures.get((kind, shown.ACTOR, actor), 0) for actor in shown.NEXT},
        "no_task": figures.get((kind, shown.NO_TASK, ""), 0),
    }


def counts(
    connection: Connection,
    org_id: UUID,
    scope: persons.Scope = shown.WHOLE,
    older: str | None = None,
    *,
    limit: int | None = None,
    names: bool = False,
    reader: persons.Reader | None = None,
    uncounted: bool = False,
) -> dict[str, Any]:
    """The answer of `GET /v1/orgs/{org}/pulls/open-counts` (module docstring) for the pull requests of `scope`, with
    `older` (one of `age.AGES`) only those older than it; with `limit` only the first repositories of the page beside
    `repos_total`, the figures still over all of them; with `names` also the names of the repositories outside them.
    `reader` is the caller, for the bars of the whole setting; a scope within a workgroup has none. With `uncounted`
    the repositories are only the ones the stored state marks as without a current count (`shown.UNCOUNTED`), so they
    are as many as the figure `uncounted` beside them, which the same row stores. `uncounted_named` beside them says
    whether the stored entries carry that mark at all, as the row itself stores it (`shown.Counted.marked`, the column
    `shown.NAMED`; this read looks at no entry for it): false for a row a hub from before stored, whose empty `repos`
    then names nothing and is no statement that every repository has a count."""
    counted, aged = shown.counted(connection, org_id), older or shown.ALL
    figures = persons.read(connection, org_id, scope, aged) if counted.known else None
    repos = [
        {
            "repo": repo["name"],
            "open": None
            if figures is None or not repo["current"]
            else figures.get((shown.ALL, shown.REPO, repo["id"]), 0),
        }
        for repo in counted.repos
        if not uncounted or repo.get(shown.UNCOUNTED) is True
    ]
    split = None if figures is None else {kind: _split(figures, kind) for kind in (shown.ALL, *shown.KINDS)}
    people = None
    if split is not None and isinstance(scope, persons.Whose):
        people = persons.bars(connection, org_id, scope.reader, aged, scope.who)
    elif split is not None and scope == shown.WHOLE and reader is not None:
        people = persons.bars(connection, org_id, reader, aged)
    return {
        "people": people,
        "repos": repos if limit is None else repos[:limit],
        **({} if limit is None else {"repos_total": counted.size}),
        **({shown.NAMED: counted.marked} if uncounted else {}),
        "total": None if split is None else split[shown.ALL]["open"],
        "uncounted": counted.uncounted,
        "figures": split,
        "counted_at": time_of(counted.counted_at),
        **shown.outside(connection, org_id, names),
    }


def _open_list(scope: persons.Scope, source: shown.Source) -> LiteralString:
    """One page of the counted rows of a repository of `source`, newest number first, with GitHub's facts of each. Only
    a pull request of a core repository can be ignored (`agent_hub.pulls.ignores`)."""
    return (
        "SELECT s.number, p.title, p.author, s.state, p.base, s.release, s.created_at,"
        " GREATEST(p.updated_at, p.created_at), "
        + (IGNORED if source is shown.CORE else "false")
        + " FROM (SELECT s.pull_id, s.number, s.state, s.release, s.created_at FROM "
        + source.shown
        + " s WHERE s.org_id = %(org)s AND s.counted AND s.repo_id = %(repo)s AND s.age_hours >= %(hours)s"
        " AND s.number < %(after)s"
        + scope.rows("s")
        + " ORDER BY s.number DESC LIMIT %(limit)s) s JOIN "
        + source.pull
        + " p ON p.id = s.pull_id ORDER BY s.number DESC"
    )


def open_list(
    connection: Connection,
    org_id: UUID,
    user: UUID,
    name: str,
    *,
    after: int | None,
    scope: persons.Scope = shown.WHOLE,
    older: str | None = None,
) -> dict[str, Any]:
    """The answer of `GET /v1/orgs/{org}/pulls/open-list` (module docstring) for the repository `name` (`owner/name`
    in lower case) and the pull requests of `scope`, with `older` (one of `age.AGES`) only those older than it;
    `not_found` when the setting does not name it."""
    counted = shown.counted(connection, org_id)
    repo = counted.named(name)
    if repo is None:
        raise HubError("not_found")
    found: dict[str, Any] = {"repo": repo["name"], "open": None, "pulls": [], "more": False, "next": None}
    found["counted_at"] = time_of(counted.counted_at)
    if not repo["current"] and not repo.get("covered"):
        return found  # a covered one may hold pull requests the platform created, which count by themselves
    figures = persons.read(connection, org_id, scope, older or shown.ALL)
    if figures is None:
        return found
    connection.execute(NO_JIT)
    rows = connection.execute(
        _open_list(scope, shown.source_of(repo)),
        {
            "org": org_id,
            "user": user,
            "repo": repo["id"],
            "hours": age.hours(older) or 0,
            "after": AFTER_NONE if after is None else after,
            "limit": OPEN_LIST_MAX + 1,
            **scope.params(),
        },
        prepare=False,
    ).fetchall()
    page = [
        {
            "number": number,
            "title": title,
            "author": author,
            "draft": state == "draft",
            "base": base,
            "release": release,
            "created_at": format_time(created),
            "updated_at": time_of(updated),
            "ignored": ignored,
        }
        for number, title, author, state, base, release, created, updated, ignored in rows[:OPEN_LIST_MAX]
    ]
    more = len(rows) > OPEN_LIST_MAX
    return {
        **found,
        "open": figures.get((shown.ALL, shown.REPO, repo["id"]), 0) if repo["current"] else None,
        "pulls": page,
        "more": more,
        "next": page[-1]["number"] if more else None,
    }
