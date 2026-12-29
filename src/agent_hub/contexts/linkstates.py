"""The stored state of each linked pull request and the figures of a workgroup's links (contracts/changes/
PULLS-LINK-STATES.md, KONZEPT E-101; migration `20261229143000_pr_link_state`).

The job `contexts.link_states` (`run`) is the only writer of `hub.pr_link_state` and `hub.pr_link_figure`; the lists of
`agent_hub.contexts.store` select and sort these rows and work nothing out.

**The state** (`_state_of`), of all links of one pull request together (`agent_hub.contexts.same`, one root), the first
that applies:

1. `ended`/`merged`: the hub holds the pull request as merged, a device reported the merge, or the conflict watch kept
   it. A merge is final.
2. `open`, or `ended`/`closed`: what the hub holds, in the row of its reader (`hub.core_pull`) of a listed repository it
   can read, else in its own read of the named pull request (`hub.pr_link_pull`) while that read did not fail. An end in
   the row of a repository the reader no longer keeps stays true until the hub's own read says otherwise. A device that
   reported the end after the hub's row was read is newer: `closed`. So a pull request opened again is open again.
3. `unknown` while a link of it has not ended by a device's report: nobody told the hub's reader of it.
4. `ended`/`closed`: a device reported every link of it closed.

A state only a device reports, `clean` or `conflict`, never makes a link open: the hub does not know its pull request.

A link is tied to its pull request by its newest involvement row with a task link (`merging.requests.NEWEST_ROW`), else
by the pull request its conflict watch kept, where the hub's own record ties that to the link's task (as
`watch.reader_ended`), else by its name in the clear (`hub.pr_link_pull`). Why a state is unknown (`_reason_of`):
`not_core` (the repository is no longer listed, or the installation does not reach it), `read_failed`, `not_read_yet`,
`not_tied`.
A short failure of the reader (`core_repo.read_failure`, a throttle) leaves an open pull request open; a repository
GitHub does not let the hub read (`read_error`) makes it unknown.

**The counted link** (`_counted`) of a pull request keeps the rule of PR-LINK-SAME: a link that has not ended before one
that has, a watched one before another, then the newest. It alone is in a list and in a figure; an open obligation
(ADR-1153) belongs to its own link and is counted there.

**The age** counts from GitHub's opening (`hub.core_pull.created_at`), else from the oldest link that has not ended. The
class is the largest bound of `agent_hub.pulls.age.AGES` the pull request is open for longer than.

**A pass** works out, workgroup by workgroup, every link that has not ended or owes an obligation, and `WALK` links of a
walk over all others, which finds one opened again. It reads in batches of whole pull requests, at most about `BATCH`
links a statement, and writes only rows that changed, with the workgroup's figures, in one short transaction: a list and
its figures always agree. No request and no writer of a link waits for it but the removal of a link of that workgroup.
One process passes at a time (`LOCK_KEY`). A failure of one workgroup is logged and leaves the others.

**Settling** (`_SETTLE`): a closed task's link that no open task watches, whose pull request the hub holds as ended
while its watch row does not say so, takes that end on its watch row, as `watch.reader_ended` and `pulls.linked.settle`
do for the links they can tie. A kept conflict goes with it. No outcome is booked (ADR-1153: a merge's obligations
stay), and an open task's link stays its device's: `tasks.hub_booking` and the device's report book it."""

from __future__ import annotations

import functools
import logging
from collections.abc import Iterator, Sequence
from dataclasses import dataclass, replace
from datetime import datetime, timedelta
from typing import Any
from uuid import UUID

import psycopg

from agent_hub.automerge import store as automerge
from agent_hub.contexts import same, store, watch
from agent_hub.contexts.store import NOBODY, PEOPLE, UNREAD
from agent_hub.db import advisory
from agent_hub.db.pool import transaction
from agent_hub.jobs import wake as wake_job
from agent_hub.merging import requests as merge_requests
from agent_hub.pulls import age
from agent_hub.sessions.effects import Effects

