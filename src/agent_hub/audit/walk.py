"""A page of an organization's audit in bounded steps, whatever its filters (ADR-1191, V49.PR3723 of
docs/platform/hub-call-inventory).

One statement with every filter and `ORDER BY seq DESC LIMIT` reads the audit until the page is full: for a rare action,
an absent one or a time far back that is every row of the organization. `page` goes down from the cursor in steps
instead:

- **Runs.** A run is a set of index ranges that together hold every row the page can have: the rows of the
  organization, a workgroup, a task, a session, an actor or a person, or of an organization or a workgroup by action (a
  dotted group is one range per action there are rows of, `occurring_statement`). One statement (`_scan`) asks every run
  that fits the filters for its next entries, from the indexes alone, with the filters the index holds already applied:
  at most `FIRST_ENTRIES` per run in the first step and twice as many in each further one, up to `ENTRIES`. The run that
  gets furthest down leads the step: it proves the most, so a rare action leads a long task and a short task a frequent
  action.
- **Rows.** The leading run's candidates, at most `ROWS` in at most `PLACES` places of the table, are read by their
  `seq`, named to the system ahead (`agent_hub.events.ahead`), and every filter is applied to them. No other row is
  read from the table.
- **Time window.** A row's `at` does not follow from its `seq`: a row that waited for its place keeps its old `at`
  (`agent_hub.audit.readwait`). `_jump` finds the newest row of the window below a position from the index
  `audit_org_day`, one probe per UTC day; the first and the last day hold rows outside the window, of which it passes
  at most `EDGE`. A page with an end of its window jumps there first, unless it goes down a task or a session, whose
  entries hold their time; every page with a window jumps after a step without a row, and it ends when no row of the
  window is left.

The page ends when it is full, when the leading run has no further entry, or when a further step - as long as its
longest one, twice as long while the steps still grow - would end after `PAGE_SECONDS`, counted from its first
statement. In the last case it may hold fewer rows than asked for, even none, and its cursor names the place it reached:
the next page goes on there, so no row is lost or repeated.

**Members.** A member who is no admin reads the rows of the workgroups the member reads and own actions. Every run is
made of such rows alone (own actions merged with the workgroups), so a cursor never names another row. The range of a
task or session whose workgroup the member reads is the exception: a refused request of somebody else may name the task
without its workgroup. There the cursor is the oldest row the page passed that the member reads (`_readable_low`, or the
last one on the page), and without one the page takes a step by the runs of readable rows instead. A task the member
cannot read is answered by those runs alone, like an unknown one.

**Admins.** An admin reads every row of the organization and none of another one, which a workgroup, a task, a session,
an actor or a person may have as well. Such a run is taken only when the organization knows what it is made of
(`_known`), so a foreign one is answered like an unknown one, by the organization's rows. The cursor is always made of
the organization's next row below the place reached (`next_statement`), never of a row of another organization.
"""

from __future__ import annotations

import time
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from typing import Any
from uuid import UUID

import psycopg

from agent_hub.events import ahead, totals

Connection = psycopg.Connection[Any]
clock = time.monotonic
PAGE_SECONDS = 0.03
"""The time a page plans its steps for, as `agent_hub.events.read.PAGE_SECONDS`: a page whose rows come from the disk
ends after fewer of them instead of taking longer than the 100 ms of its call."""
ENTRIES = 5000
"""The index entries one step reads per run at most, spread over its ranges."""
FIRST_ENTRIES = 1000
"""The same of a page's first step. On a cold cache 5,000 entries are some 60 blocks read one after the other, 17 ms of
a page of one row; most pages need no more than these."""
ROWS = 250
"""The rows one step reads from the table at most, as `agent_hub.audit.query.TARGET_SCAN`; a page needs up to 201."""
ROWS_MIN = 25
"""The rows a step reads for a page that needs fewer: a filter may throw them away."""
PLACE = 300
"""The rows whose entries fill about one block of the primary key: rows of the same `seq // PLACE` share it."""
PLACES = 50
"""The places (`PLACE`) one step reads rows of at most. The blocks of the primary key are read one after the other, only
those of the table together: 200 rows far apart took 40 to 60 ms on a cold cache, 60 still up to 35 ms."""
RANGE_MIN = 20
"""The entries of a range one step reads at least, however many ranges its run has."""
RANGES = 100
"""The most ranges by action of a run. A group of more actions (`read`) is most of what an organization writes: its rows
are found among all rows of the organization or the workgroup."""
PINNED = f"{totals.PINNED}; SET LOCAL enable_incremental_sort = off"
RELEASED = f"{totals.RELEASED}; SET LOCAL enable_incremental_sort TO DEFAULT"
"""Around the statements of the indexes: each asks for an order only its own index yields (`scan_statement`). A table
without statistics would otherwise be read through an index that yields the first column of the order alone, the rest
sorted: every row of the organization for the ranges of a few actions."""
EDGE = 5000
"""The entries `_jump` passes in the first and in the last day of a window at most."""
DAY = "((at AT TIME ZONE 'UTC')::date)"
"""The UTC day of a row, as `audit_org_day` holds it."""


