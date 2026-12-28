"""A page of an organization's audit in bounded steps, whatever its filters (ADR-1191, V49.PR3723 of
docs/platform/hub-call-inventory).

One statement with every filter and `ORDER BY seq DESC LIMIT` reads the audit until the page is full: for a rare action,
an absent one or a time far back that is every row of the organization. `page` goes down from the cursor in steps
instead:

- **Runs.** A run is a set of index ranges that together hold every row the page can have: the rows of the
  organization, a workgroup, a task, a session, a target, an actor or a person, or of an organization or a workgroup by
  action (a dotted group is one range per action there are rows of, `occurring_statement`). One statement asks every run
  that fits the filters for its next entries, from the indexes alone, with the filters the index holds already applied:
  at most `FIRST_ENTRIES` per run in the first step and twice as many in each further one, up to `ENTRIES`. The run that
  gets furthest down leads the step: it proves the most, so a rare action leads a long task and a short task a frequent
  action.
- **Rows.** The leading run's candidates, at most `ROWS` in at most `PLACES` places of the table, are read by their
  `seq`, named to the system ahead (`agent_hub.events.ahead`), and every filter is applied to them. No other row is
  read from the table.
- **Time window.** A row's `at` does not follow from its `seq`: a row that waited for its place keeps its old `at`
  (`agent_hub.audit.readwait`). So a page looks where the newest row of the window lies and goes on there: an admin's
  before its first step when the window has an end, unless it goes down a task or a session, whose entries hold their
  time, and every page after a step without a row (**Jump** below).

The page ends when it is full, when the leading run has no further entry, or when a further step - as long as its
longest one, twice as long while the steps still grow - would end after `PAGE_SECONDS`, counted from its first
statement. In the last case it may hold fewer rows than asked for, even none, and its cursor names the place it reached:
the next page goes on there, so no row is lost or repeated.

**Only readable rows.** Every range holds rows the reader may read and no other, so nothing of the answer - the rows,
where a page ends, its cursor, a total - tells that others exist. The key of each index begins with the organization: a
row of another one, or of none, that names the same workgroup, task, session, actor or person lies in no range, and one
of these the organization does not know has an empty range. An admin reads every row of the organization; a task or a
session is one range per workgroup its rows name (`places_statement`) and one of its rows without. A member who is no
admin reads the rows of the workgroups the member reads and own actions, so every run is made of ranges of these
workgroups and one of the member's own. What another row can still change is time alone: how long the database takes for
a step decides whether a page takes a further one.

**Target.** Only a member's list with `target` comes here: the rows of the target in each readable workgroup and the
member's own actions on it, whose number `count_statement` also bounds for the total of a history. An admin reads every
row of the target, so its newest ones are a window that tells nothing
(`agent_hub.audit.query.target_window_statement`).

**Jump.** For an admin `_jump` finds the newest row of the organization in the window below a position from the index
`audit_org_day`, one probe per UTC day between the organization's first and last one, at most `DAYS` a statement; the
first and the last day hold rows outside the window, of which it passes at most `EDGE`. For a member `_top` finds the
place above which the readable workgroups have no row in the window from `hub.audit_prefix_count`
(`agent_hub.audit.counts`): the kept `seq` range of the rows of a workgroup and an action or group per day and, for at
most `FINE` workgroups, per ten minutes at both ends of the window; above the last row counted it is the newest row of
these workgroups. The ranges of the workgroups begin there, while the member's own actions, which no count holds, are
passed from their index in steps. Where neither answers within its bound or its time the page takes an ordinary step.
"""

from __future__ import annotations

import time
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, replace
from datetime import UTC, date, datetime, timedelta
from typing import Any
from uuid import UUID

import psycopg

from agent_hub.audit import period
from agent_hub.events import ahead, totals

