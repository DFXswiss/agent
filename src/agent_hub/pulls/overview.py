"""The open pull request overview of an organization (ADR-1516): its setting and the counts of its page.

- `hub.core_pull_overview` holds at most one row per organization: the ordered list of its repositories. There is no
  default and no list in the code: without a row the setting is empty and the page shows no repository.
- `answer(connection, org)`: `{repos, set_at}` of `GET /v1/orgs/{org}/pull-overview` (a member of the organization).
- `put(connection, org, user, repos, now=...)`: `PUT /v1/orgs/{org}/pull-overview` (an admin of the organization): the
  list is checked (`check`: `owner/name`, each once in any case, at most `MAX_REPOS`); an unchanged list writes
  nothing; a change writes the row (the trigger keeps the old one in `hub.row_history`, E-66) and the audit row
  `org.pull_overview` with the number of entries before and after (flat metadata; the old list itself is the kept
  row of `hub.row_history`), in the chain at once while the global audit lock is free, else committed to wait for its
  place (`agent_hub.audit.readwait.record`, ADR-1191 V51). The caller sends the frame `pulls` after the commit; the
  job `pulls.sync_overview` writes the reader's list within a second (`agent_hub.pulls.sync.sync_overview`), so the
  save waits neither for the audit lock nor for the lock of that list.
- `counts(connection, org)`: `GET /v1/orgs/{org}/pulls/open-counts` (a member of the organization), one statement:
  per repository of the setting, in its order, the number of pull requests GitHub lists as open, from the reader's
  rows of that organization (`hub.core_pull` with `state` `open`: drafts, every author, every base, with or without a
  task, also the ones a person ignores). The count is null - "not available", never a false zero - while the
  organization has no listed row of that repository, the row was never read, its newest read failed (`read_error`,
  or `read_failure`, which a failed reconciliation records and the next successful read clears), no reconciliation of
  it ever completed (`reconciled_at`, ADR-1490) or its newest read is older than `STALE_SECONDS`.
  The reader clears `read_error` with the repository's facts right after the first page, before the open pull
  requests that page queued are read and written; so a repository read for the first time, or again after a read
  error it never got past (a private repository the reader could not read, `forbidden`), counts only once its first
  reconciliation completed - never the zero or the part of its pull requests written so far.
  The same answer holds the two figures of the page's summary (calm page C14, owner decision of 2026-12-18 on release
  #1560): `total`, the sum of the counts that are not null (null while no repository has one, never a false zero), and
  `uncounted`, the number of repositories whose count is null. The page computes neither (E-58).

- `open_list(connection, org, user, name, after, now)`: `GET /v1/orgs/{org}/pulls/open-list` (a member of the
  organization, owner decision of 2026-12-19 on the one entry "Pull Requests"), one statement: the open pull requests
  of one repository of the setting, exactly the rows its count of `counts` counts (the same rows, the same condition of
  a current read), newest number first, at most `OPEN_LIST_MAX` per page; `after` is the number of the last row of the
  page before. The repository must be an entry of the setting (any case), else `404 not_found`: the read is scoped to
  the setting and never names a repository of the organization the setting does not name. Each row holds GitHub's facts
  only - number, title, author, draft, base, release, created and updated time - and whether the caller ignores it; no
  task, workgroup or review, so the read widens neither the access to a workgroup nor to coordination. While its count
  is null the read answers `open` null and no row, never a row that looks current and is not.

The responsible person (owner's decision of 2026-12-19, ADR-1516 section 6): both reads take an optional `person`, and
then count, sum and list only the open pull requests of that person. A pull request's person is the responsible person
of its responsible task (`agent_hub.pulls.tasks.responsible_join`, ADR-1137 section 6) - the task's person, else its
owner, an agent read as its user (`agent_hub.tasks.people.PERSON_SQL`), the rule a workgroup's pull request pages fall
back to when no person was set on a link by hand. The workgroup's links themselves (`hub.pr_link`, with that hand-set
person) are sealed and name no repository the hub could count (ADR-014), so the hub filters by the task; only a task
in a workgroup the caller reads (`readable`, one statement over the caller's own workgroup access) names a person, so
the filter reveals nothing of another workgroup. With `person` each read takes two statements more before its own: the
workgroups the caller reads and the person's tasks among them (`candidates`). Every count without `person` stays as it
is, one statement.

The age (ADR-1516 section 11, the feature `pulls_age_filter`): both reads take an optional `older`, one of
`agent_hub.pulls.age.AGES`, and then count, sum and list only the open pull requests GitHub opened before the hub's time
of the request minus that bound (`OLDER`), alone or together with `person`. The condition reads the stored
`created_at` of each open pull request the count reads already.

With `person`, with or without the age, the counts start from the person's own task links (`_mine_by_person`) instead
of every open pull request of the setting (`_mine`, which scans them and groups every claimed one: a statement of up to
84 ms with a person on a work VM of 1 core, ADR-1191 V47), and run without JIT (`NO_JIT`) and unprepared (`_prepare`).
The list of one repository reads the person-side shape only with the age (`_mine_of`): without it `_mine` reads only
that repository's open pull requests and stays cheaper; the list of every open pull request reads `_mine` as well
(`mine_sql`). A read with the age filter runs without JIT and unprepared.

Only the organization's own rows count, so a setting of another organization that names the same repository reads
nothing of the core organization (ADR-1516 section 3).
"""

