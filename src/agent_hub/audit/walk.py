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
- **Many workgroups.** The bounds hold for all ranges of a run together. The rows of a member of more than `RANGES`
  workgroups (`Asked.many`) lie in more ranges than one statement opens, so each range has a place of its own down to
  which it is known (`Entries`): first its newest entry (`Entries.search`), then a step reads further those that are
  known the least far, and the page is certain down to the highest of all places. An entry found below it waits for a
  later step. The search is one index probe per workgroup, the only work that grows with their number; with `action` the
  probe that finds the action answers its newest entry too (`occurring_statement`). Each of them may be a block of its
  own on the disk. So it is done for a part of them at a time and ends with the time of the page: the cursor then also
  names how many are searched, those with the newest places, some 40 to 50, and the place above which no other one
  searched has a row (`agent_hub.audit.search`), and the next page searches the others. A search through several pages
  is no list of rows but says where they are: the pages behind it go down the ranges of these workgroups alone, as for a
  member of no others, to that place (`_down_to`), and only there a new search begins. So each search gets the list at
  least as many entries further down as workgroups are kept, and one busy workgroup all of its rows above the others'. A
  place must be that of a row of the window for this: where the newest entry of a range does not fit, the search looks
  further down it, unless enough other workgroups have a newer place. All pages of the search a list begins with read
  down from the newest row there was when it began (`agent_hub.audit.bound`), so a row written meanwhile is left out in
  every workgroup alike, searched already or not, until the list is loaded again. A right given or withdrawn meanwhile
  begins the search again below the same row, also when at most `RANGES` workgroups are left to search.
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
member's own actions on it, from which `counted` also takes the total of a history. An admin reads every
row of the target, so its newest ones are a window that tells nothing
(`agent_hub.audit.query.target_window_statement`).

**Jump.** For an admin `_jump` finds the newest row of the organization in the window below a position from the index
`audit_org_day`, one probe per UTC day between the organization's first and last one, at most `DAYS` a statement; the
first and the last day hold rows outside the window, of which it passes at most `EDGE` at once and none a second time
(`Days`). For a member `_top` finds the place above which the readable workgroups have no row in the window, from
`hub.audit_prefix_count` (`agent_hub.audit.counts`): the kept `seq` range of the rows of a workgroup and an action or
group per day and, for at most `FINE` workgroups, per ten minutes at both ends of the window; above the last row counted
it is the newest row of these workgroups. The ranges of the workgroups begin there, while the member's own actions,
which no count holds, are passed from their index in steps. For many workgroups each one has its own place
(`Entries.bound`), so a late row of one of them does not hold up the others. Where neither answers within its bound or
its time the page takes an ordinary step.

**Oldest first.** With `Asked.oldest` a page goes up instead, by the same steps and the same bounds. Everything above
reads places from the highest down, and here a row's place is its distance to `LARGEST`, the largest `seq` a cursor
names (`Asked.place`): so the oldest row has the highest place, "newest" reads as "oldest", and no step differs. Only
the statements know the way (`_Way`): they turn a place into a `seq`, read the same indexes backwards and answer places.
Three things follow from the row that is met first. The search for the actions of a filter meets the newest entry of
each, so the oldest one of a range is a probe of its own (`_part_run`). A page looks for its window before its first
step when that has a beginning (`_look`). And the bound of a search of many workgroups is the oldest row, which no later
one precedes: a row written while the list is read stands at its end, and may be missing there until it is read again.
"""

from __future__ import annotations

import math
import time
from collections.abc import Callable, Iterable, Iterator, Mapping, Sequence
from dataclasses import dataclass, replace
from datetime import UTC, date, datetime, timedelta
from functools import cached_property
from typing import Any
from uuid import UUID

import psycopg

from agent_hub.audit import bound, period
from agent_hub.audit.search import LARGEST, Search, digest
from agent_hub.events import ahead, totals

Connection = psycopg.Connection[Any]
clock = time.monotonic
PAGE_SECONDS = 0.03
"""The time a page plans its steps for, as `agent_hub.events.read.PAGE_SECONDS`: a page whose rows come from the disk
ends after fewer of them instead of taking longer than the 100 ms of its call."""
ENTRIES = 5000
"""The index entries one step reads per run at most, over all its ranges; of wide ones fewer (`Kind.weight`)."""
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
RANGES = 100
"""The most ranges by action of a run, the most workgroups of an admin's task or session, and the most of a run one step
reads: each costs a probe of its index however few entries are read, and every one gets some of `FIRST_ENTRIES`. A group
of more actions (`read`) is most of what an organization writes: its rows are found among all rows of the organization
or the workgroup."""
OPENED = 250
"""The most ranges one statement opens over all runs of a page; for many workgroups it is `RANGES`."""
ENDLESS = 1 << 53
"""A place above every row (`agent_hub.audit.query.SEQ_MAX`)."""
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
"""The kept counts a lookup of a window reads per level at most, spread over the workgroups; a window with more days is
not looked up."""
DAY = "((at AT TIME ZONE 'UTC')::date)"
"""The UTC day of a row, as `audit_org_day` holds it."""
PERSONS = "actor_kind NOT IN ('device', 'main_agent', 'subagent')"
"""The rows of `audit_own_task`, `audit_own_session` and `audit_own_target`: a person's own action is of no other kind,
since a device and a session have IDs of their own."""
_TEN_MINUTES, _ONE_DAY = timedelta(minutes=10), timedelta(days=1)
_FIRST, _LAST = datetime.min.replace(tzinfo=UTC), datetime.max.replace(tzinfo=UTC)


@dataclass(frozen=True, eq=False)  # each is one constant, a key of its own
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
_NARROW = {"session": (SESSION, OWN_SESSION), "task": (TASK, OWN_TASK), "target": (TARGET, OWN_TARGET)}
"""The filters whose rows are ranges by workgroup, with those of a member's own actions, that of the fewest rows first;
`target` for a member alone."""
_TEXTS = frozenset({"action", "target_id"})
"""The key columns that are text; every other one is an ID."""
_BY_ACTOR = (ACTOR, OWN_TASK, OWN_SESSION, OWN_TARGET)
"""The ranges of a member's own actions, which no count of a workgroup holds (`_top`)."""

Range = tuple[Kind, tuple[Any, ...]]
"""A range: its kind and the values of its key. The last one may be None: the rows of a task or a session without a
workgroup."""
Run = tuple[Range, ...]
Head = tuple[int, datetime]
"""The newest entry of a range: its `seq` and its time."""