Connection = psycopg.Connection[Any]
clock = time.monotonic
PAGE_SECONDS = 0.03
"""The time a page plans its steps for, as `agent_hub.events.read.PAGE_SECONDS`: a page whose rows come from the disk
ends after fewer of them instead of taking longer than the 100 ms of its call."""
ENTRIES = 5000
"""The index entries one step reads per run at most, spread over its ranges; of wide ones fewer (`Kind.weight`)."""
FIRST_ENTRIES = 1000
"""The same of a page's first step. On a cold cache 5,000 entries are some 60 blocks read one after the other, 17 ms of
a page of one row; most pages need no more than these."""
ROWS = 250
"""The rows one step reads from the table at most, as `agent_hub.audit.query.TARGET_SCAN`; a page needs up to 201."""
ROWS_MIN = 25
"""The rows a step reads for a page that needs fewer: a filter may throw them away."""
PLACE = 300
"""The rows whose entries fill about one block of the primary key: rows of the same `seq // PLACE` share it."""
PLACES = 15
"""The places (`PLACE`) one step reads rows of at most. The blocks of the primary key are read one after the other, only
those of the table together: 50 rows far apart took 77 ms on a cold cache. The time is looked at between two steps, so
this bounds what one may take; a page of rows far apart takes several while they are fast."""
RANGE_MIN = 20
"""The entries of a range one step reads at least, however many ranges its run has."""
RANGES = 100
"""The most ranges by action of a run, and the most workgroups of an admin's task or session. A group of more actions
(`read`) is most of what an organization writes: its rows are found among all rows of the organization or the
workgroup."""
PINNED = f"{totals.PINNED}; SET LOCAL enable_incremental_sort = off"
RELEASED = f"{totals.RELEASED}; SET LOCAL enable_incremental_sort TO DEFAULT"
"""Around the statements of the indexes: each asks for an order only its own index yields (`scan_statement`). A table
without statistics would otherwise be read through an index that yields the first column of the order alone, the rest
sorted: every row of the organization for the ranges of a few actions."""
EDGE = 5000
"""The entries `_jump` passes in the first and in the last day of a window at most."""
DAYS = 100
"""The days one statement of `_jump` probes at most: on a cold cache each is a block of its own."""
FINE = 25
"""The most workgroups whose ten minutes `_top` reads at the ends of a window, up to 288 each."""
PARTS = 10_000
"""The kept counts `_top` reads per level at most, spread over the workgroups; a window with more days is not looked
up."""
DAY = "((at AT TIME ZONE 'UTC')::date)"
"""The UTC day of a row, as `audit_org_day` holds it."""
PERSONS = "actor_kind NOT IN ('device', 'main_agent', 'subagent')"
"""The rows of `audit_own_task`, `audit_own_session` and `audit_own_target`: a person's own action is of no other kind,
since a device and a session have IDs of their own."""
_TEN_MINUTES, _ONE_DAY = timedelta(minutes=10), timedelta(days=1)
_FIRST, _LAST = datetime.min.replace(tzinfo=UTC), datetime.max.replace(tzinfo=UTC)


@dataclass(frozen=True)
class Kind:
    """A kind of index range: its index, whose key is the organization, the columns `key` and `seq`, newest first; the
    columns beside it by which its entries are filtered before a row is read from the table; the condition of a partial
    index the key does not state; and whether the key holds `(- seq)` in place of `seq DESC`. It does where another
    index yields the order otherwise: `audit_wg` that of the workgroup of a session, a task or a target, `audit_session`
    and `audit_task` that of a member's own actions on them, each with the rows of everybody else to pass.
    `audit_org_target_newest` yields that of own actions on a target, but holds `seq > 0`, which no search states.
    `weight`: a step reads that part of its entries, so that wide ones fill no more blocks than those of the others."""

    index: str
    key: tuple[str, ...] = ()
    holds: frozenset[str] = frozenset()
    only: str = ""
    negated: bool = False
    weight: int = 1


_TIMED = frozenset({"action", "at"})
_PLACED = frozenset({"action", "at", "wg_id"})
ORG = Kind("audit_org")
ORG_ACTION = Kind("audit_org_action", ("action",), frozenset({"at"}))
WG = Kind("audit_wg", ("wg_id",), frozenset({"at"}))
WG_ACTION = Kind("audit_wg_action", ("wg_id", "action"), frozenset({"at"}))
ACTOR = Kind("audit_actor", ("actor_id",), _PLACED)
PERSON = Kind("audit_on_behalf_of", ("on_behalf_of",), _TIMED)
TASK = Kind("audit_org_task", ("task_id", "wg_id"), _TIMED, negated=True)
SESSION = Kind("audit_org_session", ("session_id", "wg_id"), _TIMED, negated=True)
OWN_TASK = Kind("audit_own_task", ("actor_id", "task_id"), _PLACED, PERSONS, negated=True)
OWN_SESSION = Kind("audit_own_session", ("actor_id", "session_id"), _PLACED, PERSONS, negated=True)
TARGET = Kind("audit_org_target_wg", ("target_id", "wg_id"), _TIMED, negated=True, weight=2)
"""The rows of a target in a workgroup; those without one are in no such range. A target is a text: an entry takes some
150 bytes, so 5,000 of them fill 100 blocks (V49.PR4070)."""
OWN_TARGET = Kind("audit_own_target", ("actor_id", "target_id"), _PLACED, PERSONS, negated=True, weight=2)
_NARROW = {"task": (TASK, OWN_TASK), "session": (SESSION, OWN_SESSION), "target": (TARGET, OWN_TARGET)}
"""The filters whose rows are ranges by workgroup, with those of a member's own actions; `target` for a member alone."""
_TEXTS = frozenset({"action", "target_id"})
"""The key columns that are text; every other one is an ID."""
_BY_ACTOR = (ACTOR, OWN_TASK, OWN_SESSION, OWN_TARGET)
"""The ranges of a member's own actions, which no count of a workgroup holds (`_top`)."""

