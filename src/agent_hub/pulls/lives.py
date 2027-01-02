"""When each pull request of the counted repositories was open (ADR-1516 section 17): what the course of the open pull
requests over time (`agent_hub.pulls.course`) is counted from.

`hub.pull_life` holds one row per pull request: its creation and every reopening (`opened`) and the end of each of these
times (`closed`). Two sources write it:

- **GitHub** (`Reader`, the job `pulls.lives`): per counted repository every pull request changed within `WINDOW`, with
  the events that closed, merged and reopened it. One that ended within the chart's longest window was changed within
  it, so none is missing, and an open one nobody touched since is known from the hub's own rows. A repository is read
  once it counts for the first time, every `AGAIN`, when a pull request of it was reopened (`merged`), and again before
  its past is shown when it did not count for `AWAY`, also because the hub did not run (`note`).
- **The hub's own rows** (`merged`), which the central synchronizer keeps: each new pull request and each end follows
  from `hub.core_pull` or `hub.covered_pull` with the next count of the course, without a request to GitHub.

A read asks one page of 100 pull requests per request, so one point of GitHub's budget each. It takes the client and the
rules of the reader of the covered repositories (`agent_hub.pulls.covered.reader.Budget`): beside core repositories it
stops below `FLOOR` remaining points, far above where the core reader slows down, also between two pages of one
repository. Since when the budget holds the read of a repository stands in its row (`held_since`), so a page that waits
for its past names the cause and its beginning (`waits`). The same row keeps since when its reads fail, also beside a
past that is known: the course shown from it says so (KONZEPT E-101 point 3), and the next read that succeeds tells the
pages that it is over.

GitHub names the newest 100 closings and reopenings of a pull request with it. Where there are more, the read asks for
the ones before them, page by page within the same budget, until they reach back to the beginning of the window.

**Another repository under the name.** A read asks by name, and GitHub answers its ID of the repository (`github_id`).
An answer of another repository than the hub's own row names is refused. Once that row names another one than the past
was read of, the past is not known any more (`note`), and the next read starts it anew: nothing of the repository that
had the name before counts.

**Who writes.** Every transaction that writes these tables first takes the organization with a lock nobody waits for
(`lock`): a count of the course holds it for seconds, and a statement that waited for its rows would pass the time a
statement has (KONZEPT E-87). Where it is held, the reader asks again after `WAIT_SECONDS`, outside any transaction, and
the course leaves its pass (`course.run_job`). No statement of such a transaction waits longer than `ROW_WAIT_MS` for a
row either, which a hub of a release without this lock can hold during a deployment; it is tried again the same way.

**The newest question counts.** Two hubs of a deployment can read one repository at once, and the one that asked first
can finish last. So under the lock a read compares the time it asked with the stored one (`read_at`): an older answer,
failure or hold than the stored answer changes nothing and tells nobody, and so does an older failure or hold than the
stored failure. An older answer after a newer failure is kept, and so are that failure and its next try. A hold is no
result: an older failure replaces it.

Where the repository became due again after a read asked (`NOTE`, `TAKEN`, `SOON`, the next try of a failure), a
failure or a hold of that read changes nothing either. Its answer is kept, and the repository is read at once all the
same. Only another repository under the name of one whose past is known (`TAKEN`) moves the next try of a failure, which
stays said then. Where that try itself is under way when the repository counts again, it is the newest one: where it
fails too, the next comes `RETRY` later. A reopening does not make one due again that is due already: where the read
under way fails then, the next try finds the reopening.

A hold is stored only where a read waits, which is where the repository is due: neither after the answer nor during the
pause after the failure (`RETRY`) of a read that asked before it. The next read that is due says whether it is held.

**The responsible task**: where the hub keeps the pull request, that row's (`responsible_task`), as in every figure of
the page. For one that ended before the hub kept its repository, the read stores the task the platform's records, a link
or the title name, by the same rule; the title itself is not stored.

**The release pull requests** of the flow (`derive.flow_release`) count at no time, as in the page's total (ADR-1516
section 18). Where the hub keeps the pull request, the branches of that row decide; of one only GitHub names the read
stores whether it is one (`release`). A row a hub from before that column wrote does not say it: it counts until the
next read, which is asked for at once (`follow`), and one GitHub no longer names is none from then on (`UNSAID`)."""

from __future__ import annotations

import asyncio
import contextlib
import logging
import time
from collections.abc import Callable, Collection, Iterable, Iterator, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from functools import partial
from typing import Any, LiteralString, NamedTuple
from uuid import UUID

import psycopg
from psycopg.types.json import Jsonb

from agent_hub import github_access
from agent_hub.db.pool import transaction
from agent_hub.pulls import derive, frames, shown
from agent_hub.pulls.covered import repos as covered_repos
from agent_hub.pulls.covered import store as covered_store
from agent_hub.pulls.covered.reader import Budget, Refused, failure_of
from agent_hub.pulls.github_app import GitHubApp, GitHubAppError, GraphQLAnswer
from agent_hub.pulls.graphql import (
    LIFE_QUERY,
    LIVES_QUERY,
    AnswerInvalid,
    Life,
    lives_repository,
    parse_lives,
    repository_error,
    variables,
    with_older,
)