def _workgroup(of: Range) -> UUID | None:
    """The workgroup all rows of a range lie in."""
    kind, values = of
    return values[kind.key.index("wg_id")] if "wg_id" in kind.key else None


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
    oldest: bool = False
    """Whether the page goes from the oldest row up (module docstring, "Oldest first")."""
    view: bytes = b""
    """What a cursor of the page names of its request (`agent_hub.audit.query.org_view`), for the room of a search."""

    def place(self, seq: int) -> int:
        """The place of the row `seq` on the page's way, and of a place its row: the way back is the same."""
        return LARGEST - seq if self.oldest else seq

    @cached_property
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
    def many(self) -> bool:
        """Whether the page's workgroups are too many for one statement (`Entries`): a member's alone can be."""
        return len(self.workgroups or ()) > RANGES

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
    """The records found, in the order asked for (more than asked for: the page is full), and the place below which the
    next page goes on when it is not full, None at the end. `searched`: what a search of many workgroups through several
    pages found, with which the next page goes on, also behind a full one."""

    records: list[tuple[Any, ...]]
    reached: int | None
    searched: Search | None = None


def _parts[T](whole: Sequence[T], most: int) -> Iterator[Sequence[T]]:
    """`whole` in parts of at most `most`."""
    return (whole[start : start + most] for start in range(0, len(whole), most))


def occurring_statement(org: UUID, wgs: Sequence[UUID] | None, action: str) -> tuple[str, dict[str, Any]]:
    """The statement that finds, one row each, which actions of the filter `action` each of the workgroups `wgs` (None:
    the organization, named null) has rows of, with the `seq` and the time of the newest one, and its parameters: one
    probe of `audit_wg_action` or `audit_org_action` per action found and at most one more than `RANGES`. `/` follows
    `.` in the order of the column (collation "C"), so the bounds hold the action and its dotted group alone. The rows
    say which actions there are, never the code, whose list no longer names an action the hub stopped writing."""

    def probe(key: str, above: str) -> str:
        wg = "" if wgs is None else f" AND a.wg_id = {key}"
        return (
            f" CROSS JOIN LATERAL (SELECT a.action, a.seq, a.at FROM hub.audit AS a WHERE a.org_id = %(org)s{wg}"
            f" AND a.action {above} AND a.action < %(action)s || '/' ORDER BY a.action, a.seq DESC LIMIT 1) AS n"
        )

    keys = "(SELECT NULL::uuid)" if wgs is None else "unnest(%(wgs)s::uuid[])"
    return (
        "WITH RECURSIVE occurring (id, action, seq, at) AS ("
        f"SELECT k.id, n.action, n.seq, n.at FROM {keys} AS k (id){probe('k.id', '>= %(action)s')}"
        f" UNION ALL SELECT o.id, n.action, n.seq, n.at FROM occurring AS o{probe('o.id', '> o.action')})"
        f" SELECT o.id, o.action, o.seq, o.at FROM occurring AS o LIMIT {RANGES + 1}",
        {"org": org, "action": action, **({} if wgs is None else {"wgs": list(wgs)})},
    )


def occurring(
    connection: Connection, asked: Asked, wgs: Sequence[UUID] | None
) -> dict[tuple[UUID | None, str], Head] | None:
    """The workgroups of `wgs` and actions of the filter `action` there are rows of, each with its newest entry
    (`occurring_statement`); None when they are more than `RANGES`."""
    rows = connection.execute(*occurring_statement(asked.org, wgs, asked.filters["action"])).fetchall()
    return None if len(rows) > RANGES else {(wg, action): (seq, at) for wg, action, seq, at in rows}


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


def _own_run(asked: Asked) -> Run:
    """The member's own actions, of the narrowest filter there is."""
    if asked.own is None:
        return ()
    for name, (_kind, mine) in _NARROW.items():
        if name in asked.filters:
            return ((mine, (asked.own, asked.filters[name])),)
    return ((ACTOR, (asked.own,)),)


def _part_run(connection: Connection, asked: Asked, wgs: Sequence[UUID]) -> tuple[Run, list[Head]]:
    """The ranges of the workgroups `wgs`, some of a page's many, by the narrowest filter there is, since the others
    would find the same rows among more; and the newest entry of each where the search for the ranges found it."""
    for name, (kind, _mine) in _NARROW.items():
        if name in asked.filters:
            return tuple((kind, (asked.filters[name], wg)) for wg in wgs), []
    found = occurring(connection, asked, wgs) if "action" in asked.filters else None
    if found is None:
        return tuple((WG, (wg,)) for wg in wgs), []
    # the search for the actions meets the newest entry of each, never its oldest one
    return tuple((WG_ACTION, place) for place in found), [] if asked.oldest else list(found.values())


def runs_of(asked: Asked, occurring: Iterable[tuple[UUID | None, str]] | None = None) -> list[Run]:
    """The runs of a page but those of a task, a session or a target (`narrow_run`), each complete by itself, the one of
    every row the reader may read last; one without a range says that no row fits. `occurring`: the workgroups and
    actions of the filter `action` there are rows of (`occurring`), None without that filter or for too many."""
    wgs, person = asked.workgroups, asked.filters.get("on_behalf_of")
    own: Run = () if asked.own is None else ((ACTOR, (asked.own,)),)
    runs = list[Run]()
    if occurring is not None:
        by_action = ((ORG_ACTION, (name,)) if wgs is None else (WG_ACTION, (wg, name)) for wg, name in occurring)
        runs.append((*own, *by_action))
    actor = asked.filters.get("actor")
    if actor is not None and (asked.reader is None or actor == asked.reader[0]):
        runs.append(((ACTOR, (actor,)),))
    if person is not None and asked.reader is None:
        runs.append(((PERSON, (person,)),))
    runs.append((*own, *(((ORG, ()),) if wgs is None else ((WG, (wg,)) for wg in wgs))))
    return [run for number, run in enumerate(runs) if run not in runs[:number]]


def _page_runs(connection: Connection, asked: Asked) -> list[Run]:
    """The runs a page goes down, unless its workgroups are `many`. Each further run is left out that would make one
    statement open more than `OPENED` ranges, the widest filter's first. Only what the reader may read decides."""
    runs = [run for name in _NARROW if name in asked.filters and (run := narrow_run(connection, asked, name))]
    runs += runs_of(asked, occurring(connection, asked, asked.workgroups) if "action" in asked.filters else None)
    kept, opened = list[Run](), 0
    for run in runs:
        if not kept or opened + len(run) <= OPENED:
            kept.append(run)
            opened += len(run)
    return kept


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


