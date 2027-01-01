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
stops below `FLOOR` remaining points, far above where the core reader slows down.

**The responsible task**: where the hub keeps the pull request, that row's (`responsible_task`), as in every figure of
the page. For one that ended before the hub kept its repository, the read stores the task the platform's records, a link
or the title name, by the same rule; the title itself is not stored."""

from __future__ import annotations

import asyncio
import logging
import time
from collections.abc import Collection, Iterable, Iterator, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Any, LiteralString, NamedTuple
from uuid import UUID

import psycopg
from psycopg.types.json import Jsonb

from agent_hub import github_access
from agent_hub.db.pool import transaction
from agent_hub.jobs import wake
from agent_hub.pulls import frames, shown
from agent_hub.pulls.covered import repos as covered_repos
from agent_hub.pulls.covered.reader import Budget, Refused, failure_of
from agent_hub.pulls.github_app import GitHubApp
from agent_hub.pulls.graphql import LIVES_QUERY, AnswerInvalid, Life, parse_lives, repository_error, variables

Connection = psycopg.Connection[Any]
LOG = logging.getLogger("agent_hub.pulls")

JOB = "pulls.lives"
"""Woken by the course when it lacks the past of a repository (`agent_hub.pulls.course.run_job`)."""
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


# ----------------------------------------------------------------------------------------------- the repositories

NOTE: LiteralString = (
    "INSERT INTO hub.pull_life_repo AS r (repo_id, org_id, due_at, counted_at)"
    " SELECT x.id, %(org)s, %(now)s, %(now)s FROM unnest(%(repos)s::uuid[]) AS x(id) ORDER BY x.id"
    " ON CONFLICT (repo_id) DO UPDATE SET counted_at = EXCLUDED.counted_at,"
    " read_at = CASE WHEN r.counted_at < %(away)s THEN NULL ELSE r.read_at END,"
    " due_at = CASE WHEN r.counted_at < %(away)s THEN EXCLUDED.due_at ELSE r.due_at END"
    " WHERE r.counted_at < %(before)s"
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
)
READ: LiteralString = "UPDATE hub.pull_life_repo SET read_at = %s, due_at = %s, failure = NULL WHERE repo_id = %s"
FAILED: LiteralString = "UPDATE hub.pull_life_repo SET due_at = %s, failure = %s WHERE repo_id = %s"


CREATED: LiteralString = (
    "SELECT c.id FROM hub.covered_repo c WHERE c.org_id = %(org)s AND c.id <> ALL(%(repos)s::uuid[])"
    " AND EXISTS (SELECT 1 FROM hub.covered_pull p WHERE p.repo_id = c.id AND p.platform)"
    " AND (c.state <> 'retired' OR NOT EXISTS (SELECT 1 FROM hub.covered_pull p WHERE p.repo_id = c.id"
    " AND p.state = 'open')) AND NOT EXISTS (SELECT 1 FROM hub.core_repo r WHERE r.org_id = c.org_id"
    " AND r.full_name = c.full_name AND r.unlisted_at IS NULL) ORDER BY c.id"
)
"""The repositories the page does not count as a whole that hold a pull request the platform created, open or ended:
these pull requests alone count (`shown`, ADR-4675), at every time."""


def whole(found: shown.Counted) -> dict[UUID, Mapping[str, Any]]:
    """The repositories of which every pull request counts now, by the ID of their row."""
    return {UUID(repo["id"]): repo for repo in found.repos if repo["current"] and not repo.get("only_created")}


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
    return dict(connection.execute(READ_TIMES, (list(repos),)).fetchall())


# ------------------------------------------------------------------------------------------------------ the lives

Owner = tuple[UUID, UUID] | None
"""The workgroup and the responsible person of a pull request's task, None without a task."""
Key = tuple[UUID, int]
"""The repository and the number of a pull request."""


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