@dataclass(frozen=True)
class Kind:
    """A kind of index range: the column of its key, whether the action is part of the key, and the columns the index
    holds beside it, by which its entries are filtered before a row is read from the table."""

    column: str
    by_action: bool = False
    holds: frozenset[str] = frozenset()


_SCOPE = frozenset({"org_id", "action", "at", "wg_id", "task_id", "session_id"})
ORG = Kind("org_id")
WG = Kind("wg_id")
ACTOR = Kind("actor_id", holds=frozenset({"org_id", "action", "at", "wg_id"}))
PERSON = Kind("on_behalf_of")
TASK = Kind("task_id", holds=_SCOPE)
SESSION = Kind("session_id", holds=_SCOPE)
ORG_ACTION = Kind("org_id", by_action=True, holds=frozenset({"at"}))
WG_ACTION = Kind("wg_id", by_action=True, holds=frozenset({"at", "org_id"}))
"""The indexes `audit_org`, `audit_wg`, `audit_actor`, `audit_on_behalf_of`, `audit_task`, `audit_session`,
`audit_org_action` and `audit_wg_action`, each newest first."""

Range = tuple[Kind, UUID, str]
"""A range: its kind, its key and its action (empty for a kind without)."""
Run = tuple[Range, ...]


@dataclass(frozen=True)
class Asked:
    """What a page asks for: the filters by name (`agent_hub.audit.query.FILTERS`, `target` excepted), the time window
    `since <= at < until`, and every condition of a row in SQL (`clauses`, `params`). `reader`: None for an admin, else
    the member and the workgroups of the organization the member reads."""

    org: UUID
    filters: Mapping[str, Any]
    since: datetime | None
    until: datetime | None
    clauses: Sequence[str]
    params: Sequence[Any]
    reader: tuple[UUID, frozenset[UUID]] | None = None


@dataclass(frozen=True)
class Page:
    """The records found, newest first (more than asked for: the page is full), and the `seq` below which the next page
    goes on when it is not full, None at the end."""

    records: list[tuple[Any, ...]]
    reached: int | None


Ranges = Sequence[tuple[UUID, str]]
"""The key and the action of ranges by action."""


def occurring_statement(kind: Kind, keys: Sequence[UUID], action: str) -> tuple[str, dict[str, Any]]:
    """The statement that finds the newest `seq` and, one row each, which actions of the filter `action` each of `keys`
    has rows of, and its parameters: one probe of the index of `kind` per action found and at most one more than
    `RANGES`. `/` follows `.` in the order of the column (collation "C"), so the bounds hold the action and its dotted
    group alone. The rows say which actions there are, never the code, whose list no longer names an action the hub
    stopped writing."""
    probe = (
        f"(SELECT a.action FROM hub.audit AS a WHERE a.{kind.column} = {{key}} AND a.action {{above}}"
        " AND a.action < %(action)s || '/' ORDER BY a.action LIMIT 1)"
    )
    return (
        "WITH RECURSIVE occurring (id, action) AS ("
        f"SELECT k.id, {probe.format(key='k.id', above='>= %(action)s')} FROM unnest(%(keys)s::uuid[]) AS k (id)"
        f" UNION ALL SELECT o.id, {probe.format(key='o.id', above='> o.action')} FROM occurring AS o"
        " WHERE o.action IS NOT NULL)"
        " SELECT newest.seq, found.id, found.action"
        " FROM (SELECT coalesce(max(seq), 0) AS seq FROM hub.audit) AS newest LEFT JOIN"
        f" (SELECT o.id, o.action FROM occurring AS o WHERE o.action IS NOT NULL LIMIT {RANGES + 1}) AS found ON true",
        {"keys": list(keys), "action": action},
    )