def _key(
    kind: Kind, arm: int, ranges: Sequence[tuple[int, tuple[Any, ...]]], *, nowhere: bool
) -> tuple[str, str, str, dict[str, Any]]:
    """Of `ranges` of a kind in one statement, each its number and its values: what lists them (`place` is the number),
    the condition of their entries, the column of their order beside `seq` (`scan_statement`), and the parameters.
    `nowhere`: the last value is the missing workgroup."""
    columns, last = ("org_id", *kind.key), len(kind.key) - 1
    conditions = ["org_id = %(org)s"] if kind.key else ["org_id >= %(org)s AND org_id <= %(org)s"]
    params: dict[str, Any] = {f"place{arm}": [place for place, _values in ranges]}
    listed = {"place": f"%(place{arm})s::int[]"}
    for number, column in enumerate(kind.key):
        if nowhere and number == last:
            conditions.append(f"{column} IS NULL")
            continue
        params[f"key{arm}_{number}"] = [values[number] for _place, values in ranges]
        listed[f"v{number}"] = f"%(key{arm}_{number})s::{'text' if column in _TEXTS else 'uuid'}[]"
        value = f"k.v{number}"
        conditions.append(f"{column} >= {value} AND {column} <= {value}" if number == last else f"{column} = {value}")
    if kind.only:
        conditions.append(kind.only)
    source = f"unnest({', '.join(listed.values())}) AS k ({', '.join(listed)})"
    return source, " AND ".join(conditions), columns[-1], params


def _below(kind: Kind, at: int, top: int | None) -> int:
    """Where a range begins: below `at`, one that is no member's own actions also at `top` at most (`_top`)."""
    return at if top is None or kind in _BY_ACTOR else min(at, top + 1)


@dataclass(frozen=True)
class _Way:
    """How a statement goes through an index, down or (`oldest`) up it: the place of a row in SQL, the side of a row
    `seq` and of its negated one on which the further rows lie, and the orders of the last column before `seq`, of `seq`
    and of the negated one. The orders of `oldest` are those of the index read backwards; `audit.seq` is the column, for
    `seq` alone would name the place."""

    place: str
    further: str
    negated: str
    last: str
    rows: str
    entries: str


_DOWN = _Way("seq", "<", ">", "", "seq DESC", "(- seq)")
_UP = _Way(f"{LARGEST} - seq AS seq", ">", "<", " DESC", "audit.seq", "(- seq) DESC")


def _way(asked: Asked) -> _Way:
    return _UP if asked.oldest else _DOWN