Range = tuple[Kind, tuple[Any, ...]]
"""A range: its kind and the values of its key. The last one may be None: the rows of a task or a session without a
workgroup."""
Run = tuple[Range, ...]


@dataclass(frozen=True)
class Asked:
    """What a page asks for: the filters by name (`agent_hub.audit.query.FILTERS`, `target` only with a `reader`), the
    time window `since <= at < until`, and every condition of a row in SQL (`clauses`, `params`). `reader`: None for an
    admin, else the member and the workgroups of the organization the member reads."""

    org: UUID
    filters: Mapping[str, Any]
    since: datetime | None
    until: datetime | None
    clauses: Sequence[str]
    params: Sequence[Any]
    reader: tuple[UUID, frozenset[UUID]] | None = None

    @property
    def workgroups(self) -> list[UUID] | None:
        """The workgroups that hold every row of the page but a member's own actions (`own`); None: every row of the
        organization, whatever its workgroup."""
        wg = self.filters.get("wg")
        if self.reader is None:
            return None if wg is None else [wg]
        member, readable = self.reader
        if wg is None:  # every row of the filter `actor` = the member is an own action
            return [] if self.filters.get("actor") == member else sorted(readable)
        return [wg] if wg in readable else []

    @property
    def own(self) -> UUID | None:
        """The member whose own actions may be rows of the page outside of `workgroups`."""
        if self.reader is None:
            return None
        member, readable = self.reader
        return (
            member if self.filters.get("actor", member) == member and self.filters.get("wg") not in readable else None
        )


@dataclass(frozen=True)
class Page:
    """The records found, newest first (more than asked for: the page is full), and the `seq` below which the next page
    goes on when it is not full, None at the end."""

    records: list[tuple[Any, ...]]
    reached: int | None


def occurring_statement(org: UUID, wgs: Sequence[UUID] | None, action: str) -> tuple[str, dict[str, Any]]:
    """The statement that finds, one row each, which actions of the filter `action` each of the workgroups `wgs` (None:
    the organization, named null) has rows of, and its parameters: one probe of `audit_wg_action` or `audit_org_action`
    per action found and at most one more than `RANGES`. `/` follows `.` in the order of the column (collation "C"), so
    the bounds hold the action and its dotted group alone. The rows say which actions there are, never the code, whose
    list no longer names an action the hub stopped writing."""

    def probe(key: str, above: str) -> str:
        wg = "" if wgs is None else f" AND a.wg_id = {key}"
        return (
            f"(SELECT a.action FROM hub.audit AS a WHERE a.org_id = %(org)s{wg} AND a.action {above}"
            " AND a.action < %(action)s || '/' ORDER BY a.action LIMIT 1)"
        )

    keys = "(SELECT NULL::uuid)" if wgs is None else "unnest(%(wgs)s::uuid[])"
    return (
        "WITH RECURSIVE occurring (id, action) AS ("
        f"SELECT k.id, {probe('k.id', '>= %(action)s')} FROM {keys} AS k (id)"
        f" UNION ALL SELECT o.id, {probe('o.id', '> o.action')} FROM occurring AS o WHERE o.action IS NOT NULL)"
        f" SELECT o.id, o.action FROM occurring AS o WHERE o.action IS NOT NULL LIMIT {RANGES + 1}",
        {"org": org, "action": action, **({} if wgs is None else {"wgs": list(wgs)})},
    )