from __future__ import annotations

import re
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime
from functools import cache
from typing import Any, LiteralString
from uuid import UUID

import psycopg

from agent_hub.audit import readwait
from agent_hub.audit.chain import AuditRow
from agent_hub.audit.recorder import deferred, unchanged
from agent_hub.crypto.encoding import format_time
from agent_hub.errors import HubError
from agent_hub.pulls import age
from agent_hub.pulls.ignores import IGNORED

Connection = psycopg.Connection[Any]
AUDIT = "org.pull_overview"
MAX_REPOS = 50
REPO_RE = re.compile(r"[A-Za-z0-9](?:[A-Za-z0-9-]{0,38})/[A-Za-z0-9._-]{1,100}")
"""`owner/name` as GitHub allows them (the pattern of `agent_hub.pulls.core_repos.REPO_RE`)."""
STALE_SECONDS = 600
"""A read older than this is no current count: twice the reconciliation interval while the bucket runs low (300 s,
ADR-1137 section 3), so a reader that reads keeps every count, and one that stopped shows a dash within ten minutes."""

CURRENT: LiteralString = (
    "r.id IS NOT NULL AND r.read_at IS NOT NULL AND r.read_error IS NULL AND r.read_failure IS NULL"
    " AND r.reconciled_at IS NOT NULL AND r.read_at >= %(now)s - make_interval(secs => %(stale)s)"
)
"""Whether the count of the listed row `r` is current: the negation of the condition of `_counts` that makes it null
(with ADR-1490: only after the repository's first complete reconciliation)."""

ENTRIES: LiteralString = (
    "entries AS MATERIALIZED (SELECT s.name, s.position, r.id AS repo_id, (" + CURRENT + ") AS current"
    " FROM hub.core_pull_overview o CROSS JOIN LATERAL unnest(o.repos) WITH ORDINALITY AS s(name, position)"
    " LEFT JOIN hub.core_repo r ON r.org_id = o.org_id AND r.unlisted_at IS NULL AND r.full_name = lower(s.name)"
    " WHERE o.org_id = %(org)s {where})"
)
"""The entries of the setting with their listed row and whether its count is current (`{where}`: one more condition)."""


OLDER: LiteralString = " AND p.created_at < " + age.OLDER
"""The condition of the age filter on the pull request `p` (module docstring, "The age"): opened before the hub's time
of the request minus the bound."""