def _scope(asked: Asked, reach: frozenset[str]) -> tuple[Kind, Kind, list[UUID] | None, Run]:
    """Where every row of the page lies: the kinds of its ranges, whole and by action, their keys (the organization or
    workgroups; None: no such run) and a member's own actions where they are to be merged with them. `reach` as for
    `runs_of`."""
    wg = asked.filters.get("wg")
    if asked.reader is None:
        return (WG, WG_ACTION, [wg], ()) if wg is not None and "wg" in reach else (ORG, ORG_ACTION, [asked.org], ())
    (member, readable), actor = asked.reader, asked.filters.get("actor")
    if actor == member:  # every row is an own action (`runs_of`)
        return WG, WG_ACTION, [wg] if wg in readable else None, ()
    # a row of somebody else is readable by its workgroup alone, and every row of a readable workgroup is
    own: Run = ((ACTOR, member, ""),) if actor is None and wg not in readable else ()
    return WG, WG_ACTION, sorted(readable if wg is None else readable & {wg}), own


def runs_of(asked: Asked, occurring: Ranges | None = None, reach: frozenset[str] = frozenset()) -> list[Run]:
    """The runs of a page (module docstring), each complete by itself; one without a range says that no row fits.
    `occurring`: the ranges by action of the filter `action` (`occurring_statement`), None without that filter.
    `reach`: of a member the filters `task` and `session` whose workgroup the member reads (`_reach`), of an admin the
    filters that name something of the organization (`_known`)."""
    narrow = {"task": TASK, "session": SESSION, "actor": ACTOR, "on_behalf_of": PERSON}
    own_actions = asked.reader is not None and asked.filters.get("actor") == asked.reader[0]
    named = reach | {"actor"} if own_actions else reach
    runs: list[Run] = [
        ((kind, asked.filters[name], ""),) for name, kind in narrow.items() if name in named and name in asked.filters
    ]
    whole, by_action, keys, own = _scope(asked, reach)
    if keys is None:
        return runs
    runs.append((*own, *((whole, key, "") for key in keys)))
    if occurring is not None and len(occurring) <= RANGES:
        runs.append((*own, *((by_action, key, action) for key, action in occurring)))
    return runs


def _fits(kind: Kind, asked: Asked) -> str:
    """The filters the index of `kind` holds, as a condition of its entries."""
    held = kind.holds - {kind.column}
    fits = ["org_id = %(org)s"] if "org_id" in held else []
    fits += [f"{name}_id = %({name})s" for name in ("wg", "task", "session") if name in asked.filters]
    fits = [fit for fit in fits if fit.split(" ")[0] in held]
    if "action" in held and "action" in asked.filters:
        fits.append("(action = %(action)s OR left(action, %(dotted)s) = %(action)s || '.')")
    if "at" in held:
        fits += _inside(asked)
    return " AND ".join(fits) or "true"


def _inside(asked: Asked) -> list[str]:
    """The time window as conditions."""
    inside = [] if asked.since is None else ["at >= %(since)s"]
    return inside if asked.until is None else [*inside, "at < %(until)s"]


def _named(asked: Asked, at: int) -> dict[str, Any]:
    dotted = len(asked.filters.get("action", "")) + 1
    return {**asked.filters, "dotted": dotted, "org": asked.org, "since": asked.since, "until": asked.until, "at": at}