def places_statement(org: UUID, kind: Kind, value: UUID) -> tuple[str, dict[str, Any]]:
    """The statement that finds the workgroups the organization's rows of a task or a session (`kind`) name, one probe
    of its index each and at most one more than `RANGES`, and its parameters. The order names `(- seq)` as well:
    `audit_wg` yields that of the workgroups alone, with every other row of them to pass."""
    rows = f"SELECT a.wg_id FROM hub.audit AS a WHERE a.org_id = %(org)s AND a.{kind.key[0]} = %(value)s AND a.wg_id"
    first = "ORDER BY a.wg_id, (- a.seq) LIMIT 1"
    return (
        f"WITH RECURSIVE places (id) AS ((SELECT ({rows} IS NOT NULL {first}))"
        f" UNION ALL SELECT ({rows} > p.id {first}) FROM places AS p WHERE p.id IS NOT NULL)"
        f" SELECT p.id FROM places AS p WHERE p.id IS NOT NULL LIMIT {RANGES + 1}",
        {"org": org, "value": value},
    )


def narrow_run(connection: Connection, asked: Asked, name: str) -> Run | None:
    """The run of the filter `task`, `session` or, for a member, `target`: its rows in each of the page's workgroups and
    a member's own, for an admin those of every workgroup they name and those without one; None when they name more than
    `RANGES`."""
    kind, mine = _NARROW[name]
    value, places = asked.filters[name], list[UUID | None](asked.workgroups or [])
    if asked.workgroups is None:
        found = connection.execute(*places_statement(asked.org, kind, value)).fetchall()
        if len(found) > RANGES:
            return None
        places = [*(row[0] for row in found), None]
    own: Run = () if asked.own is None else ((mine, (asked.own, value)),)
    return (*own, *((kind, (value, place)) for place in places))


def runs_of(asked: Asked, occurring: Sequence[tuple[UUID | None, str]] | None = None) -> list[Run]:
    """The runs of a page but those of a task, a session or a target (`narrow_run`), each complete by itself; one
    without a range says that no row fits. `occurring`: the workgroups and actions of the filter `action` there are rows
    of (`occurring_statement`), None without that filter."""
    wgs, person = asked.workgroups, asked.filters.get("on_behalf_of")
    own: Run = () if asked.own is None else ((ACTOR, (asked.own,)),)
    runs: list[Run] = [(*own, *(((ORG, ()),) if wgs is None else ((WG, (wg,)) for wg in wgs)))]
    if occurring is not None and len(occurring) <= RANGES:
        by_action = ((ORG_ACTION, (name,)) if wgs is None else (WG_ACTION, (wg, name)) for wg, name in occurring)
        runs.append((*own, *by_action))
    actor = asked.filters.get("actor")
    if actor is not None and (asked.reader is None or actor == asked.reader[0]):
        runs.append(((ACTOR, (actor,)),))
    if person is not None and asked.reader is None:
        runs.append(((PERSON, (person,)),))
    return list(dict.fromkeys(runs))


def _fits(kind: Kind, asked: Asked) -> str:
    """The filters the index of `kind` holds, as a condition of its entries."""
    fits = ["wg_id = %(wg)s"] if "wg_id" in kind.holds and "wg" in asked.filters else []
    if "action" in kind.holds and "action" in asked.filters:
        fits.append("(action = %(action)s OR left(action, %(dotted)s) = %(action)s || '.')")
    if "at" in kind.holds:
        fits += _inside(asked)
    return " AND ".join(fits) or "true"


def _inside(asked: Asked) -> list[str]:
    """The time window as conditions."""
    inside = [] if asked.since is None else ["at >= %(since)s"]
    return inside if asked.until is None else [*inside, "at < %(until)s"]


def _named(asked: Asked) -> dict[str, Any]:
    dotted = len(asked.filters.get("action", "")) + 1
    return {**asked.filters, "dotted": dotted, "org": asked.org, "since": asked.since, "until": asked.until}


def _key(kind: Kind, arm: int, *, nowhere: bool) -> tuple[str, str, str, list[str]]:
    """Of the ranges of a kind in one statement (`scan_statement`): what lists their values, the condition of their
    entries, the column of their order beside `seq`, and the names of the parameters, one per value. `nowhere`: the last
    value is the missing workgroup."""
    columns, last = ("org_id", *kind.key), len(kind.key) - 1
    conditions = ["org_id = %(org)s"] if kind.key else ["org_id >= %(org)s AND org_id <= %(org)s"]
    names, lists = list[str](), list[str]()
    for place, column in enumerate(kind.key):
        if nowhere and place == last:
            conditions.append(f"{column} IS NULL")
            continue
        names.append(f"key{arm}_{place}")
        lists.append(f"%({names[-1]})s::{'text' if column in _TEXTS else 'uuid'}[]")
        value = f"k.v{place}"
        conditions.append(f"{column} >= {value} AND {column} <= {value}" if place == last else f"{column} = {value}")
    if kind.only:
        conditions.append(kind.only)
    values = ", ".join(f"v{place}" for place in range(len(lists)))
    source = f"unnest({', '.join(lists)}) AS k ({values})" if lists else "(SELECT 1) AS k (one)"
    return source, " AND ".join(conditions), columns[-1], names