@cache
def _mine() -> LiteralString:
    """The open pull requests of the person (module docstring, "The responsible person") in the current entries: those
    whose responsible task is one of the person's tasks `%(tasks)s` (`candidates`). The rule runs once over the open
    pull requests it can name a task for: a `claimed` one by its rows in one grouped pass (`tasks.RESPONSIBLE_BY_ROWS`,
    the task links joined once), an unclaimed one only by its title's task prefix, and only where that prefix is one of
    the person's tasks' (`%(prefixes)s`), through `tasks.responsible_join`. Every other open pull request costs one look
    at its row. The rule's module is imported here, not with this one: it would close an import cycle through the
    readers of auto-merge."""
    from agent_hub.pulls import tasks  # noqa: PLC0415 - see the docstring

    return (
        "mine_tasks AS MATERIALIZED (SELECT unnest(%(tasks)s::uuid[]) AS id),"
        " open_pulls AS MATERIALIZED (SELECT p.repo_id, p.number, p.claimed, p.title FROM hub.core_pull p"
        " WHERE p.repo_id IN (SELECT e.repo_id FROM entries e WHERE e.current) AND p.state = 'open'"
        " AND (p.claimed OR p.title ~ '^[0-9a-f]{8} - ')),"
        " by_rows AS (SELECT x.repo_id, x.number FROM open_pulls o JOIN hub.core_pull_task x ON x.repo_id = o.repo_id"
        " AND x.number = o.number AND x.org_id = %(org)s JOIN hub.task xt ON xt.id = x.task_id WHERE o.claimed"
        " GROUP BY x.repo_id, x.number HAVING " + tasks.RESPONSIBLE_BY_ROWS + " IN (SELECT m.id FROM mine_tasks m)),"
        " by_title AS (SELECT o.repo_id, o.number FROM open_pulls o"
        + tasks.responsible_join(repo="o.repo_id", number="o.number", title="o.title")
        + " WHERE NOT o.claimed AND substr(o.title, 1, 8) IN (SELECT unnest(%(prefixes)s::text[]))"
        " AND t.id IN (SELECT m.id FROM mine_tasks m)),"
        " mine AS (SELECT repo_id, number FROM by_rows UNION ALL SELECT repo_id, number FROM by_title)"
    )


def mine_sql() -> LiteralString:
    """The common table expressions `mine_tasks`, `open_pulls`, `by_rows`, `by_title` and `mine` of `_mine` (after
    `ENTRIES` of the statement): the open pull requests of the person of `%(tasks)s` and `%(prefixes)s`, which the full
    list of every open pull request filters by as well (`agent_hub.pulls.every`, ADR-1516 section 10)."""
    return _mine()


def candidates(connection: Connection, org_id: UUID, person: UUID, wgs: Sequence[UUID]) -> list[UUID]:
    """The tasks whose responsible person is `person` (`agent_hub.tasks.people.PERSON_SQL`: the task's person, else its
    owner, an agent read as its user) in the workgroups `wgs` the caller reads: the person's own subject or one of the
    person's agents as the task's person, or as its owner while it has no person (the indexes `task_wg_assignee` and
    `task_owner`)."""
    rows = connection.execute(
        "WITH s AS (SELECT ARRAY(SELECT %(person)s::uuid UNION SELECT g.id FROM hub.agent g"
        " WHERE g.user_id = %(person)s) AS ids)"
        " SELECT t.id FROM hub.task t, s WHERE t.org_id = %(org)s AND t.wg_id = ANY(%(wgs)s::uuid[])"
        " AND (t.assignee_id = ANY(s.ids) OR (t.assignee_id IS NULL AND t.owner_id = ANY(s.ids)))",
        {"org": org_id, "person": person, "wgs": list(wgs)},
    ).fetchall()
    return [UUID(str(row[0])) for row in rows]