LOG = logging.getLogger("agent_hub.contexts")
Connection = psycopg.Connection[Any]
Key = tuple[int, str]
"""A link of the workgroup of the pass: `(epoch, tag)`."""
JOB = "contexts.link_states"
SECONDS = 10.0
"""The interval of the job; a member's change of a link wakes it (`wake`)."""
BATCH = 100
"""The links of one statement: whole pull requests, so a batch ends with the last link of one."""
WALK = 1000
"""The ended links a pass looks at again."""
LOCK_KEY = 1516_0101
OPEN, ENDED, UNKNOWN = "open", "ended", "unknown"
OBLIGATION = "obligation"


@dataclass(frozen=True)
class Fact:
    """What the hub holds of one link (`_facts_sql`, in its columns' order)."""

    epoch: int
    tag: str
    root: Key
    created_at: datetime
    outcome: str | None
    outcome_seen_at: datetime | None
    sealed: bool
    worked: bool
    person: UUID
    watch: str | None
    watch_at: datetime | None
    tied: bool
    named: bool
    listed: bool
    readable: bool
    core: str | None
    core_at: datetime | None
    opened_at: datetime | None
    read: str | None
    read_at: datetime | None
    read_error: str | None
    auto: str | None
    obligated: bool

    @property
    def key(self) -> Key:
        return self.epoch, self.tag

    @property
    def reported(self) -> str | None:
        """The end a device reported: the outcome, else a kept `merged` or `closed` of the conflict watch."""
        return self.outcome or (self.watch if self.watch in ("merged", "closed") else None)

    @property
    def reported_at(self) -> datetime | None:
        return self.outcome_seen_at if self.outcome is not None else self.watch_at

    @property
    def held(self) -> tuple[str, datetime | None] | None:
        """What the hub holds of the pull request itself and since when it knows it; None where it holds nothing. While
        the reader keeps the repository, its row; else the hub's own read, unless the row says an end seen later."""
        read = None if self.read is None or self.read_error is not None else (self.read, self.read_at)
        if self.core is None:
            return read
        if self.listed and self.readable:
            return self.core, self.core_at
        if read is not None and (self.core == OPEN or not _after(self.core_at, self.read_at)):
            return read
        return None if self.core == OPEN else (self.core, self.core_at)


@dataclass(frozen=True)
class Row:
    """A row of `hub.pr_link_state` without its workgroup, in the order of `COLUMNS`."""

    epoch: int
    tag: str
    state: str
    reason: str | None
    counted: bool
    person_id: UUID
    opened_at: datetime
    age_hours: int
    kept: str | None = None
    untold: bool = False
    auto: str | None = None
    rank: int = 5
    obligated: bool = False


COLUMNS = {
    "epoch": "int",
    "tag": "text",
    "state": "text",
    "reason": "text",
    "counted": "boolean",
    "person_id": "uuid",
    "opened_at": "timestamptz",
    "age_hours": "smallint",
    "kept": "text",
    "untold": "boolean",
    "auto": "text",
    "rank": "smallint",
    "obligated": "boolean",
}
_VALUES = tuple(name for name in COLUMNS if name not in ("epoch", "tag"))