def scan_statement(
    asked: Asked, runs: Sequence[Run], at: int, entries: int, *, top: int | None = None, most: int | None = None
) -> tuple[str, dict[str, Any]]:
    """The statement of the next entries of each run below `at`, at most `entries` per run (`most`: per range), and its
    parameters: per range the number of its run, how many entries were asked for and found, the oldest of them and the
    newest `ROWS` that fit (`_fits`), newest first. `top`: the ranges but those of a member's own actions begin there
    (`_top`).

    Each range is one lateral search. The last column before `seq` in its index is named as a range of one value and
    stands in the order: only its own index returns that order for the key, and `PINNED` keeps the planner from sorting,
    so no plan reads another index, also where the table has no statistics. With `=` the column would be a constant and
    the order `seq` alone, which the primary key returns as well. One kind is chosen by its cost alone: `WG_ACTION`,
    whose order `audit_org_action` returns too, with the rows of the other workgroups to pass."""
    params, arms = _named(asked), list[str]()
    for number, run in enumerate(runs):
        groups = dict[tuple[Kind, bool], list[tuple[Any, ...]]]()
        for kind, values in run:
            groups.setdefault((kind, values[-1:] == (None,)), []).append(values)
        for (kind, nowhere), ranges in groups.items():
            arm, fits = len(arms), _fits(kind, asked)
            source, conditions, last, names = _key(kind, arm, nowhere=nowhere)
            params.update({name: [values[place] for values in ranges] for place, name in enumerate(names)})
            params[f"below{arm}"] = at if top is None or kind in _BY_ACTOR else min(at, top + 1)
            below, newest = f"seq < %(below{arm})s::bigint", "seq DESC"
            if kind.negated:
                below, newest = f"(- seq) > - %(below{arm})s::bigint", "(- seq)"
            enough = ROWS if fits == "true" else entries  # without a filter more entries find no further candidate
            params[f"most{arm}"] = most or max(RANGE_MIN, min(enough, entries // (len(run) * kind.weight)))
            arms.append(
                f"SELECT {number} AS run, %(most{arm})s::bigint AS most, s.counted, s.low, s.fitting"
                f" FROM {source} CROSS JOIN LATERAL (SELECT count(*) AS counted, min(e.seq) AS low,"
                f" (array_agg(e.seq ORDER BY e.seq DESC) FILTER (WHERE e.fits))[1:{ROWS}] AS fitting"
                f" FROM (SELECT seq, {fits} AS fits FROM hub.audit WHERE {conditions}"
                f" AND {below} ORDER BY {last}, {newest} LIMIT %(most{arm})s) AS e) AS s"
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


def _scan(
    connection: Connection, asked: Asked, runs: Sequence[Run], at: int, *, top: int | None, take: int, entries: int
) -> Step:
    """The step of the run that gets furthest down from `at`, of equal ones that with the fewest candidates."""
    found = connection.execute(*scan_statement(asked, runs, at, entries, top=top)).fetchall()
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


def _cut(asked: Asked) -> tuple[date | None, date | None]:
    """The first and the last UTC day of the window, None where it has no end; an end at midnight does not touch the day
    it names."""
    first = None if asked.since is None else asked.since.astimezone(UTC).date()
    last = None if asked.until is None else (asked.until.astimezone(UTC) - timedelta(microseconds=1)).date()
    return first, last


def days_statement(asked: Asked) -> tuple[str, dict[str, Any]]:
    """The statement that finds the first and the last day of the window between those of the organization's rows, two
    probes, and its parameters; no row for an organization without rows."""
    first, last = _cut(asked)
    end = f"(SELECT {DAY} FROM hub.audit WHERE org_id = %(org)s ORDER BY {DAY}"
    return (
        "SELECT greatest(%(first)s::date, d.first), least(%(last)s::date, d.last)"
        f" FROM (SELECT {end} LIMIT 1) AS first, {end} DESC LIMIT 1) AS last OFFSET 0) AS d WHERE d.first IS NOT NULL",
        {"org": asked.org, "first": first, "last": last},
    )


def jump_statement(asked: Asked, first: date, last: date, at: int) -> tuple[str, dict[str, Any]]:
    """The statement that finds the newest row of the organization in the time window below `at` on the days `first` to
    `last`, and its parameters: one probe per UTC day. In a day the window cuts it passes at most `EDGE` entries outside
    the window. The second column is the newest entry at which such a search ended without a row: when it is newer than
    the row found, a further search goes on below it."""
    params: dict[str, Any] = {**_named(asked), "at": at, "first": first, "last": last}
    params["cut"] = [day for day in _cut(asked) if day is not None]
    rows = f"FROM hub.audit WHERE org_id = %(org)s AND {DAY} = d.day::date AND (- seq) > - %(at)s::bigint"
    rows += " ORDER BY (- seq)"
    inside = " AND ".join(_inside(asked))
    return (
        "SELECT max(f.seq), max(CASE WHEN f.seq IS NULL AND d.day::date = ANY(%(cut)s::date[])"
        f" THEN (SELECT seq {rows} OFFSET {EDGE - 1} LIMIT 1) END)"
        " FROM generate_series(%(first)s::date::timestamp, %(last)s::date::timestamp, interval '1 day') AS d (day)"
        " CROSS JOIN LATERAL (SELECT CASE WHEN d.day::date = ANY(%(cut)s::date[])"
        f" THEN (SELECT e.seq FROM (SELECT seq, at {rows} LIMIT {EDGE}) AS e WHERE {inside} LIMIT 1)"
        f" ELSE (SELECT seq {rows} LIMIT 1) END AS seq OFFSET 0) AS f",
        params,
    )


Days = tuple[date, date]


def _days(connection: Connection, asked: Asked) -> Days | None:
    """The first and the last day of the window the organization can have rows on, None without one."""
    found = connection.execute(*days_statement(asked)).fetchone()
    return None if found is None or found[0] > found[1] else (found[0], found[1])


def _jump(connection: Connection, asked: Asked, days: Days, at: int, *, until: float) -> tuple[int, int] | None:
    """The two places of `jump_statement` over all `days`, 0 for none, at most `DAYS` of them a statement; None when the
    time `until` (`clock`) passed before all were probed."""
    newest, edge, last = 0, 0, days[1]
    while True:
        first = max(days[0], last - timedelta(days=min(DAYS - 1, (last - days[0]).days)))
        found = connection.execute(*jump_statement(asked, first, last, at)).fetchall()[0]
        newest, edge = max(newest, found[0] or 0), max(edge, found[1] or 0)
        if first == days[0]:
            return newest, edge
        if clock() >= until:
            return None
        last = first - _ONE_DAY


def top_statement(asked: Asked, wgs: Sequence[UUID], at: int) -> tuple[str, dict[str, Any]]:
    """The statement that finds the largest `seq` below `at` a row of the workgroups `wgs` in the time window can have,
    and its parameters: that `seq` (null without a row) and whether a workgroup has more counts than were read, at most
    `PARTS` per level over all workgroups. A part the window cuts, of ten minutes or, for more than `FINE` workgroups,
    of a day, counts as a whole. Rows not counted yet are bounded by the newest one of these workgroups, one probe each:
    whether a row of anybody else is counted plays no part."""
    fine = len(wgs) <= FINE
    smallest = _TEN_MINUTES if fine else _ONE_DAY
    low, high = period.floor(asked.since or _FIRST, smallest), period.ceil(asked.until or _LAST, smallest)
    counts = (
        "SELECT max(least(c.last_seq, %(at)s::bigint - 1)) FILTER (WHERE c.first_seq < %(at)s::bigint) AS top,"
        " count(*) >= %(most)s AS more FROM (SELECT first_seq, last_seq FROM hub.audit_prefix_count"
        " WHERE wg_id = k.id AND org_id = %(org)s AND prefix = %(prefix)s AND minutes = {part}"
        " AND start >= {low} AND start < {high} ORDER BY start DESC LIMIT %(most)s) AS c"
    )
    newest = (
        "SELECT seq FROM hub.audit WHERE org_id = %(org)s AND wg_id >= k.id AND wg_id <= k.id"
        " AND seq < %(at)s::bigint ORDER BY wg_id, seq DESC LIMIT 1"
    )
    return (
        "SELECT greatest(found.top, CASE WHEN newest.seq > folded.seq THEN newest.seq END), found.more"
        " FROM hub.audit_count_cursor AS folded CROSS JOIN"
        f" (SELECT max(r.seq) AS seq FROM unnest(%(wgs)s::uuid[]) AS k (id) CROSS JOIN LATERAL ({newest}) AS r)"
        " AS newest CROSS JOIN"
        " (SELECT max(p.top) AS top, bool_or(p.more) AS more FROM unnest(%(wgs)s::uuid[]) AS k (id)"
        f" CROSS JOIN LATERAL ({period.arms(counts, (10, 1440) if fine else (1440,))}) AS p) AS found"
        " WHERE folded.id = 1",
        {
            "org": asked.org,
            "wgs": list(wgs),
            "at": at,
            "prefix": f"{asked.filters['action']}." if "action" in asked.filters else "",
            "most": max(1, PARTS // len(wgs)),
            **period.named(period.ends(low, high, (_ONE_DAY,) if fine else ())),
        },
    )


def _top(connection: Connection, asked: Asked, at: int) -> int | None:
    """The place above which the page's workgroups have no row in the window below `at`, 0 when they have none at all.
    None: not known, since a workgroup has more counts than are read."""
    wgs = asked.workgroups
    if not wgs:
        return 0
    top, more = connection.execute(*top_statement(asked, wgs, at)).fetchall()[0]
    return None if more else int(top or 0)


def _walk(
    connection: Connection, asked: Asked, runs: Sequence[Run], at: int, *, limit: int, columns: str, until: float
) -> Page:
    """Steps from `at` down until the page is full, the end is reached or a further step would not end before the time
    `until` (`clock`), and always one."""
    begun, longest, records = clock(), 0.0, list[tuple[Any, ...]]()
    entries = min(FIRST_ENTRIES, ENTRIES)
    windowed = asked.since is not None or asked.until is not None
    short = any(kind in pair for run in runs for kind, _values in run for pair in _NARROW.values())
    look = asked.until is not None and not short  # else the first step looks where the search would only lead it
    days: Days | None = None
    top: int | None = None
    while all(runs):  # a run without a range has no row, and each run holds every row of the page
        passed = False  # whether the search itself was the step: it passed entries of the window's edge alone
        if look and asked.reader is None:
            days = days or _days(connection, asked)
            jumped = (0, 0) if days is None else _jump(connection, asked, days, at, until=until)
            if jumped == (0, 0):
                break
            if jumped is not None:
                at, passed = max(jumped) + 1, jumped[0] < jumped[1]
        elif look and (top is None or top >= at - 1):
            top = _top(connection, asked, at)
        low: int | None = at - 1
        seqs, found = list[int](), list[tuple[Any, ...]]()
        if not passed:
            take = max(limit + 1 - len(records), ROWS_MIN)
            low, seqs = _scan(connection, asked, runs, at, top=top, take=take, entries=entries)
        if seqs:
            connection.execute(ahead.ON)
            found = connection.execute(*rows_statement(asked, columns, seqs)).fetchall()
            connection.execute(ahead.OFF)
        records += sorted(found, key=lambda record: -record[0])
        if low is None or len(records) > limit:
            break
        at, look, now = low, windowed and not found, clock()
        begun, longest = now, max(longest, now - begun)
        if now + longest * (2 if entries < ENTRIES else 1) >= until:
            return Page(records, at)
        entries = min(2 * entries, ENTRIES)
    return Page(records, None)


def page(connection: Connection, asked: Asked, *, at: int, limit: int, columns: str) -> Page:
    """The rows below `at` that meet every condition, newest first, `limit` + 1 at most (module docstring). `columns`
    begins with `seq`."""
    begun = clock()
    with connection.transaction():
        connection.execute(PINNED)
        # a newer row may have an action or a workgroup the next two statements do not name
        at = min(at, connection.execute("SELECT coalesce(max(seq), 0) FROM hub.audit").fetchall()[0][0] + 1)
        occurring: list[tuple[UUID | None, str]] | None = None
        if "action" in asked.filters:
            statement = occurring_statement(asked.org, asked.workgroups, asked.filters["action"])
            occurring = [(wg, action) for wg, action in connection.execute(*statement).fetchall()]
        narrow = [narrow_run(connection, asked, name) for name in _NARROW if name in asked.filters]
        runs = [*(run for run in narrow if run is not None), *runs_of(asked, occurring)]
        found = _walk(connection, asked, runs, at, limit=limit, columns=columns, until=begun + PAGE_SECONDS)
        connection.execute(RELEASED)
    return found


def count_statement(asked: Asked, run: Run, entries: int, most: int) -> tuple[str, dict[str, Any]]:
    """The statement that counts the rows of a member's run of a target (`narrow_run`) that meet the filters and the
    window, at most `most` + 1, and its parameters. It reads the first `entries` of all ranges together, from their
    indexes alone, however many workgroups there are; NULL when these do not settle the number: there are more of them,
    and at most `most` of the first ones fit. So only rows the member may read decide whether a number is named. An own
    action in one of the run's workgroups is an entry of both ranges and counts in that of the workgroup."""
    params = _named(asked) | {"entries": entries, "most": most}
    params["known"] = [values[1] for kind, values in run if kind is TARGET]
    arms = list[str]()
    for kind in dict.fromkeys(kind for kind, _values in run):
        ranges, fits = [values for of, values in run if of is kind], _fits(kind, asked)
        if kind is OWN_TARGET:
            fits += " AND (wg_id IS NULL OR wg_id <> ALL(%(known)s::uuid[]))"
        source, conditions, last, names = _key(kind, len(arms), nowhere=False)
        params.update({name: [values[place] for values in ranges] for place, name in enumerate(names)})
        arms.append(
            f"SELECT r.fits FROM {source} CROSS JOIN LATERAL (SELECT {fits} AS fits FROM hub.audit WHERE {conditions}"
            f" ORDER BY {last}, (- seq) LIMIT %(entries)s::bigint + 1) AS r"
        )
    found = " UNION ALL ".join(arms)
    return (
        "SELECT CASE WHEN c.counted > %(most)s::bigint OR NOT EXISTS"
        f" (SELECT 1 FROM ({found}) AS e LIMIT 1 OFFSET %(entries)s::bigint) THEN c.counted END AS total"
        " FROM (SELECT count(*) AS counted FROM"
        f" (SELECT 1 FROM (SELECT e.fits FROM ({found}) AS e LIMIT %(entries)s::bigint) AS h"
        " WHERE h.fits LIMIT %(most)s::bigint + 1) AS f) AS c",
        params,
    )


def task_run(connection: Connection, asked: Asked) -> Run | None:
    """The ranges of every row of the task the reader may read, whatever the other filters (`narrow_run`)."""
    return narrow_run(connection, replace(asked, filters={"task": asked.filters["task"]}), "task")


def newest_statement(asked: Asked, run: Run, head: int, most: int) -> tuple[str, dict[str, Any]]:
    """The statement of the newest `most` entries (at most `ROWS`) of each range of a run up to `head`, whatever the
    filters and the window, and its parameters (`scan_statement`)."""
    return scan_statement(replace(asked, filters={}, since=None, until=None), [run], head + 1, ENTRIES, most=most)


def task_rows_statement(asked: Asked, run: Run, low: int, high: int, columns: str) -> tuple[str, list[Any]]:
    """The statement that reads `columns` of the rows from `low` to `high` in the ranges of `task_run`, each row once,
    and its parameters: per workgroup a range of `audit_org_task`, and of a member's own actions those outside of these
    workgroups from `audit_own_task`. The member is that of the run, never `Asked.own`: another filter of the page may
    keep none of these actions, but they count among the newest rows of the task. The places are bounds of `(- seq)`,
    which no other index of these columns holds: with `seq` a table without statistics was read by all rows of the
    workgroup between them (`audit_wg`)."""
    places = [values[1] for kind, values in run if kind is TASK]
    known = [place for place in places if place is not None]
    rows = f"SELECT {columns} FROM hub.audit WHERE org_id = %s AND task_id = %s"
    rows += " AND (- seq) >= %s::bigint AND (- seq) <= %s::bigint"
    key = [asked.org, asked.filters["task"], -high, -low]
    listed = ", ".join(f"r.{name.strip()}" for name in columns.split(","))
    arms = [
        f"SELECT {listed} FROM unnest(%s::uuid[]) AS k (id) CROSS JOIN LATERAL ({rows} AND wg_id = k.id OFFSET 0) AS r"
    ]
    params: list[Any] = [known, *key]
    if len(known) < len(places):
        arms.append(f"{rows} AND wg_id IS NULL")
        params += key
    for member in (values[0] for kind, values in run if kind is OWN_TASK):
        arms.append(f"{rows} AND actor_id = %s AND {PERSONS} AND (wg_id IS NULL OR wg_id <> ALL(%s::uuid[]))")
        params += [*key, member, known]
    return " UNION ALL ".join(arms), params