def scan_statement(
    asked: Asked,
    runs: Sequence[Run],
    at: int | Sequence[int],
    entries: int,
    *,
    top: int | None = None,
    most: int | None = None,
) -> tuple[str, dict[str, Any]]:
    """The statement of the next entries of each run below `at` (of a single run also: a place per range), at most
    `entries` over all ranges of a run, evenly (`most`: that many of each range), and its parameters: per range the
    number of its run and its own in the run, how many entries were asked for and found, the oldest of them and the
    newest `ROWS` that fit (`_fits`), newest first.
    `top`: the ranges but those of a member's own actions begin there (`_top`).

    Each range is one lateral search. The last column before `seq` in its index is named as a range of one value and
    stands in the order: only its own index returns that order for the key, and `PINNED` keeps the planner from sorting,
    so no plan reads another index, also where the table has no statistics. With `=` the column would be a constant and
    the order `seq` alone, which the primary key returns as well. One kind is chosen by its cost alone: `WG_ACTION`,
    whose order `audit_org_action` returns too, with the rows of the other workgroups to pass."""
    params, arms, way = _named(asked), list[str](), _way(asked)
    for number, run in enumerate(runs):
        groups = dict[tuple[Kind, bool], list[tuple[int, tuple[Any, ...]]]]()
        for place, (kind, values) in enumerate(run):
            groups.setdefault((kind, values[-1:] == (None,)), []).append((place, values))
        for (kind, nowhere), ranges in groups.items():
            arm, fits = len(arms), _fits(kind, asked)
            source, conditions, last, key = _key(kind, arm, ranges, nowhere=nowhere)
            params |= key
            if isinstance(at, int):
                start, params[f"below{arm}"] = f"%(below{arm})s::bigint", asked.place(_below(kind, at, top))
            else:
                start, params[f"below{arm}"] = f"(%(below{arm})s::bigint[])[k.place + 1]", [*map(asked.place, at)]
            below, newest = (
                (f"(- seq) {way.negated} - {start}", way.entries)
                if kind.negated
                else (f"seq {way.further} {start}", way.rows)
            )
            enough = ROWS if fits == "true" else entries  # without a filter more entries find no further candidate
            params[f"most{arm}"] = most or max(1, min(enough, entries // (len(run) * kind.weight)))
            arms.append(
                f"SELECT {number} AS run, k.place, %(most{arm})s::bigint AS most, s.counted, s.low, s.fitting"
                f" FROM {source} CROSS JOIN LATERAL (SELECT count(*) AS counted, min(e.seq) AS low,"
                f" (array_agg(e.seq ORDER BY e.seq DESC) FILTER (WHERE e.fits))[1:{ROWS}] AS fitting"
                f" FROM (SELECT {way.place}, {fits} AS fits FROM hub.audit WHERE {conditions}"
                f" AND {below} ORDER BY {last}{way.last}, {newest} LIMIT %(most{arm})s) AS e) AS s"
            )
    return " UNION ALL ".join(arms), params


Step = tuple[int | None, list[int]]
"""How far down a run is known (None: to its end) and its entries down to there that fit, newest first."""


def _known(ranges: Iterable[tuple[Any, ...]]) -> Step:
    """How far down a run is known from the entries of its ranges (`scan_statement`), and all of these that fit. A range
    that has more entries than were read is known down to the oldest one read only, and the run no further than any of
    them."""
    floors, found = list[int](), set[int]()
    for _run, _place, most, counted, low, fitting in ranges:
        found.update(fitting or ())
        if counted >= most:
            floors.append(low)
        if fitting is not None and len(fitting) >= ROWS:
            floors.append(fitting[-1])
    floor = max(floors, default=None)
    return floor, sorted((seq for seq in found if floor is None or seq >= floor), reverse=True)


def _merged(ranges: Iterable[tuple[Any, ...]], take: int) -> Step:
    """The step of a run from the entries of its ranges (`_known`), at most `take` of them (`_reads`)."""
    floor, newest = _known(ranges)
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


class Entries:
    """The entries of a run of any number of ranges from the newest down (module docstring, "Many workgroups"). `_low`
    holds per range the place down to which its entries are known, 0 to its end; `_known` the entries found that fit and
    were not answered yet, each with its ranges. Every entry is known down to the highest of these places, where a step
    ends."""

    def __init__(self, connection: Connection, asked: Asked) -> None:
        self.connection, self.asked = connection, asked
        self.ranges = list[Range]()
        self._low = list[int]()
        self._known = dict[int, set[int]]()
        self._first = dict[int, int]()
        """The newest entry that fits of each range one was found in."""
        self._dry = set[int]()
        """The ranges whose last read found nothing that fits: the counts may say where their next row is."""
        self._bounded = set[int]()
        """The ranges whose place comes from the counts: the entry there is not theirs."""
        self._uncounted = dict[int, int]()
        """The ranges with more counts than were read, and how many these were."""
        self._width = RANGES + 1  # a member's own actions or the rows without a workgroup come on top

    @property
    def wide(self) -> bool:
        """Whether one statement does not open all ranges."""
        return len(self.ranges) > RANGES + 1

    @property
    def floor(self) -> int:
        """The place down to which every entry is known, 0 at the end."""
        return max(self._low, default=0)

    def enter(self, run: Run, at: int) -> list[int]:
        """Adds the ranges `run`, of which nothing below `at` is known, and answers their numbers."""
        first = len(self.ranges)
        self.ranges += run
        self._low += [at] * len(run)
        return list(range(first, len(self.ranges)))

    def _read(self, places: Sequence[int], entries: int, most: int | None = None) -> None:
        """Reads the ranges `places` on from where each is known to (`scan_statement`)."""
        run, lows = tuple(self.ranges[place] for place in places), [self._low[place] for place in places]
        statement = scan_statement(self.asked, [run], lows, entries, most=most)
        for _run, number, asked_for, counted, low, fitting in self.connection.execute(*statement).fetchall():
            place = places[number]
            found = fitting or []
            self._low[place] = 0 if counted < asked_for else low
            if len(found) >= ROWS:
                self._low[place] = max(self._low[place], found[-1])
            self._bounded.discard(place)
            (self._dry.discard if found else self._dry.add)(place)
            if found:
                self._first.setdefault(place, found[0])
            for seq in found:
                self._known.setdefault(seq, set()).add(place)

    def heads(self, places: Sequence[int], *, until: float = math.inf) -> bool:
        """Finds the newest entry of each of the ranges `places`, one probe each; False when the time `until` (`clock`)
        passed before."""
        for part in _parts(places, RANGES + 1):
            if clock() >= until:
                return False
            self._read(part, len(part), most=1)
        return True

    def _head(self, place: int, head: Head) -> bool:
        """Enters the newest entry of all of the range `place` as `heads` would find it; False when it does not lie
        below the place the range is searched from."""
        (seq, at), asked = head, self.asked
        if seq >= self._low[place]:
            return False
        self._low[place] = seq
        if (asked.since is None or at >= asked.since) and (asked.until is None or at < asked.until):
            self._known.setdefault(seq, set()).add(place)
            self._first[place] = seq
        else:
            self._dry.add(place)
        return True

    def bound(self, places: Sequence[int], most: int) -> None:
        """Passes the entries of the ranges `places` above the newest one the counts of their workgroup allow in the
        window (`top_statement`), unless the last read found one that fits or a workgroup has more than `most` counts
        per level."""
        wanted = {place: wg for place in places if (wg := _workgroup(self.ranges[place])) is not None}
        known = [place for place in wanted if place in self._dry and self._uncounted.get(place, 0) < most]
        known = [place for place in known if self._low[place]]
        if not known:
            return
        lows = [self._low[place] for place in known]
        statement = top_statement(self.asked, [wanted[place] for place in known], lows, most)
        for number, top, more in self.connection.execute(*statement).fetchall():
            place = known[number]
            if more:
                self._uncounted[place] = most
            elif (top or 0) + 1 < self._low[place]:
                self._low[place] = top + 1 if top else 0
                self._bounded.add(place)
            self._dry.discard(place)

    def search(self, at: int, found: Search, *, until: float) -> Search:
        """Enters the ranges of the page's many workgroups behind those `found` has searched and finds the newest place
        below `at` a row of each can have, one part of the workgroups at a time and one part always. It ends when a
        further part would not end before the time `until` (`clock`). Ranges without a place above `found.floor` are
        not looked at any closer: no page goes down them before the next search."""
        wgs, first, longest = self.asked.workgroups or [], found.searched, 0.0
        own = _own_run(self.asked) if not first else ()
        windowed = self.asked.since is not None or self.asked.until is not None
        size = max(1, RANGES // 2)
        while (done := found.searched) < len(wgs):
            begun = clock()
            limit = until if done > first else math.inf
            if begun + 2 * longest >= limit:
                break
            part = wgs[done : done + size]
            run, heads = _part_run(self.connection, self.asked, part)
            if clock() >= limit:
                break  # before the ranges are entered: one never read would count as known to `at` alone
            places = self.enter((*own, *run), at)
            seen = {place for place, head in zip(places[len(own) :], heads, strict=False) if self._head(place, head)}
            self.heads([place for place in places if place not in seen])
            if windowed and (closer := self._unplaced(places, found.floor)):
                if clock() >= limit:
                    break
                self.bound(closer, max(1, PARTS // len(closer)))
            if closer := self._unplaced(places, found.floor):
                if clock() >= limit:
                    break
                self._read(closer, FIRST_ENTRIES)
            numbers = {wg: number for number, wg in enumerate(part, done)}
            found = found.joined(self._newest_places(places, numbers), done + len(part), RANGES)
            size = RANGES if len(run) <= len(part) else len(part)  # more actions than workgroups: see `occurring`
            own, longest = (), max(longest, clock() - begun)
        return found

    def _unplaced(self, places: Sequence[int], floor: int) -> list[int]:
        """Those of the ranges `places` that can have a row above `floor` and of which no entry that fits is known."""
        return [place for place in places if place not in self._first and self._low[place] - 1 > floor]

    def _newest_places(self, places: Sequence[int], numbers: Mapping[UUID, int]) -> Iterable[tuple[int, int]]:
        """The number of each workgroup of the ranges `places` and the newest place a row of it can have."""
        found = dict[int, int]()
        for place in places:
            wg = _workgroup(self.ranges[place])
            if wg is not None:
                newest = self._first.get(place, self._low[place] - 1)
                found[numbers[wg]] = max(found.get(numbers[wg], 0), newest)
        return found.items()

    def holding(self) -> dict[Range, int]:
        """The ranges that have an entry, each with the newest one (`heads`), the newest first."""
        places = sorted((place for place, low in enumerate(self._low) if low), key=lambda place: -self._low[place])
        return {self.ranges[place]: self._low[place] for place in places}

    def _highest(self) -> list[int]:
        """The ranges a step reads: those known the least far, and only those above the first one whose place comes
        from the counts. That one has no entry above it, so it would take its part of the step from the others, such as
        a member's own actions, which no count holds."""
        live = [place for place, low in enumerate(self._low) if low]
        live.sort(key=lambda place: -self._low[place])
        counted = next((number for number, place in enumerate(live) if place in self._bounded), 0)
        return live[: min(self._width, counted or len(live))]

    def _deepen(self, entries: int, *, look: bool) -> None:
        """Reads at most `entries` further ones where the least is known. When the place that ends the step is one of a
        range just read, the next step reads fewer ranges further down, else more: one busy workgroup among many quiet
        ones gets all entries."""
        if look:
            places = self._highest()
            self.bound(places, max(1, PARTS // max(1, len(places))))
        places = self._highest()
        if not places:
            return
        self._read(places, entries)
        last = max(range(len(self._low)), key=lambda place: self._low[place])
        self._width = max(1, len(places) // 2) if last in places else min(2 * self._width, RANGES + 1)

    def _settled(self) -> list[int]:
        """The entries down to `floor` not answered yet, newest first."""
        floor = self.floor
        return sorted((seq for seq in self._known if seq >= floor), reverse=True)

    def step(self, at: int, take: int, entries: int, look: bool) -> Step:
        """The next step of a page: at most `take` entries (`_reads`), of which none is answered twice."""
        if len(self._settled()) < take:
            self._deepen(entries, look=look)
        settled = self._settled()
        newest = settled[: _reads(settled, take)]
        for seq in newest:
            del self._known[seq]
        return (newest[-1] if len(newest) < len(settled) else self.floor or None), newest

    def reaching(self, low: int) -> list[Run]:
        """The ranges that can have an entry from `low` on, in parts of what one statement opens."""
        if not self.wide:
            return [tuple(self.ranges)]
        places = [place for place, newest in enumerate(self._low) if newest >= low]
        return [tuple(self.ranges[place] for place in part) for part in _parts(places, RANGES)]

    def newest(self, most: int, *, until: float = math.inf) -> tuple[list[int], Run] | None:
        """The newest `most` entries, newest first, and ranges that together hold them all; None when the time `until`
        (`clock`) passed before. Each statement reads at most `ENTRIES`."""
        while self.floor and len(self._settled()) < most:
            if clock() >= until:
                return None
            self._deepen(ENTRIES, look=False)
        found = self._settled()[:most]
        places = sorted({place for seq in found for place in self._known[seq]})
        return found, tuple(self.ranges[place] for place in places)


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


def jump_statement(
    asked: Asked, first: date, last: date, at: int, cut: Mapping[date, int], *, known: Iterable[date] = ()
) -> tuple[str, dict[str, Any]]:
    """The statement that finds the newest row of the organization in the time window on the days `first` to `last`, and
    its parameters: one probe per UTC day for the newest one below `at`, answered as one record without a day, and of
    each day of `cut`, which the window cuts, a search below the place `cut` names. That one passes at most `EDGE`
    entries, each once: its record holds the day, the newest entry in the window or the last one passed (null at the
    end of the day), and whether that entry lies in the window. The days `known` are left out."""

    way = _way(asked)

    def rows(day: str, below: str) -> str:
        where = f"org_id = %(org)s AND {DAY} = {day} AND (- seq) {way.negated} - {below}"
        return f"SELECT {way.place}, at FROM hub.audit WHERE {where} ORDER BY {way.entries}"

    whole, edge = rows("d.day::date", "%(at)s::bigint"), rows("c.day", "c.below")
    return (
        "SELECT NULL::date AS day, max(f.seq) AS seq, true AS inside"
        " FROM generate_series(%(first)s::date::timestamp, %(last)s::date::timestamp, interval '1 day') AS d (day)"
        f" CROSS JOIN LATERAL ({whole} LIMIT 1) AS f WHERE d.day::date <> ALL(%(out)s::date[])"
        " UNION ALL SELECT c.day, e.seq, e.inside"
        " FROM unnest(%(cut)s::date[], %(below)s::bigint[]) AS c (day, below) LEFT JOIN LATERAL"
        f" (SELECT n.seq, n.inside FROM (SELECT r.seq, {' AND '.join(_inside(asked))} AS inside,"
        f" row_number() OVER () AS passed FROM ({edge} LIMIT {EDGE}) AS r) AS n"
        f" WHERE n.inside OR n.passed = {EDGE} LIMIT 1) AS e ON true",
        {
            **_named(asked),
            **{"at": asked.place(at), "first": first, "last": last, "out": [*cut, *known]},
            **{"cut": list(cut), "below": [*map(asked.place, cut.values())]},
        },
    )


@dataclass
class Days:
    """The first and the last day of the window the organization can have rows on, and of the days the window cuts the
    place below which its rows are still looked for (None: all of the day) and the row the last search `found` there. A
    page goes down only, so what a search has passed in such a day is never read again, nor is a row found before the
    page has passed it."""

    first: date
    last: date
    cut: dict[date, int | None]
    found: dict[date, int]


def _days(connection: Connection, asked: Asked) -> Days | None:
    """The days of a page's window before the first search, None without one."""
    found = connection.execute(*days_statement(asked)).fetchone()
    if found is None or found[0] > found[1]:
        return None
    return Days(found[0], found[1], {day: None for day in _cut(asked) if day is not None}, {})


def _jump(connection: Connection, asked: Asked, days: Days, at: int, *, until: float) -> tuple[int, int] | None:
    """Over all `days` the newest row of the window below `at` and the newest place at which the search of a day ended
    without a row, 0 for none: when that is the newer one, a further search goes on below it (`jump_statement`, at most
    `DAYS` days each). None when the time `until` (`clock`) passed before all were probed."""
    newest, edge, last = 0, 0, days.last
    while True:
        first = max(days.first, last - timedelta(days=min(DAYS - 1, (last - days.first).days)))
        known = {day: seq for day, seq in days.found.items() if first <= day <= last and seq < at}
        newest = max(newest, *known.values(), 0)
        cut = {day: at if below is None else min(at, below) for day, below in days.cut.items() if first <= day <= last}
        cut = {day: below for day, below in cut.items() if day not in known}
        statement = jump_statement(asked, first, last, at, cut, known=known)
        for day, seq, inside in connection.execute(*statement).fetchall():
            if inside:
                newest = max(newest, seq or 0)
            else:
                edge = max(edge, seq or 0)
            if day is not None:
                days.cut[day] = seq or 0
                if inside:
                    days.found[day] = seq
        if first == days.first:
            return newest, edge
        if clock() >= until:
            return None
        last = first - _ONE_DAY


def top_statement(asked: Asked, wgs: Sequence[UUID], below: Sequence[int], most: int) -> tuple[str, dict[str, Any]]:
    """The statement that finds for each of the workgroups `wgs` the largest `seq` a row of it in the time window can
    have below its place in `below`, and its parameters: one row each with its number, that `seq` (null without a row)
    and whether it has more counts than were read, at most `most` per level. A part the window cuts, of ten minutes or,
    for more than `FINE` workgroups, of a day, counts as a whole. Rows not counted yet are bounded by the newest one of
    the workgroup, one probe: whether a row of anybody else is counted plays no part."""
    fine = len(wgs) <= FINE
    smallest = _TEN_MINUTES if fine else _ONE_DAY
    low, high = period.floor(asked.since or _FIRST, smallest), period.ceil(asked.until or _LAST, smallest)
    if asked.oldest:  # the smallest `seq` above the place, and of the rows not counted yet the oldest one
        top = f"{LARGEST} - min(greatest(c.first_seq, k.below + 1)) FILTER (WHERE c.last_seq > k.below)"
        beyond, uncounted = "seq > greatest(k.below, folded.seq) ORDER BY wg_id DESC, seq", f"{LARGEST} - n.seq"
    else:
        top = "max(least(c.last_seq, k.below - 1)) FILTER (WHERE c.first_seq < k.below)"
        beyond, uncounted = "seq < k.below ORDER BY wg_id, seq DESC", "CASE WHEN n.seq > folded.seq THEN n.seq END"
    counts = (
        f"SELECT {top} AS top,"
        " count(*) >= %(most)s AS more FROM (SELECT first_seq, last_seq FROM hub.audit_prefix_count"
        " WHERE wg_id = k.id AND org_id = %(org)s AND prefix = %(prefix)s AND minutes = {part}"
        " AND start >= {low} AND start < {high} ORDER BY start DESC LIMIT %(most)s) AS c"
    )
    newest = (
        "SELECT seq FROM hub.audit WHERE org_id = %(org)s AND wg_id >= k.id AND wg_id <= k.id"
        f" AND {beyond} LIMIT 1"
    )
    return (
        f"SELECT k.number - 1, greatest(p.top, {uncounted}), p.more"
        " FROM (SELECT seq FROM hub.audit_count_cursor WHERE id = 1) AS folded CROSS JOIN"
        " unnest(%(wgs)s::uuid[], %(below)s::bigint[]) WITH ORDINALITY AS k (id, below, number)"
        " CROSS JOIN LATERAL (SELECT max(a.top) AS top, bool_or(a.more) AS more"
        f" FROM ({period.arms(counts, (10, 1440) if fine else (1440,))}) AS a) AS p"
        f" LEFT JOIN LATERAL ({newest}) AS n ON true",
        {
            "org": asked.org,
            "wgs": list(wgs),
            "below": [*map(asked.place, below)],
            "prefix": f"{asked.filters['action']}." if "action" in asked.filters else "",
            "most": most,
            **period.named(period.ends(low, high, (_ONE_DAY,) if fine else ())),
        },
    )


def _top(connection: Connection, asked: Asked, at: int) -> int | None:
    """The place above which the page's workgroups have no row in the window below `at`, 0 when they have none at all.
    None: not known, since a workgroup has more counts than are read, `PARTS` per level over all of them."""
    wgs = asked.workgroups or []
    if not wgs:
        return 0
    most = max(1, PARTS // len(wgs))
    found = connection.execute(*top_statement(asked, wgs, [at] * len(wgs), most)).fetchall()
    return None if any(more for _number, _top, more in found) else max(top or 0 for _number, top, _more in found)


Stepping = Callable[[int, int, int, bool], Step]
"""A step of a page (`_walk`): from where, at most how many rows and entries, and whether to look for the window."""


class Runs:
    """The steps of a page down `runs`, all of them opened by one statement (`_page_runs`)."""

    def __init__(self, connection: Connection, asked: Asked, runs: Sequence[Run], until: float) -> None:
        self.connection, self.asked, self.runs, self.until = connection, asked, runs, until
        self._days: Days | None = None
        self._top: int | None = None

    def step(self, at: int, take: int, entries: int, look: bool) -> Step:
        """The next step from `at`, with `look` from where the window goes on."""
        if not all(self.runs):  # a run without a range has no row, and each run holds every row of the page
            return None, []
        if look and self.asked.reader is None:
            self._days = self._days or _days(self.connection, self.asked)
            jumped = (0, 0)
            if self._days is not None:
                found = _jump(self.connection, self.asked, self._days, at, until=self.until)
                jumped = (at - 1, 0) if found is None else found
            if jumped == (0, 0):
                return None, []
            at = max(jumped) + 1
            if jumped[0] < jumped[1]:  # the search itself was the step: it passed entries of the window's edge alone
                return at - 1, []
        elif look and (self._top is None or self._top >= at - 1):
            self._top = _top(self.connection, self.asked, at)
        if self._top is not None and self._top < at - 1:
            low, seqs = self._own(at, self._top, take, entries)
            if low is None or low > self._top + 1 or seqs:
                return low, seqs
            at = low
        return _scan(self.connection, self.asked, self.runs, at, top=self._top, take=take, entries=entries)

    def _own(self, at: int, top: int, take: int, entries: int) -> Step:
        """The step from `at` down to the place `top`, above which the workgroups have no row in the window: only the
        member's own actions can lie there, so they alone are read, and none of the step is spent on the workgroups.
        A step with rows ends at the oldest of them, as every other one: its end may be the cursor."""
        own, end = _own_run(self.asked), top + 1 if top else None
        if not own:
            return end, []
        low, seqs = _scan(self.connection, self.asked, [own], at, top=None, take=take, entries=entries)
        seqs = [seq for seq in seqs if seq > top]
        if low is None or low <= top + 1:
            low = seqs[-1] if seqs and end is not None else end
        return low, seqs


def _rows(connection: Connection, asked: Asked, columns: str, places: list[int]) -> list[tuple[Any, ...]]:
    """Of the rows at `places` those that meet every condition, in the order of the page."""
    if not places:
        return []
    connection.execute(ahead.ON)
    found = connection.execute(*rows_statement(asked, columns, [*map(asked.place, places)])).fetchall()
    connection.execute(ahead.OFF)
    return sorted(found, key=lambda record: -asked.place(record[0]))


def _look(asked: Asked) -> bool:
    """Whether a page looks for its window before its first step, which it does when the window ends on the side the
    page begins on; the first one of a task, a session or a target finds where the search would only lead it."""
    end = asked.since if asked.oldest else asked.until
    return end is not None and not any(name in asked.filters for name in _NARROW)


def _walk(
    connection: Connection, asked: Asked, step: Stepping, at: int, *, limit: int, columns: str, until: float
) -> Page:
    """Steps from `at` down until the page is full, the end is reached or a further step would not end before the time
    `until` (`clock`), and always one."""
    begun, longest, records = clock(), 0.0, list[tuple[Any, ...]]()
    entries, look = min(FIRST_ENTRIES, ENTRIES), _look(asked)
    while True:
        low, seqs = step(at, max(limit + 1 - len(records), ROWS_MIN), entries, look)
        found = _rows(connection, asked, columns, seqs)
        records += found
        if low is None or len(records) > limit:
            return Page(records, None)
        at, now = low, clock()
        look = (asked.since is not None or asked.until is not None) and not found
        begun, longest = now, max(longest, now - begun)
        if now + longest * (2 if entries < ENTRIES else 1) >= until:
            return Page(records, at)
        entries = min(2 * entries, ENTRIES)


def _down_to(step: Stepping, floor: int) -> Stepping:
    """The steps of `step` down to the place `floor`, whose row is no longer of them."""

    def bounded(at: int, take: int, entries: int, look: bool) -> Step:
        low, seqs = step(at, take, entries, look)
        if low is None or low <= floor + 1:
            return None, [seq for seq in seqs if seq > floor]
        return low, seqs

    return bounded


def _begun(
    connection: Connection, asked: Asked, at: int, searched: Search | None, *, newest: int | None, key: bytes
) -> tuple[int, Search]:
    """The place a page of many workgroups reads down from and its search: `searched` when it goes on, else a new one.
    While the list has not reached a row the place is the bound of the search (`agent_hub.audit.bound`), which only
    says from where on nothing is read: the cursor goes on naming `at`, and every place found is one of a row. The
    bound is that of the list, not of its workgroups: a search begun again after a right changed keeps it (`newest`)."""
    assert asked.reader is not None  # a member's workgroups alone are many
    member, wgs = asked.reader[0], asked.workgroups or []
    of = digest(wgs)
    if searched is None or searched.of != of or searched.searched > len(wgs):
        searched = Search(of, bound=b"" if searched is None else searched.bound, view=asked.view)
    if at < LARGEST:
        return at, searched
    if newest is None:
        first = f"SELECT seq FROM hub.audit ORDER BY seq{'' if asked.oldest else ' DESC'} LIMIT 1"
        row = connection.execute(first).fetchone()
        newest = 0 if row is None else asked.place(int(row[0]))
        searched = Search(of, bound=bound.sealed(key, asked.org, member, newest), view=asked.view)
    return newest + 1, searched


def _searched(
    connection: Connection,
    asked: Asked,
    at: int,
    searched: Search | None,
    *,
    newest: int | None,
    key: bytes,
    limit: int,
    columns: str,
    until: float,
) -> Page:
    """The page of many workgroups below `at` (`Entries.search`). A search that ends within the page it began on leaves
    all ranges open, and the page goes down them. One through several pages leaves `Search` alone: the rows down to
    its `floor` are those of the workgroups it kept, and below it the next search begins."""
    assert asked.reader is not None  # a member's workgroups alone are many
    member, records, wgs = asked.reader[0], list[tuple[Any, ...]](), asked.workgroups or []
    while True:
        start, searched = _begun(connection, asked, at, searched, newest=newest, key=key)
        first = searched.searched
        if first < len(wgs):
            entries = Entries(connection, asked)
            searched = entries.search(start, searched, until=until)
            if not first and searched.searched == len(wgs):
                left = limit - len(records)
                page = _walk(connection, asked, entries.step, start, limit=left, columns=columns, until=until)
                return replace(page, records=records + page.records)
            if searched.searched < len(wgs) or clock() >= until:
                return Page(records, at, searched)
        kept = replace(asked, reader=(member, frozenset(wgs[number] for number, _place in searched.best)))
        steps, left = Runs(connection, kept, _page_runs(connection, kept), until), limit - len(records)
        step = _down_to(steps.step, searched.floor)
        page = _walk(connection, kept, step, start, limit=left, columns=columns, until=until)
        records += page.records
        if page.reached is not None or len(page.records) > left or not searched.floor:
            return Page(records, page.reached, searched)
        at, searched = min(at, searched.floor + 1), None
        if clock() >= until or len(records) >= limit:
            return Page(records, at)


def page(
    connection: Connection,
    asked: Asked,
    *,
    at: int,
    limit: int,
    columns: str,
    key: bytes,
    searched: Search | None = None,
    newest: int | None = None,
    begun: float | None = None,
) -> Page:
    """The rows below the place `at` that meet every condition, in the order asked for, `limit` + 1 at most (module
    docstring); with `Asked.oldest` `at`, `newest` and `Page.reached` are places as well (`Asked.place`). `columns`
    begins with `seq`; `searched` is that of the page before (`Page`) and `newest` its opened bound, above which no page
    of the list reads, whatever the reader may read by now; `begun` (`clock`) is when the request began, `key` the one
    of `agent_hub.audit.bound`."""
    until = (clock() if begun is None else begun) + PAGE_SECONDS
    with connection.transaction():
        connection.execute(PINNED)
        # from the place asked for, whatever it is: the newest row of the audit may be one the reader may not read, so
        # it bounds no place an answer names (`_begun`); the request's one snapshot holds no row of an action or a
        # workgroup the runs do not name
        if asked.many:
            found = _searched(
                connection, asked, at, searched, newest=newest, key=key, limit=limit, columns=columns, until=until
            )
        else:
            # a page always gets below the place it begins at, so the cursor behind it needs no bound any more
            start = at if newest is None else min(at, newest + 1)
            steps = Runs(connection, asked, _page_runs(connection, asked), until)
            found = _walk(connection, asked, steps.step, start, limit=limit, columns=columns, until=until)
        connection.execute(RELEASED)
    return found


def count_statement(
    asked: Asked, run: Sequence[Range], entries: int, most: int, *, above: int = 0, merged: bool = False
) -> tuple[str, dict[str, Any]]:
    """The statement that counts in at most `RANGES` + 1 ranges of a member's run of a target (`narrow_run`), and its
    parameters. It merges them, newest first, and passes at most `entries` + 1 of their entries above the place `above`,
    from the indexes alone. It answers the first `most` + 1 of the first `entries` that meet the filters and the window,
    how many it passed, the oldest of them and, for a run read in parts (`merged`), all their places: every one, or down
    to the last one that fits when more than `most` do. The entry after the first `entries` tells that there are more
    and never fits. An own action in a readable workgroup is an entry of two ranges and passed once.

    Each range is an arm that names its one key and its order: so each is read by the one index that returns this order
    for the key and only as far as the merge gets. A search per key of a list, as in `scan_statement`, would have to end
    each range by itself and read `entries` of each."""
    params = _named(asked) | {"entries": entries, "most": most, "above": above, "merged": merged}
    arms, further = list[str](), " AND (- seq) < - %(above)s::bigint" if above else ""
    for number, (kind, values) in enumerate(run):
        params |= {f"key{number}_{column}": value for column, value in zip(kind.key, values, strict=True)}
        named = " AND ".join(f"{column} = %(key{number}_{column})s" for column in kind.key)
        only = f" AND {kind.only}" if kind.only else ""
        arms.append(
            f"(SELECT (- seq) AS place, {_fits(kind, asked)} AS fits FROM hub.audit"
            f" WHERE org_id = %(org)s AND {named}{only}{further} ORDER BY (- seq))"
        )
    return (
        "WITH passed AS MATERIALIZED (SELECT DISTINCT ON (u.place) u.place, u.fits"
        f" FROM ({' UNION ALL '.join(arms)}) AS u ORDER BY u.place LIMIT %(entries)s::bigint + 1)"
        " SELECT f.seqs, p.passed, p.last, p.places FROM (SELECT array_agg(- h.place) AS seqs,"
        " CASE WHEN count(*) > %(most)s::bigint THEN max(h.number) END AS enough FROM (SELECT n.place, n.number FROM"
        " (SELECT place, fits, row_number() OVER () AS number FROM passed LIMIT %(entries)s::bigint) AS n"
        " WHERE n.fits LIMIT %(most)s::bigint + 1) AS h) AS f CROSS JOIN LATERAL"
        " (SELECT count(*) AS passed, - max(q.place) AS last, array_agg(- q.place) FILTER (WHERE %(merged)s) AS places"
        " FROM (SELECT place FROM passed LIMIT f.enough) AS q) AS p",
        params,
    )


def counted(
    connection: Connection, asked: Asked, run: Run, entries: int, most: int, *, until: float = math.inf
) -> int | None:
    """The number of rows of a member's run of a target that meet the filters and the window, at most `most` + 1; None
    when the newest `entries` over all ranges do not settle it: there are more, and at most `most` of these fit. So only
    rows the member may read decide whether a number is named, and no row behind these `entries` counts.

    Of more ranges than one statement merges those that hold an entry are found first, one probe each. Mostly these few
    are then merged at once. When they are too many as well, those with the newest entries come first, and a further
    part is read only as far as it can change the number: above the newest `entries` of the parts before, and from the
    last row on that is needed for `most` + 1. Only then, and when the time `until` (`clock`) passes before, may a
    number be missing that the newest `entries` would settle: all parts together pass at most twice as many."""
    heads: Mapping[Range, int] = {}
    if len(run) > RANGES + 1:
        search = Entries(connection, every_entry(asked))
        if not search.heads(search.enter(run, ENDLESS), until=until):
            return None
        heads = search.holding()
        run = tuple(heads)
    known, fitting, found, merged = set[int](), set[int](), list[int](), len(run) > RANGES + 1
    whole, above, left = True, 0, 2 * entries
    while run:
        part, run = run[: RANGES + 1], run[RANGES + 1 :]
        passes = min(entries, left)
        statement = count_statement(asked, part, passes, most, above=above, merged=merged)
        fits, passed, last, places = connection.execute(*statement).fetchall()[0]
        known.update(places or ())
        fitting.update(fits or ())
        ends = sorted(known, reverse=True)[entries : entries + 1]
        if passed > passes:
            ends.append(last)
        if ends:
            whole, above = False, max(above, *ends)
        found = sorted((seq for seq in fitting if seq > above), reverse=True)[: most + 1]
        if len(found) > most:
            above = found[most] - 1
        left -= passed
        run = tuple(of for of in run if heads[of] > above)
        if run and (left <= 0 or clock() >= until):
            return None
    return len(found) if whole or len(found) > most else None


def task_run(connection: Connection, asked: Asked) -> Run | None:
    """The ranges of every row of the task the reader may read, whatever the other filters (`narrow_run`)."""
    return narrow_run(connection, replace(asked, filters={"task": asked.filters["task"]}), "task")


def every_entry(asked: Asked) -> Asked:
    """`asked` without its filters and its window, the newest first: every entry of a range fits. The totals are counted
    from the newest row down whatever the order of the page."""
    return replace(asked, filters={}, since=None, until=None, oldest=False)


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
        elsewhere = "(wg_id IS NULL OR wg_id NOT IN (SELECT unnest(%s::uuid[])))"  # hashed, however many they are
        arms.append(f"{rows} AND actor_id = %s AND {PERSONS} AND {elsewhere}")
        params += [*key, member, known]
    return " UNION ALL ".join(arms), params