@functools.cache
def _facts_sql() -> str:
    """The facts of the links of the given keys, each by lookups of keys. Built at the first call: the parts of the
    watch and of auto-merge reach this area through their own imports."""
    return (
        "SELECT l.epoch, l.tag, coalesce(l.same_epoch, l.epoch), coalesce(l.same_tag, l.tag), l.created_at, l.outcome,"
        f" coalesce(l.outcome_seen_at, l.outcome_at), l.sealed IS NOT NULL, {same.worked('l')},"
        f" {store.responsible_sql('l')}, k.state, k.checked_at, x.repo_id IS NOT NULL, p.repo IS NOT NULL,"
        " r.id IS NOT NULL AND r.unlisted_at IS NULL,"
        " r.id IS NOT NULL AND r.read_error IS NULL AND r.reader <> 'not_configured',"
        " c.state, greatest(c.read_at, r.reconciled_at), c.created_at, p.state, p.read_at, p.read_error,"
        f" CASE WHEN wa.state = '{automerge.MERGING}' THEN wa.state"
        # only a link the hub can act on waits: its pull request is one of the reader, its workgroup lets the hub merge,
        # and no missing facts hold it
        f" WHEN {automerge.WAITING_SQL} AND {automerge.ACTS_SQL} AND r.coordinated AND c.id IS NOT NULL"
        " AND ar.reason IS NOT NULL AND ar.reason NOT IN ('not_tied', 'not_core', 'not_read_yet')"
        f" THEN '{automerge.WAITING}'"
        f" WHEN wa.state = '{automerge.STOPPED}' AND wt.state <> 'closed'"
        f" AND ws.setting IS DISTINCT FROM '{automerge.OFF}' AND NOT {automerge.PULL_OFF} THEN wa.state END,"
        " EXISTS (SELECT 1 FROM hub.merge_obligation_open o WHERE o.wg_id = l.wg_id AND o.epoch = l.epoch"
        " AND o.tag = l.tag)"
        f" FROM {_LINKS} l"
        " LEFT JOIN LATERAL (SELECT w.state, w.checked_at, w.repo_id, w.number FROM hub.pr_link_watch w"
        " WHERE w.wg_id = l.wg_id AND w.epoch = l.epoch AND w.tag = l.tag LIMIT 1) k ON true"
        " LEFT JOIN LATERAL (SELECT q.org_id, q.repo, q.number, q.state, q.read_at, q.read_error"
        " FROM hub.pr_link_pull q WHERE q.wg_id = l.wg_id AND q.epoch = l.epoch AND q.tag = l.tag LIMIT 1) p ON true"
        f" LEFT JOIN LATERAL ({merge_requests.NEWEST_ROW}) nr ON true"
        # a name the conflict watch kept counts only where the hub's own record ties it to the link's task
        " LEFT JOIN LATERAL (SELECT nr.repo_id, nr.number WHERE nr.repo_id IS NOT NULL UNION ALL"
        " SELECT k.repo_id, k.number WHERE nr.repo_id IS NULL AND EXISTS (SELECT 1 FROM hub.core_pull_task e"
        " WHERE e.repo_id = k.repo_id AND e.number = k.number AND e.task_id = l.task_id)) x ON true"
        " LEFT JOIN LATERAL (SELECT y.* FROM hub.core_repo y WHERE CASE WHEN x.repo_id IS NOT NULL "
        "THEN y.id = x.repo_id ELSE y.org_id = p.org_id AND y.full_name = p.repo END"
        " ORDER BY y.unlisted_at IS NULL DESC LIMIT 1) r ON true"
        " LEFT JOIN LATERAL (SELECT z.id, z.state, z.read_at, z.created_at FROM hub.core_pull z"
        " WHERE z.repo_id = r.id AND z.number = coalesce(x.number, p.number) LIMIT 1) c ON true"
        f"{automerge.WAITING_JOINS}"
        " LEFT JOIN LATERAL (SELECT v.reason FROM hub.auto_merge_state v WHERE v.wg_id = l.wg_id AND v.epoch = l.epoch"
        " AND v.tag = l.tag LIMIT 1) ar ON true"
    ).format(link="l", alias="n", wg="l.wg_id", epoch="l.epoch", tag="l.tag")


def _fact(row: tuple[Any, ...]) -> Fact:
    return Fact(row[0], row[1], (row[2], row[3]), *row[4:])


# --- the rules -------------------------------------------------------------------------------------------------------


def _held(links: Sequence[Fact]) -> tuple[str, datetime | None] | None:
    """What the hub holds of the pull request of `links`: the newest it knows."""
    found = [link.held for link in links if link.held is not None]
    return max(found, key=lambda item: (item[1] is not None, item[1]), default=None)


def _state_of(links: Sequence[Fact]) -> tuple[str, str | None]:
    """The state of the pull request of `links` and its reason (module docstring)."""
    held = _held(links)
    if any(link.reported == "merged" for link in links) or (held is not None and held[0] == "merged"):
        return ENDED, "merged"
    if held is not None:
        state, at = held
        later = [link for link in links if link.reported is not None and _after(link.reported_at, at)]
        # a report of the end that is newer than the hub's row counts only while no other link goes on
        if state == OPEN and (not later or any(link.reported is None for link in links)):
            return OPEN, None
        return ENDED, "closed"
    if all(link.reported is not None for link in links):
        return ENDED, "closed"
    return UNKNOWN, _reason_of(links)


