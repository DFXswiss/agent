"""One page of the tasks that took part in a pull request, newest first (contracts/changes/LISTS-TOOK-PART.md).

`GET /v1/workgroups/{wg}/pr-involvement/{epoch}/{tag}` and `GET /v1/me/pr-involvement` with `before` or `limit`; without
them both answer as before (`agent_hub.contexts.involvement`, `agent_hub.contexts.who`).

A pull request has a tag under each key epoch of a workgroup, and the hub cannot see from the tags which belong together
(`agent_hub.contexts.same`). So the list is that of all places one request names: a task that took part under several
epochs is one entry and counts once, which no sum of the answers of single tags could say.

- **Order:** the time a task last took part (its newest involvement row, or its link), newest first, then its ID. A
  task that takes part again between two pages moves to the front: it is missing on the later pages until the list is
  read again. Every other task keeps its place. `sort=oldest` is the same order the other way round
  (contracts/changes/LISTS-TOOK-PART-SORT.md): there such a task moves to the end, so it stands once more on a later
  page. The hub has no order by title or person: it knows both only sealed.
- **Stored** (KONZEPT E-101, migration `20270102011538_pr_task_part`): `hub.pr_task_part` holds each task of a place
  with that time, `hub.pr_part_total` the number of them, both kept by the triggers of the rows and the links at the
  commit of every change. Of one place, or when only one of the named places has tasks, a page is a range of the index
  `pr_task_part_order` in either direction, and `total` the stored number, however large it is.
- **Several places with tasks:** devices name the tags that are one pull request (`agent_hub.contexts.same`). Of these
  `hub.pr_same_part` and `hub.pr_same_total` hold the same as of one place, each task once with its newest time, kept by
  the triggers of migration `20270102100010_pr_same_part`. They answer when the places with tasks that the request names
  are exactly those of one such pull request. So whoever holds the keys of some epochs alone gets no number of the
  others, and a wrong naming changes no answer.
- **Places nobody named as one** pull request, such as those of several workgroups, have no stored number: `total` is
  null, and the hub counts nothing. The list is still whole: a page selects the newest of the stored rows of each task
  and of these the ones behind the cursor. The first page, newest first, needs only as many of the newest rows of each
  place as it holds, and one more: a row left out has that many newer tasks before it under its own place. Every other
  page reads all stored rows of the places once, for a row behind the cursor does not say that its task has a newer one.
- **Page:** `involved` holds rows of the page's tasks only, oldest first: of each task at most `ROWS_MAX`, those that
  changed or judged the pull request before the mere reads (`read`), newest first, chosen from its `ROWS_READ` newest
  under each place; `truncated` says that rows of these tasks are missing. `sessions` are the `SESSIONS_MAX` oldest of
  a task and every one a listed row names. `tasks_truncated` is false: what follows is said by `next_before`.
- `link` stands on every page, because a link is an entry of its task too.
- **Reviews:** a page does not hold every review, so the hub says what follows from all of them: `review` of a row with
  the role `reviewed` is the number of its reviewing session within the task (a session's verdict and its comment are
  one review), and `first_review_at` the time of the first review of the pull request, null without one. They are read
  oldest first from the partial index `pr_involvement_reviewed`, at most `REVIEWS_READ` of each place; a review behind
  that bound has no number, never a wrong one.
- **Made** (`made=1`): who answers for the pull request may have taken part long before the tasks of the page, so a
  client that asks for it gets, whatever the page, `made`: the `MADE_MAX` oldest rows of all named places in which a
  session created or adopted the pull request (partial index `pr_involvement_made`), each with its place. The hub does
  not decide who made it, for it cannot verify a row: the client takes the oldest one that opens. With it `limit=0` asks
  for no task at all: a client with more epochs than one request takes has its ten tasks from the first requests and
  still needs the links and `made` of the others.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime
from typing import Any
from uuid import UUID

import psycopg

from agent_hub.contexts import involvement
from agent_hub.crypto.encoding import format_time
from agent_hub.crypto.ids import UUID7_RE
from agent_hub.errors import HubError
from agent_hub.events import paging
from agent_hub.models.names import label_sql

Connection = psycopg.Connection[Any]
Place = involvement.Place
PAGE_DEFAULT = 10
PAGE_MAX = 20
ROWS_READ = 100
ROWS_MAX = 10
SESSIONS_MAX = 20
REVIEWS_READ = 1000
MADE_MAX = 10

_OF_PLACE = "i.wg_id = p.wg_id AND i.epoch = p.epoch AND i.tag = p.tag"
_TOTALS = (
    "SELECT i.wg_id, i.epoch, i.tag, i.tasks, s.same_epoch, s.same_tag"
    " FROM unnest(%s::uuid[], %s::integer[], %s::text[]) AS p(wg_id, epoch, tag)"
    f" JOIN hub.pr_part_total i ON {_OF_PLACE}"
    " LEFT JOIN hub.pr_same_tag s ON s.wg_id = i.wg_id AND s.epoch = i.epoch AND s.tag = i.tag"
)
"""The named places that have tasks, each with their stored number and the tag that stands for their pull request."""
_WHOLE = (
    "SELECT t.tasks FROM hub.pr_same_total t WHERE t.wg_id = %s AND t.epoch = %s AND t.tag = %s AND %s = ("
    "SELECT count(*) FROM hub.pr_same_tag s JOIN hub.pr_part_total i ON i.wg_id = s.wg_id AND i.epoch = s.epoch"
    " AND i.tag = s.tag WHERE s.wg_id = t.wg_id AND s.same_epoch = t.epoch AND s.same_tag = t.tag)"
)
"""The stored number of a pull request that has tasks under exactly so many places: those the request names."""
_PAGE = (
    "SELECT i.at, i.task_id FROM hub.{table} i WHERE i.wg_id = %s AND i.epoch = %s AND i.tag = %s{behind}"
    " ORDER BY i.at {way}, i.task_id {way} LIMIT %s"
)
"""The stored order of one place or of one pull request from the cursor on (`pr_task_part_order`, `pr_same_part_order`,
read in either direction)."""
_APART = (
    "SELECT i.at, i.task_id FROM (SELECT DISTINCT ON (s.task_id) s.at, s.task_id"
    " FROM unnest(%s::uuid[], %s::integer[], %s::text[]) AS p(wg_id, epoch, tag)"
    f" CROSS JOIN LATERAL (SELECT i.at, i.task_id FROM hub.pr_task_part i WHERE {_OF_PLACE}"
    " ORDER BY i.at DESC, i.task_id DESC LIMIT %s) s ORDER BY s.task_id, s.at DESC) i{behind}"
    " ORDER BY i.at {way}, i.task_id {way} LIMIT %s"
)
"""The newest stored rows of each of several places, of each task its newest, and of these the page (module docstring,
"Places nobody named as one"). Each place is read once and no row looks into the other places, so the time grows with
the rows read and never with the square of the places. The first limit is the rows read of each place, NULL for all."""
_OF_TASKS = (
    "SELECT i.wg_id, i.epoch, i.tag, i.task_id"
    " FROM unnest(%s::uuid[], %s::integer[], %s::text[]) AS p(wg_id, epoch, tag)"
    f" JOIN hub.pr_task_part i ON {_OF_PLACE} AND i.task_id = ANY(%s::uuid[])"
)
"""The places each task of the page took part under."""
_ROWS = (
    "WITH candidate AS (SELECT p.wg_id, p.epoch, p.tag, p.task_id, n.id, n.role, n.at"
    " FROM unnest(%s::uuid[], %s::integer[], %s::text[], %s::uuid[]) AS p(wg_id, epoch, tag, task_id)"
    " CROSS JOIN LATERAL (SELECT i.id, i.role, i.at FROM hub.pr_involvement i"
    f" WHERE {_OF_PLACE} AND i.task_id = p.task_id ORDER BY i.at DESC LIMIT %s) n),"
    " ranked AS (SELECT c.*, row_number() OVER (PARTITION BY task_id ORDER BY role = 'read', at DESC, id DESC)"
    " AS place, count(*) OVER part AS found, row_number() OVER part AS nth FROM candidate c"
    " WINDOW part AS (PARTITION BY wg_id, epoch, tag))"
    " SELECT r.wg_id, r.epoch, r.tag, r.found, r.nth = 1,"
    " i.id, i.task_id, i.session_id, i.user_id, i.role, i.sealed, i.at"
    " FROM ranked r LEFT JOIN hub.pr_involvement i ON i.id = r.id AND r.place <= %s WHERE r.place <= %s OR r.nth = 1"
)
"""The rows of the page's parts (module docstring, "Page"): chosen from the index alone, then only the chosen ones are
read. One row of each place always comes (`nth`), without its columns when it was not chosen, so that a place whose rows
are all left out still says how many there are (`found`)."""
_SESSIONS = (
    "SELECT t.id, s.id, s.parent_session_id, s.depth, s.state, s.model_id, s.created_at, s.ended_at,"
    f" {label_sql('s.model_id')}, s.meaning, s.early FROM unnest(%s::uuid[]) AS t(id) CROSS JOIN LATERAL ("
    "(SELECT o.id, o.parent_session_id, o.depth, o.state, o.model_id, o.created_at, o.ended_at, o.meaning,"
    " true AS early"
    " FROM hub.session o WHERE o.task_id = t.id ORDER BY o.created_at, o.id LIMIT %s)"
    " UNION ALL SELECT n.id, n.parent_session_id, n.depth, n.state, n.model_id, n.created_at, n.ended_at,"
    " n.meaning, false"
    " FROM hub.session n WHERE n.id = ANY(%s::uuid[]) AND n.task_id = t.id) s"
)
"""The oldest sessions of each task and those the listed rows name (`early` false; a session may come twice), each
as `involvement._SESSIONS` names it."""
_REVIEWS = (
    "SELECT p.wg_id, p.epoch, p.tag, r.at, r.id, r.task_id, r.session_id"
    " FROM unnest(%s::uuid[], %s::integer[], %s::text[]) AS p(wg_id, epoch, tag) CROSS JOIN LATERAL ("
    f"SELECT i.at, i.id, i.task_id, i.session_id FROM hub.pr_involvement i WHERE {_OF_PLACE} AND i.role = 'reviewed'"
    " ORDER BY i.at, i.id LIMIT %s) r"
)
"""The oldest reviews of every named place (`pr_involvement_reviewed`), at most `REVIEWS_READ + 1` each."""
_MADE = (
    "SELECT p.wg_id, p.epoch, p.tag, r.id, r.task_id, r.session_id, r.user_id, r.role, r.sealed, r.at"
    " FROM unnest(%s::uuid[], %s::integer[], %s::text[]) AS p(wg_id, epoch, tag) CROSS JOIN LATERAL ("
    "SELECT i.id, i.task_id, i.session_id, i.user_id, i.role, i.sealed, i.at FROM hub.pr_involvement i"
    f" WHERE {_OF_PLACE} AND i.role IN ('created', 'adopted') AND i.session_id IS NOT NULL"
    " ORDER BY i.at, i.id LIMIT %s) r ORDER BY r.at, r.id LIMIT %s"
)
"""The oldest rows of all named places together in which a session made the pull request (`pr_involvement_made`)."""


@dataclass(frozen=True)
class Page:
    """One page: the answer of each place that has a link or a task of the page, the page's tasks in their order, the
    cursor of the next page, the total (None: none is stored, places nobody named as one), the time of
    the first review of the pull request (None: no review) and the rows that made it (None: not asked for), each with
    its place."""

    answers: dict[Place, dict[str, Any]]
    tasks: list[UUID]
    next_before: str | None
    total: int | None
    first_review_at: datetime | None
    made: list[tuple[Place, dict[str, Any]]] | None = None

    def extra(self) -> dict[str, Any]:
        first = self.first_review_at
        return {
            "next_before": self.next_before,
            "total": self.total,
            "first_review_at": None if first is None else format_time(first),
        }


def _task_key(text: str) -> UUID:
    if UUID7_RE.fullmatch(text) is None:
        raise ValueError("not a task ID")
    return UUID(text)


def window(before: str | None, limit: str | None, *, made: bool = False) -> paging.Window | None:
    """The page a request asks for, None without either parameter (`400 request_invalid` for a malformed one); only with
    `made` it may hold no task (`limit` 0)."""
    if before is None and limit is None:
        return None
    count = PAGE_DEFAULT
    if limit is not None:
        if limit not in {str(number) for number in range(0 if made else 1, PAGE_MAX + 1)}:
            raise HubError("request_invalid", detail={"pointers": ["/limit"]})
        count = int(limit)
    return paging.Window(
        paged=True, limit=count, before=None if before is None else paging.decode_cursor(before, _task_key)
    )


def made_wanted(value: str | None) -> bool:
    """`made` of the query: `1`, or absent (`400 request_invalid` for anything else)."""
    if value not in (None, "1"):
        raise HubError("request_invalid", detail={"pointers": ["/made"]})
    return value is not None


def oldest_first(value: str | None) -> bool:
    """`sort` of the query: `oldest`, or `newest`, the order without it (`400 request_invalid` for anything else)."""
    if value not in (None, "newest", "oldest"):
        raise HubError("request_invalid", detail={"pointers": ["/sort"]})
    return value == "oldest"


def _made(connection: Connection, named: list[Place]) -> list[tuple[Place, dict[str, Any]]]:
    """The rows that made the pull request (module docstring, "Made"), the oldest first."""
    rows = connection.execute(_MADE, (*involvement.columns(named), MADE_MAX, MADE_MAX)).fetchall()
    return [((row[0], int(row[1]), str(row[2])), involvement.row_json(row[3:])) for row in rows]


def _sessions(
    connection: Connection, tasks: Sequence[UUID], named: Sequence[UUID]
) -> dict[UUID, tuple[list[dict[str, Any]], bool]]:
    """The sessions of each task (module docstring, "Page"), oldest first, and whether the task has further ones."""
    if not tasks:
        return {}
    early: dict[UUID, list[tuple[Any, ...]]] = {task: [] for task in tasks}
    other: dict[UUID, list[tuple[Any, ...]]] = {task: [] for task in tasks}
    for row in connection.execute(_SESSIONS, (list(tasks), SESSIONS_MAX + 1, list(named))).fetchall():
        (early if row[-1] else other)[row[0]].append(row)
    found: dict[UUID, tuple[list[dict[str, Any]], bool]] = {}
    for task in tasks:
        oldest = sorted(early[task], key=lambda row: (row[6], row[1]))
        listed = {row[1]: row for row in (*oldest[:SESSIONS_MAX], *other[task])}
        ordered = sorted(listed.values(), key=lambda row: (row[6], row[1]))
        found[task] = ([involvement.session_json(row) for row in ordered], len(oldest) > SESSIONS_MAX)
    return found


def _listed(
    connection: Connection, named: list[Place], page: paging.Window, oldest: bool
) -> tuple[list[tuple[datetime, UUID]], bool, int | None, dict[UUID, set[Place]]]:
    """The tasks of the page, each with the time it last took part, whether more follow, the total and the places each
    took part under (module docstring, "Stored" and the two points after it)."""
    found = connection.execute(_TOTALS, involvement.columns(named)).fetchall()
    if not found:
        return [], False, 0, {}
    stored: list[Place] = [(row[0], int(row[1]), str(row[2])) for row in found]
    way = "ASC" if oldest else "DESC"
    behind = "" if page.before is None else f"(i.at, i.task_id) {'>' if oldest else '<'} (%s, %s)"
    cursor = page.before or ()
    table, key = "pr_task_part", stored[0]
    total: int | None = int(found[0][3])
    if len(stored) > 1:
        table = "pr_same_part"
        key, total = _same(connection, found)
    if total is None:
        query = _APART.format(behind=behind and f" WHERE {behind}", way=way)
        newest = None if oldest or cursor else page.limit + 1
        params: tuple[Any, ...] = (*involvement.columns(stored), newest, *cursor, page.limit + 1)
    else:
        query = _PAGE.format(table=table, behind=behind and f" AND {behind}", way=way)
        params = (*key, *cursor, page.limit + 1)
    rows = connection.execute(query, params).fetchall()
    tasks, more = paging.cut([(row[0], row[1]) for row in rows], page.limit)
    if len(stored) == 1:
        return tasks, more, total, {task: {stored[0]} for _at, task in tasks}
    places: dict[UUID, set[Place]] = {}
    of_tasks = (*involvement.columns(stored), [task for _at, task in tasks])
    for wg, epoch, tag, task in connection.execute(_OF_TASKS, of_tasks).fetchall() if tasks else []:
        places.setdefault(task, set()).add((wg, int(epoch), str(tag)))
    return tasks, more, total, places


def _same(connection: Connection, found: Sequence[tuple[Any, ...]]) -> tuple[Place, int | None]:
    """The tag that stands for the places of `_TOTALS` and the stored number of their pull request; no number unless
    they are all its places with tasks."""
    wg, _epoch, _tag, _tasks, same_epoch, same_tag = found[0]
    if same_tag is None or {(row[0], row[4], row[5]) for row in found} != {(wg, same_epoch, same_tag)}:
        return (wg, 0, ""), None
    key: Place = (wg, int(same_epoch), str(same_tag))
    row = connection.execute(_WHOLE, (*key, len(found))).fetchone()
    return key, None if row is None else int(row[0])


def _rows(
    connection: Connection, keys: Sequence[tuple[Place, UUID]]
) -> tuple[dict[Place, list[tuple[Any, ...]]], set[Place]]:
    """The listed rows of each place, oldest first, and the places with rows that are left out."""
    rows: dict[Place, list[tuple[Any, ...]]] = {}
    found: dict[Place, int] = {}
    if not keys:
        return rows, set()
    columns = involvement.columns([place for place, _task in keys])
    for row in connection.execute(
        _ROWS, (*columns, [task for _place, task in keys], ROWS_READ, ROWS_MAX, ROWS_MAX)
    ).fetchall():
        place = (row[0], int(row[1]), str(row[2]))
        rows.setdefault(place, [])
        if row[4]:
            found[place] = int(row[3])
        if row[5] is not None:
            rows[place].append(row[5:])
    for listed in rows.values():
        listed.sort(key=lambda row: (row[6], row[0]))
    return rows, {place for place, count in found.items() if count > len(rows[place])}


def _reviews(connection: Connection, named: list[Place]) -> tuple[dict[tuple[UUID, UUID], int], datetime | None]:
    """The number of each reviewing session within its task, by task and session, and the time of the first review
    (module docstring, "Reviews")."""
    read: dict[Place, list[tuple[datetime, UUID, UUID, UUID]]] = {}
    for wg, epoch, tag, *review in connection.execute(
        _REVIEWS, (*involvement.columns(named), REVIEWS_READ + 1)
    ).fetchall():
        read.setdefault((wg, epoch, tag), []).append((review[0], review[1], review[2], review[3]))
    # one review more than the bound says that a place has further ones; it is none of those read. Behind the last
    # review read of such a place an older one of it may be missing: no number from there
    known: tuple[datetime, UUID] | None = None
    for reviews in read.values():
        if len(reviews) > REVIEWS_READ:
            reviews.remove(max(reviews))
            last = max(reviews)[:2]
            known = last if known is None else min(known, last)
    numbers: dict[tuple[UUID, UUID], int] = {}
    counted: dict[UUID, int] = {}
    ordered = sorted(review for reviews in read.values() for review in reviews)
    for at, row, task, session in ordered:
        if known is not None and (at, row) > known:
            break
        if (task, session) not in numbers:
            counted[task] = counted.get(task, 0) + 1
            numbers[(task, session)] = counted[task]
    return numbers, ordered[0][0] if ordered else None


def _row(row: tuple[Any, ...], numbers: Mapping[tuple[UUID, UUID], int]) -> dict[str, Any]:
    """A listed row, a review with its number where it is known (`_reviews`)."""
    shown = involvement.row_json(row)
    number = numbers.get((row[1], row[2])) if row[4] == "reviewed" else None
    return shown if number is None else {**shown, "review": number}


def read(
    connection: Connection,
    wanted: Sequence[Place],
    page: paging.Window,
    *,
    now: datetime,
    online_seconds: int,
    made: bool = False,
    oldest: bool = False,
) -> Page:
    """The page of the tasks of the named places (module docstring), with `made` also the rows that made the pull
    request, with `oldest` in the order `sort=oldest`."""
    named = list(dict.fromkeys(wanted))
    if not named:
        return Page({}, [], None, 0, None, [] if made else None)
    links = involvement.links(connection, named, now=now, online_seconds=online_seconds)
    listed, more, total, places = _listed(connection, named, page, oldest)
    tasks = [task for _at, task in listed]
    rows, short = _rows(connection, [(place, task) for task in tasks for place in places.get(task, set())])
    numbers, first_review = _reviews(connection, named)
    states = {
        row[0]: row
        for row in connection.execute(
            "SELECT id, state, created_at, wg_id FROM hub.task WHERE id = ANY(%s)", (tasks,)
        ).fetchall()
    }
    acting = list(dict.fromkeys(row[2] for of in rows.values() for row in of if row[2] is not None))
    sessions = _sessions(connection, list(states), acting)
    # once per task, not once per place it took part under
    described = {
        task: {
            "task_id": str(task),
            "state": row[1],
            "created_at": format_time(row[2]),
            "sessions": sessions[task][0],
            "sessions_truncated": sessions[task][1],
        }
        for task, row in states.items()
    }
    answers: dict[Place, dict[str, Any]] = {}
    for place in named:
        link = links.get(place)
        linked = None if link is None else UUID(link["task_id"])
        # only tasks of the workgroup, as without a page (`agent_hub.contexts.involvement.read_places`)
        shown = [
            task
            for task in tasks
            if (task == linked or place in places.get(task, set())) and task in states and states[task][3] == place[0]
        ]
        if link is None and not shown:
            continue
        answers[place] = {
            "link": link,
            "involved": [_row(row, numbers) for row in rows.get(place, [])],
            "truncated": place in short,
            "tasks": [described[task] for task in shown],
            "tasks_truncated": False,
        }
    after = paging.encode_cursor(listed[-1][0], str(listed[-1][1])) if listed and more else None
    return Page(answers, tasks, after, total, first_review, _made(connection, named) if made else None)