@cache
def _mine_by_person(older: bool) -> LiteralString:
    """The open pull requests of the person (module docstring, "The responsible person"), with `older` only those older
    than the age (module docstring, "The age"): the same answer as `_mine` (with the condition `OLDER`), read from the
    person's side instead of over every open pull request of the setting (ADR-1191 V47: `_mine` scans every open pull
    request of the setting and groups every claimed one, which went over 100 ms with a person on a slow machine):

    - `touched`: the pull requests a row of `hub.core_pull_task` names for one of the person's tasks `%(tasks)s`, by the
      index `core_pull_task_task`, one range per task (a lateral read, never a scan of the links); a `claimed` pull
      request whose rule names one of the person's tasks has such a row, so no other one can be the person's by a row;
    - `by_rows`: of those only the open, `claimed` ones of a current entry (with `older`: older than the age; the unique
      key of `hub.core_pull`): one whose every row names one of the person's tasks is the person's (`owned`, the rule
      can take only such a task), every other one by the rule `tasks.RESPONSIBLE_BY_ROWS` over all its rows, as `_mine`
      reads it;
    - `by_title`: the open, unclaimed ones (with `older`: older than the age) whose title starts with the prefix of one
      of the person's tasks (`%(titles)s`, `prefix - `), by the index `core_pull_title_prefix` (`org_id, left(title,
      11)`), with the title match of `tasks.responsible_join` as `_mine` takes it.

    The age bound is a condition of the few rows found this way, never a scan; the read's cost grows with the person's
    own task links, not with the open pull requests of the setting."""
    from agent_hub.pulls import tasks  # noqa: PLC0415 - see `_mine`

    condition: LiteralString = OLDER if older else ""
    return (
        "mine_tasks AS MATERIALIZED (SELECT unnest(%(tasks)s::uuid[]) AS id),"
        " current_repos AS MATERIALIZED (SELECT e.repo_id FROM entries e WHERE e.current),"
        " touched AS MATERIALIZED (SELECT DISTINCT x.repo_id, x.number FROM mine_tasks m CROSS JOIN LATERAL"
        " (SELECT x.repo_id, x.number FROM hub.core_pull_task x WHERE x.task_id = m.id AND x.org_id = %(org)s) x),"
        " aged_rows AS MATERIALIZED (SELECT p.repo_id, p.number FROM touched t JOIN hub.core_pull p"
        " ON p.repo_id = t.repo_id AND p.number = t.number WHERE p.state = 'open' AND p.claimed"
        + condition
        + " AND p.repo_id IN (SELECT c.repo_id FROM current_repos c)),"
        # whether every row of a pull request names one of the person's tasks, in one hashed pass over its rows: then
        # its responsible task, which the rule takes from those rows, is the person's (a `claimed` one has a row the
        # rule takes), and the rule need not order its rows; a row of another task, of a task gone or of a workgroup the
        # caller does not read sends it to the rule
        " owned AS MATERIALIZED (SELECT o.repo_id, o.number, bool_and(m.id IS NOT NULL) AS only_mine FROM aged_rows o"
        " JOIN hub.core_pull_task x ON x.repo_id = o.repo_id AND x.number = o.number AND x.org_id = %(org)s"
        " LEFT JOIN mine_tasks m ON m.id = x.task_id GROUP BY o.repo_id, o.number),"
        # the responsible task of each mixed pull request in one grouped pass, then one hash join with the person's
        # tasks: a check per group against every task of the person would cost groups times tasks
        " by_rows AS (SELECT o.repo_id, o.number FROM owned o WHERE o.only_mine"
        " UNION ALL SELECT r.repo_id, r.number FROM (SELECT x.repo_id, x.number, "
        + tasks.RESPONSIBLE_BY_ROWS
        + " AS task FROM owned o JOIN hub.core_pull_task x ON x.repo_id = o.repo_id"
        " AND x.number = o.number AND x.org_id = %(org)s JOIN hub.task xt ON xt.id = x.task_id"
        " WHERE NOT o.only_mine GROUP BY x.repo_id, x.number) r JOIN mine_tasks m ON m.id = r.task),"
        # one range of the index `core_pull_title_prefix` per title prefix of the person's tasks, never a scan
        " titled AS MATERIALIZED (SELECT p.repo_id, p.number, p.title FROM unnest(%(titles)s::text[]) AS tp(prefix)"
        " CROSS JOIN LATERAL (SELECT p.repo_id, p.number, p.title, p.state, p.claimed, p.created_at"
        # `OFFSET 0` keeps the lateral a probe per prefix: flattened, the planner scans every pull request instead
        " FROM hub.core_pull p WHERE p.org_id = %(org)s AND left(p.title, 11) = tp.prefix OFFSET 0) p"
        " WHERE p.state = 'open' AND NOT p.claimed"
        + condition
        + " AND p.repo_id IN (SELECT c.repo_id FROM current_repos c)),"
        " by_title AS (SELECT o.repo_id, o.number FROM titled o"
        + tasks.responsible_join(repo="o.repo_id", number="o.number", title="o.title")
        + " JOIN mine_tasks m ON m.id = t.id),"
        " mine AS (SELECT repo_id, number FROM by_rows UNION ALL SELECT repo_id, number FROM by_title)"
    )