def _after(at: datetime | None, other: datetime | None) -> bool:
    return at is not None and other is not None and at > other


def _reason_of(links: Sequence[Fact]) -> str:
    """Why the hub knows no state of the pull request of `links`: what its best tied link says."""
    found = {_missing(link) for link in links}
    return next(reason for reason in ("read_failed", "not_read_yet", "not_core", "not_tied") if reason in found)


def _missing(link: Fact) -> str:
    if link.listed and link.read_error is None:
        return "not_read_yet" if link.readable else "read_failed"
    if link.named and (link.listed or not link.tied):
        if link.read_error is None:
            return "not_read_yet"
        return "not_core" if link.read_error == "not_installed" else "read_failed"
    return "not_core" if link.tied else "not_tied"


def _counted(links: Sequence[Fact]) -> Fact:
    """The link that stands for its pull request (PR-LINK-SAME; module docstring)."""
    return max(
        links, key=lambda link: (link.reported is None, link.worked, link.created_at, link.epoch, link.tag.encode())
    )


def _opened(links: Sequence[Fact]) -> datetime:
    known = [link.opened_at for link in links if link.opened_at is not None]
    going = [link.created_at for link in links if link.reported is None]
    return min(known or going or [link.created_at for link in links])


def age_class(opened: datetime, now: datetime) -> int:
    """The hours of the largest bound a pull request opened at `opened` is open for longer than, 0 for none."""
    return max((hours for hours in age.AGES.values() if opened < now - timedelta(hours=hours)), default=0)


def _rank(row: Row, sealed: bool) -> int:
    """The place in the order `need`: a conflict, a link past the bound, a stopped auto-merge, a state not known yet or
    a link no client can open, then the clean ones."""
    ranks = (
        (0, row.kept == "conflict"),
        (1, row.untold),
        (2, row.auto == automerge.STOPPED),
        (3, row.kept in ("checking", "unknown") or not sealed),
    )
    return next((rank for rank, holds in ranks if holds), 4)


def rows_of(links: Sequence[Fact], untold: set[Key], now: datetime) -> list[Row]:
    """The rows of all links of one pull request; `untold`: the links past the bound of ADR-608."""
    state, reason = _state_of(links)
    counted, opened = _counted(links), _opened(links)
    found = []
    for link in links:
        row = Row(
            link.epoch,
            link.tag,
            state,
            reason,
            link is counted,
            link.person,
            opened,
            age_class(opened, now),
            obligated=link.obligated,
        )
        if state == OPEN and row.counted:
            kept = link.watch if link.watch in ("conflict", "checking", "clean") else "unknown"
            row = replace(row, kept=kept, untold=link.key in untold, auto=link.auto)
            row = replace(row, rank=_rank(row, link.sealed))
        found.append(row)
    return found


# --- the pass --------------------------------------------------------------------------------------------------------