Connection = psycopg.Connection[Any]
LOG = logging.getLogger("agent_hub.pulls")
Admits = Callable[[], None]
"""Raises where the budget of GitHub holds the reader (`Reader._admits`)."""

JOB = "pulls.lives"
"""Woken by the course when GitHub is to be asked for a repository (`agent_hub.pulls.course.run_job`)."""
PASS_SECONDS = 5.0
PASS_LIMIT_SECONDS = 20.0
"""After this time a pass begins no further repository; the one it reads it reads to its end."""
WINDOW = timedelta(days=31)
"""How far back a read goes: the chart's longest window of 30 days and one more."""
AGAIN = timedelta(days=1)
RETRY = timedelta(minutes=5)
"""When a read that failed is tried again."""
AWAY = timedelta(minutes=15)
"""A repository that did not count for longer than this is read again before its past counts: what happened meanwhile
the hub may not have heard."""
NOTE_SECONDS = 60
"""How often `counted_at` moves."""
PAGES_MAX = 200
PAGE = 500
"""The pull requests one statement reads."""
WRITE = 200
"""The pull requests one statement writes."""
REMOVE = 1000
"""The pull requests one statement removes."""
WAIT_SECONDS = 0.2
STORE_TRIES = 100
"""How often a read that is complete asks for the organization: for 20 seconds. After that it stays due."""
ROW_WAIT_MS = 100
OTHER = "other_repository"
"""The failure of a read GitHub answered for another repository than the hub's own row names."""


LOCK: LiteralString = (
    "SELECT pg_catalog.pg_try_advisory_xact_lock(pg_catalog.hashtextextended('pull_course:' || %s::uuid, 0))"
)
BRIEF: LiteralString = "SELECT pg_catalog.set_config('lock_timeout', %s, true)"
HELD_BY_OTHER = (shown.Contended, psycopg.errors.LockNotAvailable)
"""What a transaction ends with where another one holds the organization (`lock`) or one of its rows."""


def lock(connection: Connection, org_id: UUID) -> None:
    """Hold the times and the course of the organization until the transaction ends; `shown.Contended` at once where
    another transaction holds them (module docstring, "Who writes")."""
    connection.execute(BRIEF, (f"{ROW_WAIT_MS}ms",))
    row = connection.execute(LOCK, (org_id,)).fetchone()
    if row is None or not row[0]:
        raise shown.Contended(str(org_id))


# ----------------------------------------------------------------------------------------------- the repositories