def _mine_of(older: bool) -> LiteralString:
    """The person's open pull requests of the list of one repository: without the age `_mine`, which there reads only
    the open pull requests of that one repository (the entries hold only it) and so stays cheaper than all the person's
    links (V47: median 16.7 against 22.7 ms on a work VM of 1 core); with the age those older than it from the person's
    side (`_mine_by_person`). The counts read every repository of the setting and always take the person's side."""
    return _mine_by_person(True) if older else _mine()


@cache
def _counts(person: bool, older: bool = False) -> LiteralString:
    """The counts of the page (module docstring): the setting's names in order, each with the open pull requests of the
    organization's listed row of that name (the unique index `core_repo_listed_name`, the partial index of the open pull
    requests of a repository); with `person` only those of the person, read from the person's side (`_mine_by_person`,
    ADR-1191 V47), counted per repository in one pass; with `older` only those older than the age (`OLDER`)."""
    if person:
        return (
            "WITH "
            + ENTRIES.replace("{where}", "")
            + ", "
            + _mine_by_person(older)
            + " SELECT e.name, CASE WHEN e.current THEN coalesce(c.n, 0) END"
            " FROM entries e LEFT JOIN (SELECT m.repo_id, count(*) AS n FROM mine m"
            " GROUP BY m.repo_id) c ON c.repo_id = e.repo_id ORDER BY e.position"
        )
    return (
        "SELECT s.name, CASE WHEN r.id IS NULL OR r.read_at IS NULL OR r.read_error IS NOT NULL"
        " OR r.read_failure IS NOT NULL OR r.reconciled_at IS NULL"
        " OR r.read_at < %(now)s - make_interval(secs => %(stale)s) THEN NULL"
        " ELSE (SELECT count(*) FROM hub.core_pull p WHERE p.repo_id = r.id AND p.state = 'open'"
        + (OLDER if older else "")
        + ") END"
        " FROM hub.core_pull_overview o CROSS JOIN LATERAL unnest(o.repos) WITH ORDINALITY AS s(name, position)"
        " LEFT JOIN hub.core_repo r ON r.org_id = o.org_id AND r.unlisted_at IS NULL AND r.full_name = lower(s.name)"
        " WHERE o.org_id = %(org)s ORDER BY s.position"
    )


OPEN_LIST_MAX = 50
"""The rows of one page of `open_list`."""
AFTER_NONE = 2**31
"""`after` of the first page: above every number a pull request can have (`agent_hub.pulls.routes.NUMBER_MAX`)."""