_WGS = (
    "SELECT DISTINCT wg_id FROM hub.pr_link_state WHERE state <> 'ended' OR obligated"
    " UNION SELECT DISTINCT wg_id FROM hub.merge_obligation_open"
    " UNION SELECT wg_id FROM hub.pr_link_figure WHERE person_id = %s AND links > 0"
)
"""The workgroups with a link to look at, or with a figure that may have to fall to 0."""
_LIVE = (
    "SELECT epoch, tag FROM hub.pr_link_state WHERE wg_id = %(wg)s AND (state <> 'ended' OR obligated)"
    " UNION SELECT epoch, tag FROM hub.merge_obligation_open WHERE wg_id = %(wg)s"
)
_GROUPS = (
    "SELECT DISTINCT coalesce(m.same_epoch, m.epoch), coalesce(m.same_tag, m.tag), m.epoch, m.tag"
    " FROM unnest(%(epochs)s::int[], %(tags)s::text[]) k(epoch, tag)"
    " JOIN hub.pr_link s ON s.wg_id = %(wg)s AND s.epoch = k.epoch AND s.tag = k.tag"
    " CROSS JOIN LATERAL (SELECT m.epoch, m.tag, m.same_epoch, m.same_tag FROM hub.pr_link m"
    " WHERE " + same.members("m", "s") + " OFFSET 0) m ORDER BY 1, 2"
)
"""Every link of the pull requests of the given links, by the root of each."""
_NEXT = (
    "SELECT wg_id, epoch, tag FROM hub.pr_link_state WHERE %(after)s::uuid IS NULL"
    " OR (wg_id, epoch, tag) > (%(after)s::uuid, %(epoch)s::int, %(tag)s::text)"
    " ORDER BY wg_id, epoch, tag LIMIT %(most)s"
)
_LINKS = (
    "(SELECT p.* FROM unnest(%(epochs)s::int[], %(tags)s::text[]) g(epoch, tag)"
    " JOIN hub.pr_link p ON p.epoch = g.epoch AND p.tag = g.tag WHERE p.wg_id = %(wg)s OFFSET 0)"
)
"""The links of the keys (each key once), read before anything is joined to them. `OFFSET 0` keeps the planner from
moving the keys behind the joins: without statistics of a new workgroup it looked for the involvement rows of every
open link of the workgroup first and passed 100 ms. A join and no lookup per key: without those statistics a lookup
read every link of the workgroup for each key (docs/platform/hub-call-inventory/V36.PR4393.md)."""
_KEEP = (
    f"UPDATE hub.pr_link_state s SET {', '.join(f'{name} = n.{name}' for name in _VALUES)}"
    f" FROM unnest({', '.join(f'%({name})s::{kind}[]' for name, kind in COLUMNS.items())}) AS n({', '.join(COLUMNS)})"
    " WHERE s.wg_id = %(wg)s AND s.epoch = n.epoch AND s.tag = n.tag"
    f" AND ({', '.join(f's.{name}' for name in _VALUES)})"
    f" IS DISTINCT FROM ({', '.join(f'n.{name}' for name in _VALUES)})"
)
_FIGURES = (
    "WITH live AS MATERIALIZED (SELECT * FROM hub.pr_link_state WHERE wg_id = %(wg)s"
    " AND (state <> 'ended' OR obligated)),"
    " told AS (SELECT s.person_id, s.age_hours, f.figure FROM live s CROSS JOIN LATERAL (VALUES"
    " (CASE WHEN s.counted AND s.state <> 'ended' THEN s.state END),"
    " (CASE WHEN s.counted AND s.state = 'unknown' THEN s.reason END),"
    f" (CASE WHEN s.counted AND s.state = 'open' THEN CASE s.kept WHEN 'unknown' THEN '{UNREAD}' ELSE s.kept END END),"
    " (CASE WHEN s.counted AND s.state = 'open' AND s.untold THEN 'untold' END),"
    " (CASE WHEN s.counted AND s.state = 'open' THEN s.auto END),"
    f" (CASE WHEN s.obligated THEN '{OBLIGATION}' END)) f(figure) WHERE f.figure IS NOT NULL),"
    " bounded AS (SELECT t.person_id, a.age_hours, t.figure FROM told t JOIN (VALUES (0), (24), (72), (168))"
    " a(age_hours) ON t.age_hours >= a.age_hours),"
    f" sums AS (SELECT coalesce(person_id, '{NOBODY}') AS person_id, age_hours, figure, count(*)::int AS links"
    " FROM bounded GROUP BY GROUPING SETS ((person_id, age_hours, figure), (age_hours, figure))"
    f" UNION ALL SELECT '{NOBODY}', age_hours, '{PEOPLE}', count(DISTINCT person_id)::int FROM bounded"
    " WHERE figure = 'open' GROUP BY age_hours),"
    " gone AS (UPDATE hub.pr_link_figure f SET links = 0 WHERE f.wg_id = %(wg)s AND f.links > 0 AND NOT EXISTS"
    " (SELECT 1 FROM sums n WHERE (n.person_id, n.age_hours, n.figure) = (f.person_id, f.age_hours, f.figure)))"
    " INSERT INTO hub.pr_link_figure AS f (wg_id, person_id, age_hours, figure, links)"
    " SELECT %(wg)s, n.person_id, n.age_hours, n.figure, n.links FROM sums n"
    " ON CONFLICT (wg_id, person_id, age_hours, figure) DO UPDATE SET links = EXCLUDED.links"
    " WHERE f.links <> EXCLUDED.links"
)
"""The figures of a workgroup from its stored rows, written where they changed; a figure without links falls to 0."""