NOTE: LiteralString = (
    "INSERT INTO hub.pull_life_repo AS r (repo_id, org_id, due_at, counted_at)"
    " SELECT x.id, %(org)s, %(now)s, %(now)s FROM unnest(%(repos)s::uuid[]) AS x(id) ORDER BY x.id"
    " ON CONFLICT (repo_id) DO UPDATE SET counted_at = EXCLUDED.counted_at,"
    " read_at = CASE WHEN r.counted_at < %(away)s THEN NULL ELSE r.read_at END,"
    " due_at = CASE WHEN r.counted_at < %(away)s AND r.failure IS NULL THEN EXCLUDED.due_at ELSE r.due_at END,"
    " held_since = CASE WHEN r.counted_at < %(away)s THEN NULL ELSE r.held_since END"
    " WHERE r.counted_at < %(before)s"
)
"""These repositories count now. One that did not for `AWAY` is read at once, and one whose newest read failed with its
next try, as in `SOON`."""
_NAMED: LiteralString = (
    "(SELECT c.id, c.github_id FROM hub.core_repo c WHERE c.id = ANY(%(repos)s::uuid[])"
    " UNION ALL SELECT c.id, c.github_id FROM hub.covered_repo c WHERE c.id = ANY(%(repos)s::uuid[]))"
)
"""GitHub's ID of each repository as the hub's own row keeps it, null while it is not known."""
TAKEN: LiteralString = (
    "UPDATE hub.pull_life_repo r SET read_at = NULL, due_at = %(now)s FROM "
    + _NAMED
    + " x WHERE r.repo_id = x.id AND r.github_id <> x.github_id AND r.read_at IS NOT NULL"
)
"""The past of a repository whose name another one took is not known."""
NAMED_ID: LiteralString = "SELECT x.github_id FROM " + _NAMED + " x"
HOLD: LiteralString = (
    "SELECT r.github_id, r.failed_at IS NOT NULL OR r.held_since IS NOT NULL, r.read_at, r.failure IS NOT NULL,"
    " r.due_at FROM hub.pull_life_repo r WHERE r.repo_id = %s FOR NO KEY UPDATE"
)
FORGET: LiteralString = (
    "DELETE FROM hub.pull_life WHERE repo_id = %(repo)s AND number IN (SELECT l.number FROM hub.pull_life l"
    " WHERE l.repo_id = %(repo)s ORDER BY l.number LIMIT %(page)s)"
)
WAITS: LiteralString = (
    "SELECT min(r.failed_at), min(r.held_since) FROM hub.pull_life_repo r WHERE r.repo_id = ANY(%(repos)s)"
    " AND (r.read_at IS NULL OR %(known)s)"
)
READ_TIMES: LiteralString = (
    "SELECT r.repo_id, r.read_at FROM hub.pull_life_repo r WHERE r.repo_id = ANY(%s) AND r.read_at IS NOT NULL"
)
DUE: LiteralString = (
    "SELECT r.repo_id FROM hub.pull_life_repo r WHERE r.repo_id = ANY(%s) AND r.due_at <= %s"
    " ORDER BY r.read_at NULLS FIRST, r.due_at, r.repo_id"
)
SOON: LiteralString = (
    "UPDATE hub.pull_life_repo SET due_at = %(now)s WHERE repo_id = ANY(%(repos)s) AND due_at > %(now)s"
    " AND failure IS NULL"
)
"""A repository whose newest read failed waits for its next try (`RETRY`), whatever asks for it meanwhile."""
READ: LiteralString = (
    "UPDATE hub.pull_life_repo SET read_at = %(asked)s, github_id = %(github_id)s,"
    " held_since = CASE WHEN %(again)s AND held_since >= due_at THEN held_since END,"
    " due_at = CASE WHEN %(failing)s OR %(again)s THEN due_at ELSE %(due)s END,"
    " failure = CASE WHEN %(failing)s THEN failure END, failed_at = CASE WHEN %(failing)s THEN failed_at END"
    " WHERE repo_id = %(repo)s"
)
"""The repository was read. `failing`: a try that asked later failed meanwhile, which stays said and due. `again`: the
repository became due again after the read asked, and stays due; a hold of that next read stays said."""
FAILED: LiteralString = (
    "UPDATE hub.pull_life_repo SET due_at = %(due)s, failure = %(code)s, failed_at = coalesce(failed_at, %(now)s),"
    " held_since = NULL WHERE repo_id = %(repo)s AND (read_at IS NULL OR read_at <= %(asked)s)"
    " AND (failure IS NULL OR due_at <= %(due)s) AND (due_at <= %(asked)s OR due_at > %(now)s) RETURNING repo_id"
)
"""The read that asked at `asked` failed; no row where a later one succeeded or failed, or where the repository became
due again since. `due_at` is `RETRY` after `asked`, so it names the newest try that failed (`Reader.read`); a time
between `asked` and `now` is that of becoming due again, so `now` is taken under the lock (`Reader._written`)."""
HELD: LiteralString = (
    "WITH due AS (SELECT r.repo_id FROM hub.pull_life_repo r WHERE r.repo_id = ANY(%(repos)s) AND r.held_since IS NULL"
    " AND r.due_at <= %(asked)s ORDER BY r.repo_id FOR NO KEY UPDATE)"
    " UPDATE hub.pull_life_repo r SET held_since = %(now)s FROM due WHERE r.repo_id = due.repo_id RETURNING r.repo_id"
)
"""The budget holds the read of these repositories from now on; the ones it did not hold before. Only those whose read
waits: still due since before this one wanted to ask (`asked`). Every answer, every failure and whatever makes a
repository due again moves `due_at` behind that time."""


CREATED: LiteralString = (
    "SELECT c.id FROM hub.covered_repo c WHERE c.org_id = %(org)s AND c.id <> ALL(%(repos)s::uuid[])"
    " AND EXISTS (SELECT 1 FROM hub.covered_pull p WHERE p.repo_id = c.id AND p.platform)"
    " AND (c.state <> 'retired' OR NOT EXISTS (SELECT 1 FROM hub.covered_pull p WHERE p.repo_id = c.id"
    " AND p.state = 'open')) AND c.full_name <> ALL(%(core)s::text[]) AND NOT EXISTS (SELECT 1 FROM hub.core_repo r"
    " WHERE r.org_id = c.org_id AND r.full_name = c.full_name AND r.unlisted_at IS NULL AND r.coordinated)"
    " ORDER BY c.id"
)
"""The repositories the page does not count as a whole that hold a pull request the platform created, open or ended:
these pull requests alone count (`shown`, ADR-4675), at every time. None of a core repository, whose own rows hold them:
neither a coordinated one nor one of `core`, those the page shows by their core row (`_core_names`), which are the ones
read only for it."""


def whole(found: shown.Counted) -> dict[UUID, Mapping[str, Any]]:
    """The repositories of which every pull request counts now, by the ID of their row."""
    return {UUID(repo["id"]): repo for repo in found.repos if repo["current"] and not repo.get("only_created")}


def _core_names(page: shown.Counted) -> list[str]:
    """The names of the repositories the page shows by their row of `hub.core_repo`, with or without a current count."""
    return [
        str(repo["name"]).lower()
        for repo in page.repos
        if repo["id"] is not None and shown.source_of(repo) is shown.CORE
    ]