@cache
def _open_list(person: bool, older: bool = False) -> LiteralString:
    """One repository of the setting (module docstring): its name as the setting holds it, whether its count is current
    (the negation of the condition of `_counts` that makes a count null), the count, and one page of its open pull
    requests by the unique index `(repo_id, number)` or the partial index of the open ones; with `person` the count and
    the page hold only the person's (`_mine_of`), as `_counts` does; with `older` only those older than the age
    (`OLDER`), in the count and the page alike."""
    condition: LiteralString = OLDER if older else ""
    page: LiteralString = (
        " (SELECT coalesce(jsonb_agg(jsonb_build_object('number', x.number, 'title', x.title,"
        " 'author', x.author, 'draft', x.draft, 'base', x.base, 'release', x.release, 'created_at', x.created_at,"
        " 'updated_at', x.updated_at, 'ignored', x.ignored) ORDER BY x.number DESC), '[]'::jsonb)"
        " FROM (SELECT p.number, p.title, p.author, p.draft, p.base, p.release, p.created_at, p.updated_at, "
        + IGNORED
        + " AS ignored FROM hub.core_pull p {join} WHERE p.repo_id = {repo} AND p.state = 'open'"
        + condition
        + " AND p.number < %(after)s ORDER BY p.number DESC LIMIT %(limit)s) x)"
    )
    if person:
        return (
            "WITH "
            + ENTRIES.replace("{where}", "AND lower(s.name) = %(name)s")
            + ", "
            + _mine_of(older)
            + " SELECT e.name,"
            " e.current, CASE WHEN e.current THEN (SELECT count(*) FROM mine) END, CASE WHEN e.current THEN"
            + page.replace("{join}", "JOIN mine m ON m.repo_id = p.repo_id AND m.number = p.number").replace(
                "{repo}", "e.repo_id"
            )
            + " END FROM entries e"
        )
    return (
        "SELECT s.name, c.current,"
        " CASE WHEN c.current THEN (SELECT count(*) FROM hub.core_pull p WHERE p.repo_id = r.id AND p.state = 'open'"
        + condition
        + ") END, CASE WHEN c.current THEN"
        + page.replace("{join}", "").replace("{repo}", "r.id")
        + " END"
        " FROM hub.core_pull_overview o CROSS JOIN LATERAL unnest(o.repos) AS s(name)"
        " LEFT JOIN hub.core_repo r ON r.org_id = o.org_id AND r.unlisted_at IS NULL AND r.full_name = lower(s.name)"
        " CROSS JOIN LATERAL (SELECT " + CURRENT + " AS current) c"
        " WHERE o.org_id = %(org)s AND lower(s.name) = %(name)s"
    )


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


def readable(connection: Connection, org_id: UUID, user: UUID) -> list[UUID]:
    """The workgroups of the organization the caller reads (`READABLE`): only their tasks name a person for the filter,
    so no pull request is attributed through a workgroup the caller cannot read."""
    return sorted(UUID(str(row[0])) for row in connection.execute(READABLE, (org_id, user)).fetchall())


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


def answer(connection: Connection, org_id: UUID) -> dict[str, Any]:
    """The answer of `GET /v1/orgs/{org}/pull-overview` (module docstring)."""
    row = connection.execute("SELECT repos, set_at FROM hub.core_pull_overview WHERE org_id = %s", (org_id,)).fetchone()
    return {"repos": [] if row is None else list(row[0]), "set_at": None if row is None else format_time(row[1])}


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
    (module docstring); True when the list changed. It waits for no lock another transaction may hold long: the row
    lock of the organization's setting is held only by another save of it, whose transaction takes no lock that waits,
    and the audit row goes through `agent_hub.audit.readwait.record` (ADR-1191 V51)."""
    wanted = check(repos)
    row = connection.execute(_LOCKED, (org_id,)).fetchone()
    if row is None and connection.execute(_FIRST, (org_id, wanted, user, now)).fetchone() is not None:
        before: list[str] | None = None  # the organization's first setting, written by this save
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


@dataclass(frozen=True)
class Person:
    """The filter by responsible person (module docstring): the person's tasks in the workgroups the caller reads
    (`candidates`)."""

    tasks: Sequence[UUID]


def _person_params(person: Person | None) -> dict[str, Any]:
    if person is None:
        return {}
    prefixes = sorted({str(task)[:8] for task in person.tasks})
    # `titles`: the title prefixes of the person's tasks as the index `core_pull_title_prefix` holds them
    # (`_mine_by_person`)
    return {"tasks": list(person.tasks), "prefixes": prefixes, "titles": [f"{prefix} - " for prefix in prefixes]}


def _age_params(older: str | None) -> dict[str, Any]:
    return {} if older is None else {"age_hours": age.hours(older)}


NO_JIT: LiteralString = "SET LOCAL jit = off"
"""Run before the counts with the person or the age filter and the list with the age filter (`_filtered`), in the
read's transaction (`agent_hub.pulls.routes._read`): the planner's estimate of the person's rows passes
`jit_above_cost`, and compiling then took 190 to 1,400 ms on a work VM of 1 core while the read itself takes 20 to 60 ms
(ADR-1191 V47; as `agent_hub.monitoring.capacity._no_jit` and `agent_hub.tasks.people` found for their reads).
`SET LOCAL` ends with the transaction."""


def _filtered(person: Person | None, older: str | None) -> bool:
    """Whether the counts take the person or the age filter (the counts of `_mine_by_person` or with `OLDER`), so they
    run without JIT and unprepared; the list of one repository does so only with the age (`open_list`)."""
    return person is not None or older is not None


def _no_jit(connection: Connection, filtered: bool) -> None:
    """`NO_JIT` for a read with the person or the age filter (`_filtered`); every other read stays as it is."""
    if filtered:
        connection.execute(NO_JIT)


def _prepare(filtered: bool) -> bool | None:
    """A read with the person or the age filter is never prepared (`prepare=False`, as `agent_hub.prflow.view.read`
    and `agent_hub.scheduler.reach`): PostgreSQL plans it with its parameters each time - the person's tasks and the
    bound - and never switches to a generic plan, which guesses the person's rows (a person's tasks range from none to
    thousands); every other read keeps psycopg's default (None)."""
    return False if filtered else None