@functools.cache
def _settle_sql() -> str:
    return (
        "WITH free AS MATERIALIZED (SELECT l.wg_id, l.epoch, l.tag, n.state FROM hub.pr_link l"
        " JOIN unnest(%(epochs)s::int[], %(tags)s::text[], %(states)s::text[]) n(epoch, tag, state)"
        " ON n.epoch = l.epoch AND n.tag = l.tag WHERE l.wg_id = %(wg)s AND l.outcome IS NULL"
        f" AND NOT {same.worked('l')} AND NOT {automerge.OUTCOME_PENDING.format(link='l')}"
        ' ORDER BY l.wg_id, l.epoch, l.tag COLLATE "C" FOR KEY SHARE OF l SKIP LOCKED)'
        " INSERT INTO hub.pr_link_watch AS w (wg_id, epoch, tag, state, checked_at, polled_at)"
        ' SELECT wg_id, epoch, tag, state, %(now)s, %(now)s FROM free ORDER BY wg_id, epoch, tag COLLATE "C"'
        " ON CONFLICT (wg_id, epoch, tag) DO UPDATE SET state = EXCLUDED.state, conflict_key = NULL,"
        " conflict_since = NULL, conflict_at = NULL, reason = NULL, checked_at = EXCLUDED.checked_at,"
        " polled_at = EXCLUDED.polled_at WHERE w.state NOT IN ('merged', EXCLUDED.state) RETURNING w.epoch, w.tag"
    )


def _params(wg: UUID, keys: Sequence[Key]) -> dict[str, Any]:
    return {"wg": wg, "epochs": [key[0] for key in keys], "tags": [key[1] for key in keys]}


def _batches(connection: Connection, wg: UUID, keys: Sequence[Key]) -> Iterator[list[Key]]:
    """The links of the pull requests of `keys` in batches of whole pull requests."""
    groups: dict[Key, list[Key]] = {}
    for start in range(0, len(keys), BATCH):
        for row in connection.execute(_GROUPS, _params(wg, keys[start : start + BATCH]), prepare=False).fetchall():
            groups.setdefault((row[0], row[1]), []).append((row[2], row[3]))
    batch: list[Key] = []
    for links in groups.values():
        if batch and len(batch) + len(set(links)) > BATCH:
            yield batch
            batch = []
        batch.extend(dict.fromkeys(links))
    if batch:
        yield batch


def _work_out(connection: Connection, wg: UUID, keys: Sequence[Key], now: datetime) -> tuple[list[Row], dict[Key, str]]:
    """The rows of a batch of whole pull requests, and the links whose end only the hub's own rows say."""
    params = _params(wg, keys)
    groups: dict[Key, list[Fact]] = {}
    for found in connection.execute(_facts_sql(), params, prepare=False).fetchall():
        fact = _fact(found)
        groups.setdefault(fact.root, []).append(fact)
    params["bound"] = now - timedelta(seconds=watch.BOUND_S)
    past = connection.execute(watch.UNTOLD_OF.format(links=_LINKS), params, prepare=False).fetchall()
    untold = {(row[0], row[1]) for row in past}
    rows: list[Row] = []
    ends: dict[Key, str] = {}
    for links in groups.values():
        mine = rows_of(links, untold, now)
        rows += mine
        ends.update(
            {
                link.key: row.reason
                for link, row in zip(links, mine, strict=True)
                if row.state == ENDED and row.reason is not None and link.reported is None
            }
        )
    return rows, ends