def counted(connection: Connection, org_id: UUID) -> dict[UUID, Mapping[str, Any]]:
    """The repositories the page counts as a whole now (`whole`)."""
    return whole(shown.counted(connection, org_id))


def note(connection: Connection, org_id: UUID, repos: Collection[UUID], now: datetime) -> dict[UUID, datetime]:
    """Note that these repositories count now, and say of which of them the past is known: the time of the newest read
    of each (module docstring)."""
    asked = {
        "org": org_id,
        "repos": list(repos),
        "now": now,
        "away": now - AWAY,
        "before": now - timedelta(seconds=NOTE_SECONDS),
    }
    connection.execute(NOTE, asked)
    connection.execute(TAKEN, {"repos": list(repos), "now": now})
    return dict(connection.execute(READ_TIMES, (list(repos),)).fetchall())


class Waits(NamedTuple):
    """What keeps GitHub's newest answer for a repository away, each with the longest one's beginning."""

    failed_since: datetime | None = None
    """Its read fails."""
    held_since: datetime | None = None
    """The budget of GitHub holds its read."""


def waits(connection: Connection, repos: Collection[UUID], *, known: bool) -> Waits:
    """Since when the read of a repository of `repos` fails or is held: of any of them (`known`), else only of one whose
    past is not known yet."""
    row = connection.execute(WAITS, {"repos": list(repos), "known": known}).fetchone()
    return Waits() if row is None else Waits(*row)


# ------------------------------------------------------------------------------------------------------ the lives

Owner = tuple[UUID, UUID] | None
"""The workgroup and the responsible person of a pull request's task, None without a task."""
Key = tuple[UUID, int]
"""The repository and the number of a pull request."""
Whose = tuple[UUID | None, Owner]
"""The task the read of GitHub stored for a pull request, None where the hub's own row names it, and its owner."""


class Times(NamedTuple):
    """When a pull request was open (`hub.pull_life`)."""

    created_at: datetime
    opened: tuple[datetime, ...]
    closed: tuple[datetime, ...]

    @property
    def ended_at(self) -> datetime | None:
        return self.closed[-1] if len(self.closed) == len(self.opened) else None


class Kept(NamedTuple):
    """A pull request as the hub keeps it itself."""

    created_at: datetime
    updated_at: datetime
    ended_at: datetime | None
    owner: Owner
    release: bool = False
    """A release pull request of the flow, which counts at no time."""


LIVES: LiteralString = (
    "SELECT l.number, l.created_at, l.opened, l.closed, tt.wg_id, "
    + shown.PERSON
    + ", l.task_id, l.release FROM (SELECT q.number, q.created_at, q.opened, q.closed, q.task_id, q.release"
    " FROM hub.pull_life q"
    " WHERE q.repo_id = %(repo)s AND q.number > %(after)s AND (q.ended_at IS NULL OR q.ended_at >= %(since)s)"
    " ORDER BY q.number LIMIT %(page)s) l LEFT JOIN hub.task tt ON tt.id = l.task_id ORDER BY l.number"
)


def _kept(source: shown.Source) -> LiteralString:
    """The pull requests of `source` that are open or ended since `since`, with their responsible person; none of a
    repository that had the name before (`agent_hub.pulls.covered.store.OTHER` ends those with a change of 1970)."""
    former: LiteralString = (
        "" if source is shown.CORE else " AND (q.state = 'open' OR q.platform OR q.updated_at > 'epoch'::timestamptz)"
    )
    return (
        "SELECT p.number, p.created_at, p.updated_at, p.ended_at, tt.wg_id, "
        + shown.PERSON
        + ", p.release FROM (SELECT q.number, q.created_at, q.updated_at, q.responsible_task, "
        + derive.flow_release_sql("q")
        + " AS release, CASE WHEN q.state <> 'open' THEN coalesce(q.closed_at, q.merged_at) END AS ended_at FROM "
        + source.pull
        + " q WHERE q.repo_id = %(repo)s AND q.number > %(after)s"
        " AND (q.state = 'open' OR coalesce(q.closed_at, q.merged_at) >= %(since)s)"
        + former
        + " ORDER BY q.number LIMIT %(page)s) p LEFT JOIN hub.task tt ON tt.id = p.responsible_task ORDER BY p.number"
    )


def _pages(connection: Connection, statement: LiteralString, repo: UUID, since: datetime) -> Iterator[tuple[Any, ...]]:
    """The rows of one repository, `PAGE` per statement, so that none of them is long (ADR-1191)."""
    after, more = 0, True
    while more:
        asked = {"repo": repo, "since": since, "after": after, "page": PAGE}
        found = connection.execute(statement, asked).fetchall()
        yield from found
        more = len(found) == PAGE
        after = found[-1][0] if more else after