LIVES: LiteralString = (
    "SELECT l.number, l.created_at, l.opened, l.closed, tt.wg_id, "
    + shown.PERSON
    + " FROM (SELECT q.number, q.created_at, q.opened, q.closed, q.task_id FROM hub.pull_life q"
    " WHERE q.repo_id = %(repo)s AND q.number > %(after)s AND (q.ended_at IS NULL OR q.ended_at >= %(since)s)"
    " ORDER BY q.number LIMIT %(page)s) l LEFT JOIN hub.task tt ON tt.id = l.task_id ORDER BY l.number"
)


def _kept(source: shown.Source) -> LiteralString:
    """The pull requests of `source` that are open or ended since `since`, with their responsible person."""
    return (
        "SELECT p.number, p.created_at, p.updated_at, p.ended_at, tt.wg_id, "
        + shown.PERSON
        + " FROM (SELECT q.number, q.created_at, q.updated_at, q.responsible_task,"
        " CASE WHEN q.state <> 'open' THEN coalesce(q.closed_at, q.merged_at) END AS ended_at FROM "
        + source.pull
        + " q WHERE q.repo_id = %(repo)s AND q.number > %(after)s"
        " AND (q.state = 'open' OR coalesce(q.closed_at, q.merged_at) >= %(since)s)"
        " ORDER BY q.number LIMIT %(page)s) p LEFT JOIN hub.task tt ON tt.id = p.responsible_task ORDER BY p.number"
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
_TASK_COVERED: LiteralString = (
    "coalesce((SELECT q.task_id FROM hub.pull_record_pull q WHERE q.org_id = v.org_id AND q.repo = %(name)s"
    " AND q.number = v.number),"
    " (SELECT k.task_id FROM hub.pr_link_pull n JOIN hub.pr_link k ON k.wg_id = n.wg_id AND k.epoch = n.epoch"
    " AND k.tag = n.tag WHERE n.repo = %(name)s AND n.number = v.number AND n.org_id = v.org_id"
    " ORDER BY k.created_at DESC, k.task_id LIMIT 1),"
    " (SELECT (array_agg(z.id))[1] FROM (SELECT t.id FROM hub.task t WHERE t.org_id = v.org_id AND t.id BETWEEN"
    " CASE WHEN v.title ~ '^[0-9a-f]{8} - ' THEN (left(v.title, 8) || '-0000-0000-0000-000000000000')::uuid END"
    " AND CASE WHEN v.title ~ '^[0-9a-f]{8} - ' THEN (left(v.title, 8) || '-ffff-ffff-ffff-ffffffffffff')::uuid END"
    " LIMIT 2) z HAVING count(*) = 1))"
)
"""The responsible task of a pull request `v` by the rule of its kind of repository: the function that keeps
`hub.core_pull.responsible_task`, and `agent_hub.pulls.covered.store.TASKS`, here also by a link whose pull request
ended, as those read here mostly have."""


def _write(task: LiteralString) -> LiteralString:
    return (
        "INSERT INTO hub.pull_life AS l (repo_id, number, org_id, created_at, opened, closed, ended_at, task_id,"
        " stored_at) SELECT v.repo_id, v.number, v.org_id, v.created_at, v.opened, v.closed, v.ended_at, "
        + task
        + ", %(now)s FROM (SELECT %(org)s::uuid AS org_id, j.* FROM jsonb_to_recordset(%(rows)s) AS j(repo_id uuid,"
        " number integer, created_at timestamptz, opened timestamptz[], closed timestamptz[], ended_at timestamptz,"
        " title text)) v ORDER BY v.repo_id, v.number"
        " ON CONFLICT (repo_id, number) DO UPDATE SET created_at = EXCLUDED.created_at, opened = EXCLUDED.opened,"
        " closed = EXCLUDED.closed, ended_at = EXCLUDED.ended_at, task_id = coalesce(EXCLUDED.task_id, l.task_id),"
        " stored_at = EXCLUDED.stored_at WHERE (l.created_at, l.opened, l.closed) IS DISTINCT FROM"
        " (EXCLUDED.created_at, EXCLUDED.opened, EXCLUDED.closed)"
        " OR coalesce(EXCLUDED.task_id, l.task_id) IS DISTINCT FROM l.task_id"
    )


def _row(key: Key, times: Times, title: str | None) -> dict[str, Any]:
    ended = times.ended_at
    return {
        "repo_id": str(key[0]),
        "number": key[1],
        "created_at": times.created_at.isoformat(),
        "opened": [at.isoformat() for at in times.opened],
        "closed": [at.isoformat() for at in times.closed],
        "ended_at": None if ended is None else ended.isoformat(),
        "title": title,
    }


def _store(connection: Connection, statement: LiteralString, rows: Sequence[Mapping[str, Any]], **asked: Any) -> None:
    for start in range(0, len(rows), WRITE):
        connection.execute(statement, {**asked, "rows": Jsonb(rows[start : start + WRITE])})


def merged(times: Times | None, kept: Kept, read_at: datetime) -> tuple[Times, bool]:
    """The times of a pull request with what the hub's own row says since GitHub was last asked for its repository
    (`read_at`), and whether GitHub is to be asked again, since the row alone does not name them all.

    - A new one is open since its creation, up to its end.
    - One that ended ends with the row's time.
    - A reopened one is open again since the row's last change, until GitHub names the exact time. So is one the hub did
      not know though it is older than that read: it had ended before the window.
    - One that was reopened and ended again keeps its times until GitHub names the others.
    - One the platform created is first known with the time of its registration (ADR-4675); GitHub's earlier creation
      replaces it."""
    ended = kept.ended_at
    changed = kept.updated_at > read_at
    if times is None:
        start = kept.created_at
        unknown = changed and start < read_at
        if unknown:
            start = kept.updated_at if ended is None else min(kept.updated_at, ended)
        closed = () if ended is None else (max(ended, start),)
        return Times(kept.created_at, (start,), closed), unknown
    if kept.created_at < times.created_at == times.opened[0]:
        times = Times(kept.created_at, (kept.created_at, *times.opened[1:]), times.closed)
    last = times.ended_at
    if last is None:
        return (times if ended is None else times._replace(closed=(*times.closed, max(ended, times.opened[-1])))), False
    if ended is None and kept.updated_at > last:
        return times._replace(opened=(*times.opened, kept.updated_at)), changed
    return times, ended is not None and ended > last and changed


@dataclass(frozen=True)
class Open:
    """The times a pull request was open, and whose it is."""

    times: Times
    owner: Owner


def follow(
    connection: Connection,
    org_id: UUID,
    repos: Mapping[UUID, Mapping[str, Any]],
    read: Mapping[UUID, datetime],
    since: datetime,
    *,
    now: datetime,
) -> list[Open]:
    """Every pull request of `repos` that was open at some time since `since`, after what the hub's own rows say of them
    was stored (`merged`). `read` is the time of the newest read of each repository (`note`).

    One GitHub answered as open that the hub does not keep as open or ended since is left out: it is in no figure of the
    page either. Of any other repository the pull requests the platform created count (`CREATED`), from the hub's own
    rows alone: its reader asks GitHub for each of them."""
    lives: dict[Key, tuple[Times, Owner]] = {}
    kept: dict[Key, Kept] = {}
    others = [row[0] for row in connection.execute(CREATED, {"org": org_id, "repos": list(repos)}).fetchall()]
    sources = {repo: shown.source_of(entry) for repo, entry in repos.items()} | dict.fromkeys(others, shown.CREATED)
    for repo, source in sources.items():
        for number, created, opened, closed, wg, person in _pages(connection, LIVES, repo, since):
            times = Times(created, tuple(opened), tuple(closed))
            lives[repo, number] = times, None if wg is None else (wg, person)
        for number, created, updated, ended, wg, person in _pages(connection, _kept(source), repo, since):
            kept[repo, number] = Kept(created, updated, ended, None if wg is None else (wg, person))
    lives = {key: life for key, life in lives.items() if key[0] in repos or key in kept}
    found: list[Open] = []
    changed: list[dict[str, Any]] = []
    again: set[UUID] = set()
    for key, row in kept.items():
        before = lives[key][0] if key in lives else None
        times, unsure = merged(before, row, read.get(key[0], now))
        if times != before:
            changed.append(_row(key, times, None))
        if unsure:
            again.add(key[0])
        found.append(Open(times, row.owner))
    found += [Open(times, owner) for key, (times, owner) in lives.items() if key not in kept and times.ended_at]
    _store(connection, _write("NULL::uuid"), changed, org=org_id, now=now)
    if again:
        connection.execute(SOON, {"repos": sorted(again), "now": now})
    return found


# ----------------------------------------------------------------------------------------------- the read of GitHub


@dataclass
class Reader:
    """The reader of one hub process."""

    app: GitHubApp
    scope: github_access.Scope
    monotonic: Any = time.monotonic

    async def run(self, context: Any) -> int:
        """One pass: the repositories that are due, those whose past is not known first; how many were read."""
        ends = self.monotonic() + PASS_LIMIT_SECONDS
        self.scope.refresh_installed()
        with transaction(context.pool) as connection:
            repos = counted(connection, UUID(self.scope.org_id))
            due = [row[0] for row in connection.execute(DUE, (list(repos), context.clock())).fetchall()]
            listed = connection.execute(covered_repos.LISTED, (self.scope.org_id,)).fetchall()
        budget = Budget.of(self.app, [str(name) for name, _github_id in listed])
        done = 0
        for repo in due:
            name = str(repos[repo]["name"]).lower()
            if self.monotonic() >= ends:
                break
            if self.scope.reaches(name) and budget.admits(name, context.clock()):
                done += await self._guarded(context, repo, name, shown.source_of(repos[repo]))
        return done

    async def _guarded(self, context: Any, repo: UUID, name: str, source: shown.Source) -> int:
        """Read one repository; 1 when it was stored. A hold of the budget leaves it due; any other failure is kept with
        it and tried again after `RETRY`."""
        try:
            await self.read(context, repo, name, source)
            wake(frames.COURSE)
            return 1
        except Refused as refusal:
            code: str | None = str(refusal)
        except Exception as error:
            code = failure_of(error)
        if code is not None:
            LOG.warning("pulls.lives repo=%s failed: %s", repo, code)
            with transaction(context.pool) as connection:
                connection.execute(FAILED, (context.clock() + RETRY, code, repo))
        return 0

    async def read(self, context: Any, repo: UUID, name: str, source: shown.Source) -> None:
        """Read and store the repository's pull requests changed within `WINDOW`."""
        asked = context.clock()
        found = await self._lives(name, asked - WINDOW)
        rows = [
            _row((repo, life.number), Times(life.created_at, life.opened, life.closed), life.title)
            for life in found.values()
        ]
        task = _TASK_CORE if source is shown.CORE else _TASK_COVERED
        with transaction(context.pool) as connection:
            _store(connection, _write(task), rows, org=self.scope.org_id, now=context.clock(), name=name)
            connection.execute(READ, (asked, asked + AGAIN, repo))

    async def _lives(self, name: str, since: datetime) -> dict[int, Life]:
        """The pull requests changed since `since`, by their number. One that changes while the pages are read moves to
        the first page, so after several pages that one is read once more."""
        found: dict[int, Life] = {}
        cursor: str | None = None
        for page in range(PAGES_MAX):
            lives, cursor = await self._page(name, cursor)
            found |= _since(lives, since)
            if cursor is None or lives[-1].updated_at < since:
                if page > 0:
                    found |= _since((await self._page(name, None))[0], since)
                return found
        raise AnswerInvalid("pages")

    async def _page(self, name: str, cursor: str | None) -> tuple[tuple[Life, ...], str | None]:
        owner, _, short = name.partition("/")
        answer = await self.app.graphql(LIVES_QUERY, variables(owner, short, cursor=cursor))
        error = repository_error(answer)
        if error is not None:
            raise Refused(error)
        lives, following = parse_lives(answer)
        return lives, following if lives else None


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