def scan_statement(asked: Asked, runs: Sequence[Run], at: int, entries: int) -> tuple[str, dict[str, Any]]:
    """The statement of the next entries of each run below `at`, at most `entries` per run, and its parameters: per
    range the number of its run, how many entries were asked for and found, the oldest of them and the newest `ROWS`
    that fit (`_fits`), newest first.

    Each range is one lateral search. The last column before `seq` in its index, the key or the action, is named as a
    range of one value and stands in the order: only its own index returns that order, and `PINNED` keeps the planner
    from sorting, so no plan reads another index, also where the table has no statistics. With `=` the column would be a
    constant and the order `seq` alone, which the primary key returns as well, and the whole organization's index for a
    range by action (as in `agent_hub.audit.query.task_edge_statement`)."""
    params, arms = _named(asked, at), list[str]()
    for number, run in enumerate(runs):
        for kind in dict.fromkeys(found[0] for found in run):
            mine, arm = [found for found in run if found[0] == kind], len(arms)
            params[f"keys{arm}"], params[f"names{arm}"] = [found[1] for found in mine], [found[2] for found in mine]
            params[f"most{arm}"] = max(RANGE_MIN, min(entries if kind.holds else ROWS, entries // len(run)))
            last, value = ("action", "k.name") if kind.by_action else (kind.column, "k.id")
            key = f"{kind.column} = k.id AND " if kind.by_action else ""
            key += f"{last} >= {value} AND {last} <= {value}"
            arms.append(
                f"SELECT {number} AS run, %(most{arm})s::bigint AS most, s.counted, s.low, s.fitting"
                f" FROM unnest(%(keys{arm})s::uuid[], %(names{arm})s::text[]) AS k (id, name) CROSS JOIN LATERAL"
                " (SELECT count(*) AS counted, min(e.seq) AS low,"
                f" (array_agg(e.seq ORDER BY e.seq DESC) FILTER (WHERE e.fits))[1:{ROWS}] AS fitting"
                f" FROM (SELECT seq, {_fits(kind, asked)} AS fits FROM hub.audit WHERE {key} AND seq < %(at)s::bigint"
                f" ORDER BY {last}, seq DESC LIMIT %(most{arm})s) AS e) AS s"
            )
    return " UNION ALL ".join(arms), params


Step = tuple[int | None, list[int]]
"""How far down a run is known (None: to its end) and its entries down to there that fit, newest first."""


def _merged(ranges: Iterable[tuple[Any, ...]], take: int) -> Step:
    """The step of a run from the entries of its ranges (`scan_statement`), at most `take` of them (`_reads`). A range
    that has more entries than were read is known down to the oldest one read only, and the run no further than any of
    them."""
    floors, found = list[int](), set[int]()
    for _run, most, counted, low, fitting in ranges:
        found.update(fitting or ())
        if counted >= most:
            floors.append(low)
        if fitting is not None and len(fitting) >= ROWS:
            floors.append(fitting[-1])
    floor = max(floors, default=None)
    newest = sorted((seq for seq in found if floor is None or seq >= floor), reverse=True)
    read = _reads(newest, take)
    return (newest[read - 1], newest[:read]) if len(newest) > read else (floor, newest)


def _reads(newest: Sequence[int], take: int) -> int:
    """How many of the rows `newest` one step reads: at most `take`, in at most `PLACES` places."""
    places = set[int]()
    for read, seq in enumerate(newest[:take]):
        places.add(seq // PLACE)
        if len(places) > PLACES:
            return read
    return min(take, len(newest))


def _scan(connection: Connection, asked: Asked, runs: Sequence[Run], at: int, *, take: int, entries: int) -> Step:
    """The step of the run that gets furthest down from `at`, of equal ones that with the fewest candidates."""
    found = connection.execute(*scan_statement(asked, runs, at, entries)).fetchall()
    steps = [_merged((entry for entry in found if entry[0] == number), take) for number in range(len(runs))]
    return min(steps, key=lambda step: (step[0] or 0, len(step[1])))


def rows_statement(asked: Asked, columns: str, seqs: list[int]) -> tuple[str, list[Any]]:
    """The statement that reads the rows `seqs` that meet every condition, and its parameters. `OFFSET 0` keeps the
    conditions out of the lookup, so each row is found by its `seq` alone."""
    return (
        f"SELECT {columns} FROM (SELECT {columns} FROM hub.audit WHERE seq = ANY(%s::bigint[]) OFFSET 0) AS found"
        f" WHERE {' AND '.join(asked.clauses)}",
        [seqs, *asked.params],
    )


def jump_statement(asked: Asked, at: int) -> tuple[str, dict[str, Any]]:
    """The statement that finds the newest row of the organization in the time window below `at`, and its parameters:
    one probe per UTC day from the organization's first to its last. In a day the window cuts it passes at most `EDGE`
    entries outside the window. The second column is the newest entry at which such a search ended without a row: when
    it is newer than the row found, a further search goes on below it."""
    first = None if asked.since is None else asked.since.astimezone(UTC).date()
    last = None if asked.until is None else (asked.until.astimezone(UTC) - timedelta(microseconds=1)).date()
    params: dict[str, Any] = {**_named(asked, at), "first": first, "last": last}
    params["cut"] = [day for day in (first, last) if isinstance(day, date)]
    end = f"(SELECT {DAY} FROM hub.audit WHERE org_id = %(org)s ORDER BY {DAY}"
    rows = f"FROM hub.audit WHERE org_id = %(org)s AND {DAY} = d.day::date AND (- seq) > - %(at)s::bigint"
    rows += " ORDER BY (- seq)"
    inside = " AND ".join(_inside(asked))
    return (
        "SELECT max(f.seq), max(CASE WHEN f.seq IS NULL AND d.day::date = ANY(%(cut)s::date[])"
        f" THEN (SELECT seq {rows} OFFSET {EDGE - 1} LIMIT 1) END)"
        f" FROM generate_series(greatest(%(first)s::date, {end} LIMIT 1))::timestamp,"
        f" least(%(last)s::date, {end} DESC LIMIT 1))::timestamp, interval '1 day') AS d (day)"
        " CROSS JOIN LATERAL (SELECT CASE WHEN d.day::date = ANY(%(cut)s::date[])"
        f" THEN (SELECT e.seq FROM (SELECT seq, at {rows} LIMIT {EDGE}) AS e WHERE {inside} LIMIT 1)"
        f" ELSE (SELECT seq {rows} LIMIT 1) END AS seq OFFSET 0) AS f",
        params,
    )


def _walk(
    connection: Connection, asked: Asked, runs: Sequence[Run], at: int, *, limit: int, columns: str, until: float
) -> Page:
    """Steps from `at` down until the page is full, the end is reached or a further step would not end before the time
    `until` (`clock`), and always one."""
    begun, longest, records = clock(), 0.0, list[tuple[Any, ...]]()
    entries = min(FIRST_ENTRIES, ENTRIES)
    windowed = asked.since is not None or asked.until is not None
    short = any(kind in (TASK, SESSION) for run in runs for kind, _key, _action in run)
    jump = asked.until is not None and not short  # else the first step looks where the search would only lead it
    while all(runs):  # a run without a range has no row, and each run holds every row of the page
        newest, edge = connection.execute(*jump_statement(asked, at)).fetchall()[0] if jump else (at - 1, None)
        if newest is None and edge is None:
            break
        at = max(newest or 0, edge or 0) + 1
        low, seqs, found = at - 1, list[int](), list[tuple[Any, ...]]()
        if asked.reader is not None or (newest or 0) >= at - 1:  # else no row of the window lies above the edge, and
            # the page may end there; the cursor of a member is no row of the search, but one of the member's own runs
            take = max(limit + 1 - len(records), ROWS_MIN)
            low, seqs = _scan(connection, asked, runs, at, take=take, entries=entries)
        if seqs:
            connection.execute(ahead.ON)
            found = connection.execute(*rows_statement(asked, columns, seqs)).fetchall()
            connection.execute(ahead.OFF)
        records += sorted(found, key=lambda record: -record[0])
        if low is None or len(records) > limit:
            break
        at, jump, now = low, windowed and not found, clock()
        begun, longest = now, max(longest, now - begun)
        if now + longest * (2 if entries < ENTRIES else 1) >= until:
            return Page(records, at)
        entries = min(2 * entries, ENTRIES)
    return Page(records, None)


def _reach(connection: Connection, asked: Asked) -> frozenset[str]:
    """The filters `task` and `session` whose workgroup the member reads."""
    readable = frozenset[UUID]() if asked.reader is None else asked.reader[1]
    found = set[str]()
    for name in ("task", "session"):
        if name in asked.filters and readable:
            row = connection.execute(f"SELECT wg_id FROM hub.{name} WHERE id = %s", (asked.filters[name],)).fetchone()
            if row is not None and row[0] in readable:
                found.add(name)
    return frozenset(found)


_MEMBER = "SELECT 1 FROM hub.org_member WHERE org_id = %(org)s AND principal_id = "
_KNOWN = {
    "wg": "SELECT 1 FROM hub.wg WHERE id = %(wg)s AND org_id = %(org)s",
    "task": "SELECT 1 FROM hub.task WHERE id = %(task)s AND org_id = %(org)s",
    "session": "SELECT 1 FROM hub.session WHERE id = %(session)s AND org_id = %(org)s",
    "actor": f"{_MEMBER}%(actor)s UNION ALL SELECT 1 FROM hub.session WHERE id = %(actor)s AND org_id = %(org)s",
    "on_behalf_of": f"{_MEMBER}%(on_behalf_of)s",
}
"""Per filter the rows that say its value is one of the organization, a former member included; each a primary key."""


def _known(connection: Connection, asked: Asked) -> frozenset[str]:
    """The filters of an admin's page that name something of the organization."""
    names = [name for name in _KNOWN if name in asked.filters]
    if not names:
        return frozenset()
    statement = "SELECT " + ", ".join(f"EXISTS ({_KNOWN[name]})" for name in names)
    known = connection.execute(statement, {**asked.filters, "org": asked.org}).fetchall()[0]
    return frozenset(name for name, one in zip(names, known, strict=True) if one)


def next_statement(asked: Asked, low: int) -> tuple[str, dict[str, Any]]:
    """The statement that finds the organization's newest row below `low`, and its parameters: one entry of `audit_org`,
    the only index that yields its order (`scan_statement`)."""
    return (
        "SELECT seq FROM hub.audit WHERE org_id >= %(org)s AND org_id <= %(org)s AND seq < %(low)s::bigint"
        " ORDER BY org_id, seq DESC LIMIT 1",
        {"org": asked.org, "low": low},
    )


def low_statement(asked: Asked, reach: frozenset[str], low: int, at: int) -> tuple[str, dict[str, Any]]:
    """The statement that finds the oldest row from `low` to below `at` in a workgroup the member reads, of the task or
    session of `reach`, among its oldest `ROWS` from `low` on, and its parameters. Its order is one only the index of
    the task or session yields (`scan_statement`)."""
    assert asked.reader is not None
    name = min(reach)
    return (
        f"SELECT min(e.seq) FROM (SELECT seq, wg_id FROM hub.audit WHERE {name}_id >= %(key)s AND {name}_id <= %(key)s"
        f" AND seq >= %(low)s::bigint ORDER BY {name}_id DESC, seq LIMIT {ROWS}) AS e"
        " WHERE e.wg_id = ANY(%(readable)s) AND e.seq < %(at)s::bigint",
        {"key": asked.filters[name], "readable": sorted(asked.reader[1]), "low": low, "at": at},
    )


def _readable_low(connection: Connection, asked: Asked, reach: frozenset[str], low: int, at: int) -> int | None:
    """The row `low_statement` finds."""
    found: int | None = connection.execute(*low_statement(asked, reach, low, at)).fetchall()[0][0]
    return found


def page(connection: Connection, asked: Asked, *, at: int, limit: int, columns: str) -> Page:
    """The rows below `at` that meet every condition, newest first, `limit` + 1 at most (module docstring). `columns`
    begins with `seq`."""
    begun = clock()
    with connection.transaction():
        reach = _known(connection, asked) if asked.reader is None else _reach(connection, asked)
        connection.execute(PINNED)
        occurring: Ranges | None = None
        if "action" in asked.filters:
            _whole, by_action, keys, _own = _scope(asked, reach)
            statement = occurring_statement(by_action, keys or [], asked.filters["action"])
            named = connection.execute(*statement).fetchall()
            occurring = [(key, action) for _newest, key, action in named if key is not None]
            at = min(at, named[0][0] + 1)  # a newer row may have an action these do not name
        runs = runs_of(asked, occurring, reach)
        found = _walk(connection, asked, runs, at, limit=limit, columns=columns, until=begun + PAGE_SECONDS)
        if asked.reader is None and found.reached is not None:
            # no row of the organization lies between the place reached and its next row, where the next page begins
            below = connection.execute(*next_statement(asked, found.reached)).fetchone()
            found = Page(found.records, None if below is None else int(below[0]) + 1)
        elif reach and found.reached is not None:
            low = _readable_low(connection, asked, reach, found.reached, at)
            passed = [int(record[0]) for record in found.records[-1:]] + ([] if low is None else [low])
            if passed:  # the oldest row found is one: an own action, which may name no workgroup, is not in `low`
                found = Page(found.records, min(passed))
            else:  # it passed nothing the member reads, so nothing of it may show: one step by the readable rows
                runs = runs_of(asked, occurring)
                found = _walk(connection, asked, runs, at, limit=limit, columns=columns, until=begun)
        connection.execute(RELEASED)
    return found