_TASK_CORE: LiteralString = "hub.core_pull_responsible_now(v.repo_id, v.number, v.org_id, v.title)"
_SINCE: LiteralString = "(SELECT " + covered_store.SINCE + " FROM hub.covered_repo c WHERE c.id = v.repo_id)"
"""When the repository of the pull request `v` took its name."""
_TASK_COVERED: LiteralString = (
    "coalesce((SELECT q.task_id FROM hub.pull_record_pull q WHERE q.org_id = v.org_id AND q.repo = %(name)s"
    " AND q.number = v.number AND coalesce(q.registered_at, q.head_at) >= " + _SINCE + "),"
    " (SELECT k.task_id FROM hub.pr_link_pull n JOIN hub.pr_link k ON k.wg_id = n.wg_id AND k.epoch = n.epoch"
    " AND k.tag = n.tag WHERE n.repo = %(name)s AND n.number = v.number AND n.org_id = v.org_id"
    " AND n.named_at >= " + _SINCE + " ORDER BY k.created_at DESC, k.task_id LIMIT 1),"
    " (SELECT (array_agg(z.id))[1] FROM (SELECT t.id FROM hub.task t WHERE t.org_id = v.org_id AND t.id BETWEEN"
    " CASE WHEN v.title ~ '^[0-9a-f]{8} - ' THEN (left(v.title, 8) || '-0000-0000-0000-000000000000')::uuid END"
    " AND CASE WHEN v.title ~ '^[0-9a-f]{8} - ' THEN (left(v.title, 8) || '-ffff-ffff-ffff-ffffffffffff')::uuid END"
    " LIMIT 2) z HAVING count(*) = 1))"
)
"""The responsible task of a pull request `v` by the rule of its kind of repository: the function that keeps
`hub.core_pull.responsible_task`, and `agent_hub.pulls.covered.store.TASKS`, here also by a link whose pull request
ended, as those read here mostly have. As there, a record or a link from before the repository took its name is of the
repository before (`_SINCE`)."""


def _write(task: LiteralString) -> LiteralString:
    return (
        "INSERT INTO hub.pull_life AS l (repo_id, number, org_id, created_at, opened, closed, ended_at, task_id,"
        " release, stored_at) SELECT v.repo_id, v.number, v.org_id, v.created_at, v.opened, v.closed, v.ended_at, "
        + task
        + ", v.release, %(now)s FROM (SELECT %(org)s::uuid AS org_id, j.* FROM jsonb_to_recordset(%(rows)s)"
        " AS j(repo_id uuid, number integer, created_at timestamptz, opened timestamptz[], closed timestamptz[],"
        " ended_at timestamptz, title text, release boolean)) v ORDER BY v.repo_id, v.number"
        " ON CONFLICT (repo_id, number) DO UPDATE SET created_at = EXCLUDED.created_at, opened = EXCLUDED.opened,"
        " closed = EXCLUDED.closed, ended_at = EXCLUDED.ended_at, task_id = coalesce(EXCLUDED.task_id, l.task_id),"
        " release = EXCLUDED.release, stored_at = EXCLUDED.stored_at"
        " WHERE (l.created_at, l.opened, l.closed, l.release)"
        " IS DISTINCT FROM (EXCLUDED.created_at, EXCLUDED.opened, EXCLUDED.closed, EXCLUDED.release)"
        " OR coalesce(EXCLUDED.task_id, l.task_id) IS DISTINCT FROM l.task_id"
    )


UNSAID: LiteralString = (
    "UPDATE hub.pull_life SET release = false WHERE repo_id = %(repo)s AND ended_at >= %(since)s AND release IS NULL"
)
"""After a read stored what GitHub named: the ended ones since `since` that are still without a word are none GitHub
names any more, so no further read is asked for them (`follow`)."""


def _row(key: Key, times: Times, title: str | None, *, release: bool) -> dict[str, Any]:
    ended = times.ended_at
    return {
        "repo_id": str(key[0]),
        "number": key[1],
        "created_at": times.created_at.isoformat(),
        "opened": [at.isoformat() for at in times.opened],
        "closed": [at.isoformat() for at in times.closed],
        "ended_at": None if ended is None else ended.isoformat(),
        "title": title,
        "release": release,
    }


def _store(connection: Connection, statement: LiteralString, rows: Sequence[Mapping[str, Any]], **asked: Any) -> None:
    for start in range(0, len(rows), WRITE):
        connection.execute(statement, {**asked, "rows": Jsonb(rows[start : start + WRITE])})


SECOND = timedelta(seconds=1)
"""GitHub names every time in whole seconds: what happened at a time it names can lie up to this much after it."""


def _alone(times: Times, kept: Kept) -> Times:
    """`merged` where GitHub names no times: the row is the only source, so the pull request is open exactly when the
    row is, also where it ended and was reopened within one second."""
    last, ended = times.ended_at, kept.ended_at
    if last is None and ended is not None:
        return times._replace(closed=(*times.closed, max(ended, times.opened[-1])))
    if last is not None and ended is None:
        return times._replace(opened=(*times.opened, max(kept.updated_at, last)))
    return times