def refresh(connection: Connection, wg: UUID, keys: Sequence[Key], now: datetime) -> tuple[int, dict[Key, str]]:
    """Work out the links `keys` of a workgroup with every link of their pull requests and write what changed with the
    workgroup's figures: the changed rows, and the links to settle. The caller has no transaction open."""
    rows: list[Row] = []
    ends: dict[Key, str] = {}
    with connection.transaction():
        connection.execute(store.NO_JIT)
        batches = list(_batches(connection, wg, keys))
    for batch in batches:
        with connection.transaction():
            connection.execute(store.NO_JIT)
            some, ended = _work_out(connection, wg, batch, now)
        rows += some
        ends.update(ended)
    changed = 0
    with connection.transaction():
        connection.execute(store.NO_JIT)
        for start in range(0, len(rows), 10 * BATCH):
            part = rows[start : start + 10 * BATCH]
            values = {name: [getattr(row, name) for row in part] for name in COLUMNS}
            changed += connection.execute(_KEEP, {"wg": wg, **values}, prepare=False).rowcount
        connection.execute(_FIGURES, {"wg": wg}, prepare=False)
    return changed, ends


def settle(connection: Connection, wg: UUID, ends: dict[Key, str], now: datetime) -> list[Key]:
    """Store the end of closed tasks' links on their watch rows (module docstring, "Settling"); the links written."""
    keys = sorted(ends)
    done: list[Key] = []
    for start in range(0, len(keys), BATCH):
        some = keys[start : start + BATCH]
        params = {**_params(wg, some), "states": [ends[key] for key in some], "now": now}
        with connection.transaction():
            done += [(row[0], row[1]) for row in connection.execute(_settle_sql(), params, prepare=False).fetchall()]
    return done


class LinkStates:
    """The job `contexts.link_states` (module docstring); it remembers where its walk stopped."""

    def __init__(self) -> None:
        self._after: tuple[UUID, int, str] | None = None

    def __call__(self, context: Any) -> int:
        """One pass; the number of changed rows."""
        now, changed = context.clock(), 0
        with context.pool.connection() as connection:
            locked = connection.execute("SELECT pg_try_advisory_lock(%s)", (LOCK_KEY,)).fetchone()
            connection.commit()
            if not locked[0]:
                return 0
            try:
                walked = self._walk(connection)
                found = connection.execute(_WGS, (NOBODY,)).fetchall()
                connection.commit()
                for wg in dict.fromkeys([row[0] for row in found] + list(walked)):
                    try:
                        changed += self._workgroup(context, connection, wg, walked.get(wg, []), now)
                    except Exception:
                        connection.rollback()
                        LOG.exception("%s workgroup %s failed", JOB, wg)
            finally:
                connection.rollback()
                advisory.unlock(connection, "SELECT pg_advisory_unlock(%s)", (LOCK_KEY,), key=LOCK_KEY, owner=JOB)
        return changed

    def _workgroup(self, context: Any, connection: Connection, wg: UUID, walked: list[Key], now: datetime) -> int:
        live = [(row[0], row[1]) for row in connection.execute(_LIVE, {"wg": wg}).fetchall()]
        connection.commit()
        changed, ends = refresh(connection, wg, list(dict.fromkeys(live + walked)), now)
        settled = settle(connection, wg, ends, now) if ends else []
        if settled:
            LOG.info("%s settled=%d", JOB, len(settled))
            frames = Effects()
            with transaction(context.pool) as reading:
                org = store.org_of(reading, wg)
                watch.reader_frames(reading, [(org, str(wg), *key) for key in settled], now=now, effects=frames)
            frames.flush()
        return changed

    def _walk(self, connection: Connection) -> dict[UUID, list[Key]]:
        after = self._after or (None, None, None)
        params = {"after": after[0], "epoch": after[1], "tag": after[2], "most": WALK}
        found = connection.execute(_NEXT, params, prepare=False).fetchall()
        connection.commit()
        self._after = tuple(found[-1]) if len(found) == WALK else None
        walked: dict[UUID, list[Key]] = {}
        for wg, epoch, tag in found:
            walked.setdefault(wg, []).append((epoch, tag))
        return walked


def wake() -> None:
    """Begin the next pass now, after the commit of a member's change of a link."""
    wake_job(JOB)