def counts(
    connection: Connection, org_id: UUID, now: datetime, person: Person | None = None, older: str | None = None
) -> dict[str, Any]:
    """The answer of `GET /v1/orgs/{org}/pulls/open-counts` (module docstring) at the hub's time `now`, with `person`
    only the person's open pull requests, with `older` (one of `age.AGES`) only those older than it."""
    filtered = _filtered(person, older)
    _no_jit(connection, filtered)
    rows = connection.execute(
        _counts(person is not None, older is not None),
        {"org": org_id, "stale": STALE_SECONDS, "now": now, **_person_params(person), **_age_params(older)},
        prepare=_prepare(filtered),
    ).fetchall()
    repos = [{"repo": name, "open": None if count is None else int(count)} for name, count in rows]
    counted = [repo["open"] for repo in repos if repo["open"] is not None]
    return {"repos": repos, "total": sum(counted) if counted else None, "uncounted": len(repos) - len(counted)}


def _json_time(value: str | None) -> str | None:
    """A time as `jsonb_build_object` writes a `timestamptz`, in the format of the API."""
    return None if value is None else format_time(datetime.fromisoformat(value))


def open_list(
    connection: Connection,
    org_id: UUID,
    user: UUID,
    name: str,
    *,
    after: int | None,
    now: datetime,
    person: Person | None = None,
    older: str | None = None,
) -> dict[str, Any]:
    """The answer of `GET /v1/orgs/{org}/pulls/open-list` (module docstring) for the repository `name` (`owner/name`
    in lower case) at the hub's time `now`, with `person` only the person's, with `older` (one of `age.AGES`) only
    those older than it; `not_found` when the setting does not name it."""
    # the list keeps `_mine` without the age (`_mine_of`): its plan stays below the JIT bound and preparing helps it
    filtered = older is not None
    _no_jit(connection, filtered)
    row = connection.execute(
        _open_list(person is not None, older is not None),
        {
            **_person_params(person),
            **_age_params(older),
            "org": org_id,
            "user": user,
            "name": name,
            "after": AFTER_NONE if after is None else after,
            "limit": OPEN_LIST_MAX + 1,
            "stale": STALE_SECONDS,
            "now": now,
        },
        prepare=_prepare(filtered),
    ).fetchone()
    if row is None:
        raise HubError("not_found")
    repo, current, count, items = row
    if not current:
        return {"repo": repo, "open": None, "pulls": [], "more": False, "next": None}
    page = [
        {
            **item,
            "number": int(item["number"]),
            "created_at": _json_time(item["created_at"]),
            "updated_at": _json_time(item["updated_at"]),
        }
        for item in items[:OPEN_LIST_MAX]
    ]
    more = len(items) > OPEN_LIST_MAX
    return {
        "repo": repo,
        "open": int(count),
        "pulls": page,
        "more": more,
        "next": page[-1]["number"] if more else None,
    }