def merged(times: Times | None, kept: Kept, read_at: datetime | None) -> tuple[Times, bool]:
    """The times of a pull request with what the hub's own row says since GitHub was last asked for its repository
    (`read_at`, None where it was not: `_alone`), and whether GitHub is to be asked again, since the row alone does not
    name them all. An event in the second GitHub was asked in may be missing in its answer, so it counts as one since
    then (`SECOND`).

    - A new one is open since its creation, up to its end.
    - One that ended ends with the row's time.
    - A reopened one is open again since the row's last change, until GitHub names the exact time. So is one the hub did
      not know though it is older than that read: it had ended before the window.
    - One that was reopened and ended again keeps its times until GitHub names the others.
    - An end before the reopening GitHub named last, or at the end before it, is that one: the row has not heard of the
      reopening yet, also where both happened in one second.
    - A last change in the second of the end is the end or a reopening right after it, which the row does not tell
      apart: GitHub's answer holds where it was asked later, else the row, until GitHub is asked again.
    - One the platform created is first known with the time of its registration (ADR-4675); GitHub's earlier creation
      replaces it."""
    ended = kept.ended_at
    changed = read_at is not None and kept.updated_at + SECOND > read_at
    if times is None:
        start = kept.created_at
        unknown = read_at is not None and changed and start + SECOND <= read_at
        if unknown:
            start = kept.updated_at if ended is None else min(kept.updated_at, ended)
        closed = () if ended is None else (max(ended, start),)
        return Times(kept.created_at, (start,), closed), unknown
    if kept.created_at < times.created_at == times.opened[0]:
        times = Times(kept.created_at, (kept.created_at, *times.opened[1:]), times.closed)
    last = times.ended_at
    if read_at is None or (last is None and ended is None):
        return _alone(times, kept), False
    if last is None:
        assert ended is not None  # both None returned above
        if times.closed and (ended <= times.closed[-1] or ended < times.opened[-1]):
            return times, ended + SECOND > read_at  # in that second it may have ended once more
        return times._replace(closed=(*times.closed, max(ended, times.opened[-1]))), False
    if ended is None and (kept.updated_at > last or (kept.updated_at == last and changed)):
        return times._replace(opened=(*times.opened, kept.updated_at)), changed
    return times, ended is not None and ended > last and changed


@dataclass(frozen=True)
class Open:
    """The times a pull request was open, and whose it is."""

    times: Times
    owner: Owner


class Past(NamedTuple):
    """What `follow` found."""

    pulls: list[Open]
    asks: bool
    """GitHub is to be asked again now for a repository: its pull request was reopened (`merged`), or nobody said yet
    whether one that ended is a release (module docstring)."""
    ended: dict[Key, Whose]
    """Whose the counted ones are that are not open now."""


def follow(
    connection: Connection,
    org_id: UUID,
    page: shown.Counted,
    read: Mapping[UUID, datetime],
    since: datetime,
    *,
    now: datetime,
) -> Past:
    """Every pull request of the repositories `page` counts as a whole (`whole`) that was open at some time since
    `since` and is no release of the flow, after what the hub's own rows say of them was stored (`merged`). `read` is
    the time of the newest read of each repository (`note`).

    One GitHub answered as open that the hub does not keep as open or ended since is left out: it is in no figure of the
    page either. Of any other repository the pull requests the platform created count (`CREATED`), from the hub's own
    rows alone: its reader asks GitHub for each of them."""
    lives: dict[Key, tuple[Times, Whose, bool | None]] = {}
    kept: dict[Key, Kept] = {}
    repos = whole(page)
    asked = {"org": org_id, "repos": list(repos), "core": _core_names(page)}
    others = [row[0] for row in connection.execute(CREATED, asked).fetchall()]
    sources = {repo: shown.source_of(entry) for repo, entry in repos.items()} | dict.fromkeys(others, shown.CREATED)
    for repo, source in sources.items():
        for number, created, opened, closed, wg, person, task, release in _pages(connection, LIVES, repo, since):
            times = Times(created, tuple(opened), tuple(closed))
            lives[repo, number] = times, (task, None if wg is None else (wg, person)), release
        for number, created, updated, end, wg, person, release in _pages(connection, _kept(source), repo, since):
            kept[repo, number] = Kept(created, updated, end, None if wg is None else (wg, person), release)
    lives = {key: life for key, life in lives.items() if key[0] in repos or key in kept}
    found: list[Open] = []
    ended: dict[Key, Whose] = {}
    changed: list[dict[str, Any]] = []
    again: set[UUID] = set()
    for key, row in kept.items():
        before = lives[key][0] if key in lives else None
        times, unsure = merged(before, row, read.get(key[0]))
        if times != before:
            changed.append(_row(key, times, None, release=row.release))
        if unsure:
            again.add(key[0])
        if row.release:
            continue
        found.append(Open(times, row.owner))
        if times.ended_at is not None:
            ended[key] = None, row.owner
    for key, (times, whose, release) in lives.items():
        if key in kept or times.ended_at is None or release:
            continue
        if release is None:
            again.add(key[0])
        found.append(Open(times, whose[1]))
        ended[key] = whose
    if again:  # before the pull requests: the order of the rows (module docstring)
        connection.execute(SOON, {"repos": sorted(again), "now": now})
    _store(connection, _write("NULL::uuid"), changed, org=org_id, now=now)
    return Past(found, bool(again), ended)


# ----------------------------------------------------------------------------------------------- the read of GitHub


@dataclass
class Reader:
    """The reader of one hub process."""

    app: GitHubApp
    scope: github_access.Scope
    monotonic: Any = time.monotonic

    async def run(self, context: Any) -> int:
        """One pass: the repositories that are due, those whose past is not known first; how many were read."""
        ends, began = self.monotonic() + PASS_LIMIT_SECONDS, context.clock()
        self.scope.refresh_installed()
        with transaction(context.pool) as connection:
            repos = counted(connection, UUID(self.scope.org_id))
            due = [row[0] for row in connection.execute(DUE, (list(repos), began)).fetchall()]
            listed = connection.execute(covered_repos.LISTED, (self.scope.org_id,)).fetchall()
        budget = Budget.of(self.app, [str(name) for name, _github_id in listed])
        done = 0
        held: list[UUID] = []
        for repo in due:
            name = str(repos[repo]["name"]).lower()
            if self.monotonic() >= ends:
                break
            if not self.scope.reaches(name):
                continue
            if not budget.admits(name, context.clock()):
                held.append(repo)
                continue
            admits = partial(self._admits, context, budget, name)
            done += await self._guarded(context, repo, name, shown.source_of(repos[repo]), admits=admits)
        with contextlib.suppress(shown.Contended):  # the repositories stay due, so the next pass keeps it
            await self._hold(context, held, began)
        return done

    async def _written[T](self, context: Any, write: Callable[[Connection], T]) -> T:
        """`write` in a transaction that holds the organization (`lock`); `shown.Contended` where it was held all the
        time (`STORE_TRIES`). The wait holds no connection and no row."""
        for _try in range(STORE_TRIES):
            try:
                with transaction(context.pool) as connection:
                    lock(connection, UUID(self.scope.org_id))
                    return write(connection)
            except HELD_BY_OTHER:
                await asyncio.sleep(WAIT_SECONDS)
        raise shown.Contended(self.scope.org_id)

    async def _hold(self, context: Any, repos: Collection[UUID], asked: datetime) -> None:
        """Keep since when the budget holds the read of those `repos` whose read waits (`HELD`), and tell the pages when
        that is new. `asked` is when the reads began."""
        if not repos:
            return
        held = {"repos": list(repos), "now": context.clock(), "asked": asked}
        if await self._written(context, lambda connection: connection.execute(HELD, held).fetchall()):
            frames.send([self.scope.org_id])

    @staticmethod
    def _admits(context: Any, budget: Budget, name: str) -> None:
        """Before each further page of a repository: a hold where the budget has no point left for it."""
        if not budget.admits(name, context.clock()):
            raise GitHubAppError("throttled")

    async def _guarded(self, context: Any, repo: UUID, name: str, source: shown.Source, *, admits: Admits) -> int:
        """Read one repository; 1 when it was stored. One whose organization was held all the time stays due."""
        try:
            return await self._tried(context, repo, name, source, admits=admits)
        except shown.Contended:
            LOG.warning("pulls.lives repo=%s waits: its organization is being counted", repo)
            return 0

    async def _tried(self, context: Any, repo: UUID, name: str, source: shown.Source, *, admits: Admits) -> int:
        """`_guarded` while nobody holds the organization. A hold of the budget leaves the repository due (`_hold`); any
        other failure is kept with it, told to the pages and tried again after `RETRY`. The read that ends a failure or
        a hold is told to them as well, whether or not it changes their chart. One that finished after a later one
        leaves what that one stored as it is (module docstring)."""
        asked = context.clock()
        try:
            over = await self.read(context, repo, name, source, admits=admits, asked=asked)
            if over is None:
                return 0
            frames.tell([UUID(self.scope.org_id)], frames.READ)
            if over:
                frames.send([self.scope.org_id])
            return 1
        except shown.Contended:
            raise
        except Refused as refusal:
            code: str | None = str(refusal)
        except Exception as error:
            code = failure_of(error)
        if code is None:
            await self._hold(context, [repo], asked)
            return 0
        LOG.warning("pulls.lives repo=%s failed: %s", repo, code)
        failed = {"due": asked + RETRY, "code": code, "repo": repo, "asked": asked}
        if await self._written(
            context, lambda connection: connection.execute(FAILED, failed | {"now": context.clock()}).fetchall()
        ):
            frames.send([self.scope.org_id])
        return 0

    async def read(
        self, context: Any, repo: UUID, name: str, source: shown.Source, *, admits: Admits, asked: datetime
    ) -> bool | None:
        """Read and store the repository's pull requests changed within `WINDOW` before `asked`, which is now; `admits`
        raises where no further page may be asked for. Those of another repository that had the name before are removed
        (module docstring). Whether this ends a failure or a hold; None where a read that asked later is stored."""
        github_id, found = await self._lives(name, asked - WINDOW, admits)
        rows = [
            _row(
                (repo, life.number),
                Times(life.created_at, *life.spans),
                life.title,
                release=derive.flow_release(life.base, life.head),
            )
            for _number, life in sorted(found.items())
        ]
        task = _TASK_CORE if source is shown.CORE else _TASK_COVERED

        def write(connection: Connection) -> bool | None:
            row = connection.execute(HOLD, (repo,)).fetchone() or (None, False, None, False, asked)
            read_of, over, read_at, failed, due_at = row
            if read_at is not None and read_at > asked:
                return None
            now = context.clock()
            again = asked < due_at <= now
            other = not covered_store.same(read_of, github_id)
            # the try that failed asked later (`FAILED`), or may have, where `TAKEN` moved its next try
            failing = failed and (due_at - RETRY > asked or (again and other))
            named = connection.execute(NAMED_ID, {"repos": [repo]}).fetchone()
            if named is not None and not covered_store.same(named[0], github_id):
                raise Refused(OTHER)
            if other:
                forget(connection, repo)
            _store(connection, _write(task), rows, org=self.scope.org_id, now=now, name=name)
            connection.execute(UNSAID, {"repo": repo, "since": asked - WINDOW})
            values = {"asked": asked, "due": asked + AGAIN, "github_id": github_id, "repo": repo}
            connection.execute(READ, values | {"failing": failing, "again": again})
            return bool(over) and not failing

        return await self._written(context, write)

    async def _lives(self, name: str, since: datetime, admits: Admits) -> tuple[int, dict[int, Life]]:
        """GitHub's ID of the repository and its pull requests changed since `since`, by their number. One that changes
        while the pages are read moves to the first page, so after several pages that one is read once more."""
        found: dict[int, Life] = {}
        answered: set[int] = set()
        cursor: str | None = None
        for page in range(PAGES_MAX):
            if page > 0:
                admits()
            github_id, lives, cursor = await self._page(name, cursor)
            answered.add(github_id)
            found |= await self._whole(name, _since(lives, since), since, admits, answered)
            if cursor is None or lives[-1].updated_at < since:
                if page > 0:
                    admits()
                    github_id, lives, _cursor = await self._page(name, None)
                    answered.add(github_id)
                    found |= await self._whole(name, _since(lives, since), since, admits, answered)
                if len(answered) > 1:
                    raise Refused(OTHER)
                return github_id, found
        raise AnswerInvalid("pages")

    async def _whole(
        self, name: str, lives: Mapping[int, Life], since: datetime, admits: Admits, answered: set[int]
    ) -> dict[int, Life]:
        """`lives` with every event since `since`: of one with more than GitHub named at once the ones before them, each
        request admitted like a page. `answered` gets GitHub's ID of the repository of each answer."""
        found = dict(lives)
        for number, life in lives.items():
            for _page in range(PAGES_MAX):
                if life.reaches(since):
                    break
                admits()
                answer = await self._ask(LIFE_QUERY, name, number=number, cursor=life.older)
                answered.add(lives_repository(answer))
                life = with_older(life, answer)  # noqa: PLW2901 - the same one with more of its events
            else:
                raise AnswerInvalid("events")
            found[number] = life
        return found

    async def _page(self, name: str, cursor: str | None) -> tuple[int, tuple[Life, ...], str | None]:
        answer = await self._ask(LIVES_QUERY, name, cursor=cursor)
        lives, following = parse_lives(answer)
        return lives_repository(answer), lives, following if lives else None

    async def _ask(self, query: str, name: str, **values: Any) -> GraphQLAnswer:
        """GitHub's answer for the repository; `Refused` where it does not answer for it."""
        owner, _, short = name.partition("/")
        answer = await self.app.graphql(query, variables(owner, short, **values))
        error = repository_error(answer)
        if error is not None:
            raise Refused(error)
        return answer


def forget(connection: Connection, repo: UUID) -> None:
    """Remove the stored times of the repository, `REMOVE` pull requests per statement."""
    asked = {"repo": repo, "page": REMOVE}
    while connection.execute(FORGET, asked).rowcount == REMOVE:
        pass


def _since(lives: Iterable[Life], since: datetime) -> dict[int, Life]:
    return {life.number: life for life in lives if life.updated_at >= since}


@dataclass
class _State:
    """The reader and the event loop of this hub process (the client's token and lock belong to one loop)."""

    reader: Reader | None = None
    loop: asyncio.AbstractEventLoop = field(default_factory=asyncio.new_event_loop)


STATE = _State()


def reader_of(context: Any) -> Reader | None:
    """The reader of this process, made with the first client there is (`agent_hub.pulls.covered.reader.reader_of`)."""
    if STATE.reader is None:
        app, scope = github_access.covered_client_for(context.config), github_access.scope_of(context)
        if app is not None and scope is not None:
            STATE.reader = Reader(app, scope)
    return STATE.reader


def run_job(context: Any) -> int:
    """The job `pulls.lives`: one pass."""
    reader = reader_of(context)
    return 0 if reader is None else STATE.loop.run_until_complete(reader.run(context))
