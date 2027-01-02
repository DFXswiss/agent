"""The organizations of a person with tasks of a situation (KONZEPT E-101, migration
`20270102011540_attention_org_total`): the stored numbers, the job that counts them, and the page of `GET
/v1/me/attention/organizations`.

`hub.attention_org_total` holds per person, situation (`derive.SITUATIONS`, and `open` for all open tasks) and
organization how many tasks of it the person may read (`tasks`, also 0), and how many of the person's other
organizations have some (`others`): exactly the number the start page of the organization names. The rights are those
of `agent_hub.attention.read`: an active membership and an unrevoked access to the task's workgroup.

The triggers of the records, the memberships and the accesses write a mark into `hub.attention_org_due` with every
change that moves a number, in the change's own transaction. The job `attention.organizations` (`drain`) runs `step`
until no mark is left: it reads the marks, counts the organizations they name again, stores what changed and removes
the marks it read, in one transaction whose statements each see what is committed when they start (as
`agent_hub.release.totals`). So a count holds every change whose mark goes, and a change committed meanwhile keeps its
own mark for the next step. `LOCK` lets one process count at a time.

**No number outlives a right.** A change of a person's memberships or accesses leaves the person's mark with its commit.
While that mark stands (`_WAITS`) the person gets no stored row and no total, whatever a count that began before the
change stores meanwhile; rows, total and mark are read in one statement, so of one snapshot.

**No timer brings a number** (CONTRIBUTING E-105):

- A record that changed wakes the job after its commit, in the process that wrote it (`store.MOVED`): records are
  written often, and a commit that notifies holds the server's one lock of these commits (ADR-1191). A membership, an
  access, the deletion of a record and a change of a closed task's `since` alone wake it with the commit, by the
  trigger. A gap of the bus wakes it as well.
- With the commit of a step each person whose numbers moved gets the live frame `attention_orgs`, and so does every
  person whose memberships or accesses changed or whose day was counted for the first time, also when each number is the
  one before: a page that read meanwhile got none, and it reads again now. The transaction of the count sends the frame
  (`agent_hub.stream.bus.tell`), so none is lost when the process stops right after it. Who has a newer mark of their
  own is told by the step that counts it.
- A pass that fails looks again after `AGAIN_SECONDS`, and one that finds another process counting after
  `SPACING_SECONDS`: that process may have read its marks before the one this pass came for. `NET_SECONDS` is only the
  safety net: marks that a pass finds with no wake are logged as a defect of the event path (`LOST`).

**Finished today** (`of=done`, migration `20270102100020_attention_org_done`) is stored per start of the day, in
`hub.attention_org_done`: its day begins at the local midnight of the browser that asks, which the hub learns only from
the request. `hub.attention_org_day` holds the starts a person's browsers named. The first request with a start stores
it, wakes the job with its commit and answers no row and no total; the job counts the start once, outside the request,
and tells the person, and every later request reads the stored number. That first count is what remains open of E-101
(KONZEPT, part D). The count is that of `closed_since` of the summary, so the tile and this list agree. A start is at
most `DONE_MAX` old and at most `DONE_AHEAD` ahead, for a browser whose clock is, and a person has at most `DAYS_KEPT`
counted ones, those named last: the job removes the others.

Its marks are its own, `hub.attention_org_done_due`: a trigger copies each mark that moves a closed task or a right. The
hub code before that migration runs beside this one during a rollout and removes the marks it counted, without these
numbers. So `_days` reads and settles only this queue and the open numbers only the other one, and a page waits for the
person's mark in the queue of its numbers."""

from __future__ import annotations

import logging
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Any, LiteralString
from uuid import UUID

import psycopg

from agent_hub.attention.derive import CATEGORIES, DONE, SITUATIONS, situation_of
from agent_hub.attention.read import DONE_WINDOW
from agent_hub.db.pool import transaction
from agent_hub.errors import HubError
from agent_hub.events import paging
from agent_hub.jobs import next_pass, wakes
from agent_hub.stream.bus import ORGANIZATIONS_JOB, tell, wake_job
from agent_hub.stream.publish import Audience, Published

LOG = logging.getLogger("agent_hub.attention")
JOB = ORGANIZATIONS_JOB
FRAME = "attention_orgs"
Connection = psycopg.Connection[Any]
NET_SECONDS = 60.0
"""The interval of the job: the safety net alone (module docstring)."""
SPACING_SECONDS = 0.25
"""The least time between the beginnings of two passes: the wakes of a burst of commits are one pass, and the count
still reaches the pages within a second."""
AGAIN_SECONDS = 1.0
"""When a pass looks again after one that failed."""
LOST = "attention.organizations: the timed pass found %d mark(s), no event woke the job (a defect of the event path)"
LOCK = 742182206
"""The advisory lock of the counting process (transaction-scoped, tried and never waited for)."""
MARKS_MAX = 1000
"""The marks one step reads and removes of each queue."""
ORGS_MAX = 20
"""The organizations one statement counts, so that every statement stays within its maximum (ADR-1191)."""
OPEN = "open"
"""All open tasks, whatever their situation."""
COUNTED = (*SITUATIONS, OPEN)
"""The values of `of` whose numbers are stored."""
LISTED = (*COUNTED, DONE)
PAGE_MAX = 10
DONE_MAX = timedelta(days=2)
"""How far back "Finished today" reaches at most: a local day began at most a day and its change of the clock ago."""
DONE_AHEAD = timedelta(hours=1)
"""How far ahead of the hub's clock a start may be: a day began already, but the browser's clock may be ahead."""
DAYS_KEPT = 8
"""The starts of a day a person has at most: one or two for each time zone their browsers stand in."""
DAYS_MAX = 20
"""The starts one statement counts (ADR-1191)."""
NEWEST, MOST = "newest", "tasks"
"""The orders: the newest organization first as in `GET /v1/me`, or the one with the most tasks."""
SORTS = (NEWEST, MOST)
TASKS_MOST = 2**31 - 1
"""The largest number of tasks a row holds."""
_MEMBER: LiteralString = " AND m.removed_seq IS NULL AND m.role IN ('admin', 'member')"
_MARKS: LiteralString = "SELECT id, person_id, org_id FROM hub.attention_org_due ORDER BY id LIMIT %s"
_DONE_MARKS: LiteralString = (
    "SELECT id, person_id, org_id, closed_wg FROM hub.attention_org_done_due ORDER BY id LIMIT %s"
)
_SETTLED: LiteralString = "DELETE FROM hub.attention_org_due WHERE id = ANY(%s::bigint[])"
_DONE_SETTLED: LiteralString = "DELETE FROM hub.attention_org_done_due WHERE id = ANY(%s::bigint[])"
_ORGS: LiteralString = (
    "SELECT m.org_id FROM hub.org_member m WHERE (%(all)s OR m.principal_id = ANY(%(persons)s::uuid[]))"
    + _MEMBER
    + " UNION SELECT t.org_id FROM hub.attention_org_total t WHERE %(all)s OR t.person_id = ANY(%(persons)s::uuid[])"
)
"""The organizations of the marked persons, those they left included: their rows go."""
_READERS: LiteralString = (
    "SELECT m.org_id, m.principal_id, coalesce(array_agg(a.wg_id) FILTER (WHERE a.wg_id IS NOT NULL), '{}')"
    " FROM hub.org_member m LEFT JOIN (hub.wg w JOIN hub.wg_access a ON a.wg_id = w.id AND a.revoked_seq IS NULL)"
    " ON w.org_id = m.org_id AND a.user_id = m.principal_id"
    " WHERE m.org_id = ANY(%s::uuid[])" + _MEMBER + " GROUP BY m.org_id, m.principal_id"
)
"""The persons of the organizations, each with the workgroups they read there."""
_BRANCH: LiteralString = (
    "SELECT t.wg_id, t.category, t.reason, count(*) AS tasks FROM hub.task_attention t WHERE t.org_id = o.id AND "
)
_GROUP: LiteralString = " GROUP BY t.wg_id, t.category, t.reason"
_TASKS: LiteralString = (
    "SELECT o.id, x.wg_id, x.category, x.reason, x.tasks FROM unnest(%(orgs)s::uuid[]) AS o(id) CROSS JOIN LATERAL ("
    + _BRANCH
    + "t.category = ANY(%(categories)s)"
    + _GROUP
    + " UNION ALL "
    + _BRANCH
    + "t.category = 'done' AND t.reason < 'closed'"
    + _GROUP
    + " UNION ALL "
    + _BRANCH
    + "t.category = 'done' AND t.reason > 'closed'"
    + _GROUP
    + ") x"
)
"""The open tasks of the organizations by workgroup and reason, each part one range of `task_attention_org_reason`: the
closed tasks, which only ever grow in number, are never read."""
_STORED: LiteralString = (
    "SELECT person_id, of, org_id, tasks FROM hub.attention_org_total WHERE org_id = ANY(%s::uuid[])"
)
_KEEP: LiteralString = (
    "INSERT INTO hub.attention_org_total (person_id, of, org_id, tasks, others)"
    " SELECT k.person_id, k.of, k.org_id, k.tasks, 0"
    " FROM unnest(%s::uuid[], %s::text[], %s::uuid[], %s::integer[]) AS k(person_id, of, org_id, tasks)"
    " ON CONFLICT (person_id, of, org_id) DO UPDATE SET tasks = EXCLUDED.tasks"
)
_DROP: LiteralString = (
    "DELETE FROM hub.attention_org_total t USING unnest(%s::uuid[], %s::text[], %s::uuid[]) AS k(person_id, of, org_id)"
    " WHERE t.person_id = k.person_id AND t.of = k.of AND t.org_id = k.org_id"
)
_OTHERS: LiteralString = (
    "UPDATE hub.attention_org_total t SET others = k.others FROM (SELECT person_id, of, org_id,"
    " (count(*) FILTER (WHERE tasks > 0) OVER (PARTITION BY person_id, of) - (tasks > 0)::integer)::integer AS others"
    " FROM hub.attention_org_total WHERE person_id = ANY(%s::uuid[])) k"
    " WHERE t.person_id = k.person_id AND t.of = k.of AND t.org_id = k.org_id AND t.others <> k.others"
)
"""How many other organizations of the persons have tasks, from the numbers just stored."""
_WAITS: LiteralString = " d WHERE d.org_id IS NULL AND (d.person_id = %(person)s OR d.person_id IS NULL))"
"""The marks of a queue for the person or for everybody: the rights of the person changed and no count of its numbers
holds the change yet, or everybody waits for the first count."""
_WAITING: LiteralString = (
    "SELECT person_id FROM hub.attention_org_due WHERE org_id IS NULL AND person_id IS NOT NULL"
    " UNION SELECT person_id FROM hub.attention_org_done_due WHERE org_id IS NULL AND person_id IS NOT NULL"
)
"""The persons whose rights changed since the marks of a step were read, of either queue. The step tells them nothing:
it may have read their accesses before the change and the tasks after it. The step that counts their mark tells them."""
_ORDERS: dict[str, tuple[LiteralString, LiteralString, LiteralString]] = {
    NEWEST: ("(o.created_at, o.id) < (%(at)s, %(id)s::uuid)", "", ""),
    MOST: (
        "(t.tasks, o.created_at, o.id) < (%(tasks)s::integer, %(at)s, %(id)s::uuid)",
        "t.tasks DESC, ",
        "p.tasks DESC, ",
    ),
}
"""By order: what follows a cursor, and what the order begins with, of the stored rows and of the page."""
_KNOWN: LiteralString = "SELECT true AS counted, true AS known"
_DAY: LiteralString = (
    "SELECT coalesce(bool_or(d.counted), false) AS counted, count(*) > 0 AS known FROM hub.attention_org_day d"
    " WHERE d.person_id = %(person)s AND d.since = %(since)s"
)


def _paged(
    table: LiteralString, queue: LiteralString, key: LiteralString, start: LiteralString, sort: str
) -> LiteralString:
    """A page of the stored rows of `table`, whose marks stand in `queue`, and the stored total, of one snapshot (module
    docstring, "No number outlives a right"), with whether the start of the day asked for is stored (`known`)."""
    behind, first, listed = _ORDERS[sort]
    return (
        "WITH start AS MATERIALIZED (" + start + "),"
        " waits AS MATERIALIZED (SELECT NOT s.counted OR EXISTS (SELECT 1 FROM "
        + queue
        + _WAITS
        + " AS yes, s.known FROM start s),"
        " page AS (SELECT o.id, o.created_at, t.tasks FROM " + table + " t JOIN hub.org o ON o.id = t.org_id"
        " JOIN hub.org_member m ON m.org_id = t.org_id AND m.principal_id = t.person_id"
        + _MEMBER
        + " WHERE t.person_id = %(person)s AND "
        + key
        + " AND t.tasks > 0 AND t.org_id <> %(without)s"
        " AND NOT (SELECT yes FROM waits) AND (%(at)s::timestamptz IS NULL OR " + behind + ")"
        " ORDER BY " + first + "o.created_at DESC, o.id DESC LIMIT %(limit)s),"
        " stored AS (SELECT w.known, (SELECT t.others FROM " + table + " t WHERE t.person_id = %(person)s"
        " AND " + key + " AND t.org_id = %(without)s AND NOT w.yes) AS total FROM waits w)"
        " SELECT n.known, n.total, p.id, p.created_at, p.tasks FROM stored n LEFT JOIN page p ON true"
        " ORDER BY " + listed + "p.created_at DESC, p.id DESC"
    )


_PAGES = {
    sort: _paged("hub.attention_org_total", "hub.attention_org_due", "t.of = %(of)s", _KNOWN, sort) for sort in SORTS
}
_DONE_PAGES = {
    sort: _paged("hub.attention_org_done", "hub.attention_org_done_due", "t.since = %(since)s", _DAY, sort)
    for sort in SORTS
}
_ASK: LiteralString = (
    "INSERT INTO hub.attention_org_day (person_id, since, asked_at) VALUES (%s, %s, clock_timestamp())"
    " ON CONFLICT (person_id, since) DO NOTHING"
)
_FORGET: LiteralString = (
    "DELETE FROM hub.attention_org_day d WHERE d.since < %s OR (d.person_id, d.since) IN (SELECT x.person_id, x.since"
    " FROM (SELECT k.person_id, k.since, row_number() OVER (PARTITION BY k.person_id ORDER BY k.asked_at DESC,"
    " k.since DESC) AS place FROM hub.attention_org_day k WHERE k.person_id IN (SELECT f.person_id"
    " FROM hub.attention_org_day f WHERE NOT f.counted)) x WHERE x.place > %s)"
)
"""The starts that are over and, of who named a new one, those beyond `DAYS_KEPT`, with their numbers."""
_FRESH: LiteralString = (
    "SELECT person_id, since FROM hub.attention_org_day WHERE NOT counted ORDER BY asked_at, person_id, since LIMIT %s"
)
_DAYS: LiteralString = (
    "SELECT person_id, since FROM hub.attention_org_day WHERE counted AND (%s OR person_id = ANY(%s::uuid[]))"
    " ORDER BY person_id, since"
)
_DAYS_READING: LiteralString = (
    "SELECT d.person_id, d.since FROM hub.attention_org_day d WHERE d.counted AND EXISTS (SELECT 1"
    " FROM hub.wg_access a WHERE a.user_id = d.person_id AND a.wg_id = ANY(%s::uuid[]) AND a.revoked_seq IS NULL)"
    " ORDER BY d.person_id, d.since"
)
_STARTS: LiteralString = "unnest(%(persons)s::uuid[], %(sinces)s::timestamptz[]) AS s(person_id, since)"
_DAY_KEEP: LiteralString = (
    "INSERT INTO hub.attention_org_done AS k (person_id, since, org_id, tasks, others)"
    " WITH place AS MATERIALIZED (SELECT s.person_id, s.since, m.org_id FROM " + _STARTS + " JOIN hub.org_member m"
    " ON m.principal_id = s.person_id" + _MEMBER + " WHERE %(orgs)s::uuid[] IS NULL OR m.org_id = ANY(%(orgs)s)),"
    " closed AS MATERIALIZED (SELECT o.org_id, o.since, c.wg_id, c.tasks FROM (SELECT DISTINCT org_id, since"
    " FROM place) o CROSS JOIN LATERAL (SELECT t.wg_id, count(*) AS tasks FROM hub.task_attention t"
    " WHERE t.org_id = o.org_id AND t.category = 'done' AND t.since >= o.since AND t.reason = 'closed'"
    " GROUP BY t.wg_id) c)"
    " SELECT p.person_id, p.since, p.org_id, coalesce(sum(c.tasks) FILTER (WHERE a.wg_id IS NOT NULL), 0)::integer, 0"
    " FROM place p LEFT JOIN closed c ON c.org_id = p.org_id AND c.since = p.since"
    " LEFT JOIN hub.wg_access a ON a.wg_id = c.wg_id AND a.user_id = p.person_id AND a.revoked_seq IS NULL"
    " GROUP BY p.person_id, p.since, p.org_id"
    " ON CONFLICT (person_id, since, org_id) DO UPDATE SET tasks = EXCLUDED.tasks WHERE k.tasks <> EXCLUDED.tasks"
    " RETURNING k.person_id"
)
"""The closed tasks of the starts per organization, also 0, read per organization and start in the range of
`task_attention_list` from then on, and stored where they changed."""
_DAY_DROP: LiteralString = (
    "DELETE FROM hub.attention_org_done k USING " + _STARTS + " WHERE k.person_id = s.person_id AND k.since = s.since"
    " AND NOT EXISTS (SELECT 1 FROM hub.org_member m WHERE m.org_id = k.org_id AND m.principal_id = k.person_id"
    + _MEMBER
    + ") RETURNING k.person_id"
)
"""The organizations the persons left."""
_DAY_OTHERS: LiteralString = (
    "UPDATE hub.attention_org_done t SET others = k.others FROM (SELECT d.person_id, d.since, d.org_id, (count(*)"
    " FILTER (WHERE d.tasks > 0) OVER (PARTITION BY d.person_id, d.since) - (d.tasks > 0)::integer)::integer AS others"
    " FROM hub.attention_org_done d JOIN " + _STARTS + " ON d.person_id = s.person_id AND d.since = s.since) k"
    " WHERE t.person_id = k.person_id AND t.since = k.since AND t.org_id = k.org_id AND t.others <> k.others"
)
_DAY_COUNTED: LiteralString = (
    "UPDATE hub.attention_org_day d SET counted = true FROM " + _STARTS + " WHERE d.person_id = s.person_id"
    " AND d.since = s.since"
)


@dataclass
class _Passes:
    """How the passes of the job in this process began, so a lost event is a defect somebody sees (as
    `agent_hub.release.totals`): what a timed pass found is judged when the next one begins, since a wake may have been
    on its way; nothing is judged of the first pass and of one after a pass that did not come through."""

    seen: int = -1
    owed: bool = False
    late: int = 0

    def begin(self) -> bool:
        """A pass begins; whether its interval began it, and no event."""
        found = wakes(JOB)
        if self.late and found == self.seen:
            LOG.warning(LOST, self.late)
        timed = found == self.seen and not self.owed
        self.seen, self.owed, self.late = found, True, 0
        return timed

    def ended(self, late: int) -> None:
        """The pass came through."""
        self.owed, self.late = False, late


_PASSES = _Passes()


@dataclass
class Counted:
    """What one step did: the marks it settled of the open numbers and of "Finished today", the starts of a day it
    counted first and the persons it told."""

    marks: int = 0
    done_marks: int = 0
    starts: int = 0
    persons: set[UUID] = field(default_factory=set)

    @property
    def settled(self) -> int:
        return self.marks + self.done_marks + self.starts

    @property
    def full(self) -> bool:
        """It read as much as a step may of one of them, so there may be more."""
        return self.marks >= MARKS_MAX or self.done_marks >= MARKS_MAX or self.starts >= DAYS_MAX


def _numbers(
    readers: Iterable[tuple[UUID, UUID, Sequence[UUID]]], tasks: Iterable[tuple[UUID, UUID, str, str, int]]
) -> dict[tuple[UUID, str, UUID], int]:
    """The number of every person, value of `COUNTED` and organization."""
    by_wg: dict[UUID, dict[str, int]] = {}
    for _org, wg, category, reason, count in tasks:
        situation = situation_of(category, reason)
        if situation is not None:
            of_wg = by_wg.setdefault(wg, dict.fromkeys(COUNTED, 0))
            of_wg[situation] += count
            of_wg[OPEN] += count
    found: dict[tuple[UUID, str, UUID], int] = {}
    for org, person, wgs in readers:
        read = [by_wg[wg] for wg in wgs if wg in by_wg]
        found |= {(person, of, org): sum(counts[of] for counts in read) for of in COUNTED}
    return found


def _count(connection: Connection, orgs: list[UUID]) -> set[UUID]:
    """Store the numbers of `orgs`; the persons whose numbers changed."""
    readers = connection.execute(_READERS, (orgs,)).fetchall()
    categories = [name for name in CATEGORIES if name != DONE]
    tasks = connection.execute(_TASKS, {"orgs": orgs, "categories": categories}).fetchall()
    stored = {(row[0], row[1], row[2]): row[3] for row in connection.execute(_STORED, (orgs,)).fetchall()}
    numbers = _numbers([(row[0], row[1], row[2]) for row in readers], [(*row[:4], int(row[4])) for row in tasks])
    gone = sorted(stored.keys() - numbers.keys())
    kept = sorted(key for key, count in numbers.items() if stored.get(key) != count)
    if gone:
        connection.execute(_DROP, tuple([key[place] for key in gone] for place in range(3)))
    if kept:
        columns = [[key[place] for key in kept] for place in range(3)]
        connection.execute(_KEEP, (*columns, [numbers[key] for key in kept]))
    return {key[0] for key in (*gone, *kept)}


Start = tuple[UUID, datetime]


def _count_days(connection: Connection, starts: Sequence[Start], orgs: list[UUID] | None) -> set[UUID]:
    """Store the closed tasks since each of `starts`, in every organization of its person or, where no right changed,
    only in `orgs`; the persons whose numbers changed (module docstring, "Finished today")."""
    moved: set[UUID] = set()
    for first in range(0, len(starts), DAYS_MAX):
        part = starts[first : first + DAYS_MAX]
        params = {"persons": [person for person, _since in part], "sinces": [since for _person, since in part]}
        changed = {row[0] for row in connection.execute(_DAY_KEEP, {**params, "orgs": orgs})}
        if orgs is None:
            changed |= {row[0] for row in connection.execute(_DAY_DROP, params)}
        if changed:
            connection.execute(_DAY_OTHERS, params)
        moved |= changed
    return moved


Mark = tuple[int, UUID | None, UUID | None, UUID | None]


def _days(connection: Connection, now: datetime, fresh: list[Start], marks: list[Mark]) -> set[UUID]:
    """Count the starts nobody counted yet (`fresh`), those of the persons whose rights changed, or of everybody, and
    those of the readers of the workgroups whose closed tasks moved, and settle their `marks`; the persons to tell."""
    persons = sorted({person for _id, person, _org, _closed in marks if person is not None})
    everybody = any(person is None and org is None for _id, person, org, _closed in marks)
    closed = [(org, wg) for _id, _person, org, wg in marks if org is not None and wg is not None]
    righted = connection.execute(_DAYS, (everybody, persons)).fetchall() if everybody or persons else []
    whole = [*fresh, *((row[0], row[1]) for row in righted)]
    told = _count_days(connection, whole, None) | {person for person, _since in fresh}
    if closed and not everybody:
        wgs = sorted({wg for _org, wg in closed})
        reading = [(row[0], row[1]) for row in connection.execute(_DAYS_READING, (wgs,)).fetchall()]
        done = set(whole)
        part = [start for start in reading if start not in done]
        told |= _count_days(connection, part, sorted({org for org, _wg in closed}))
    if fresh:
        # a start named since the step began may be one too many, and only an uncounted start says so
        connection.execute(_FORGET, (now - DONE_MAX, DAYS_KEPT))
        connection.execute(
            _DAY_COUNTED, {"persons": [person for person, _ in fresh], "sinces": [since for _, since in fresh]}
        )
    if marks:
        connection.execute(_DONE_SETTLED, ([mark[0] for mark in marks],))
    return told.union(persons)


def _open(connection: Connection, marks: list[tuple[int, UUID | None, UUID | None]]) -> set[UUID]:
    """Count the open tasks of the organizations the `marks` name, and settle these; the persons to tell."""
    persons = sorted({person for _id, person, _org in marks if person is not None})
    everybody = any(person is None and org is None for _id, person, org in marks)
    orgs = {org for _id, _person, org in marks if org is not None}
    if persons or everybody:
        orgs |= {row[0] for row in connection.execute(_ORGS, {"all": everybody, "persons": persons})}
    moved: set[UUID] = set()
    ordered = sorted(orgs)
    for start in range(0, len(ordered), ORGS_MAX):
        moved |= _count(connection, ordered[start : start + ORGS_MAX])
    if moved:
        connection.execute(_OTHERS, (sorted(moved),))
    if marks:
        connection.execute(_SETTLED, ([mark[0] for mark in marks],))
    return moved.union(persons)


def step(connection: Connection, now: datetime) -> Counted | None:
    """One step of the job in the caller's transaction, which tells the persons with its commit; None while another
    process counts."""
    locked = connection.execute("SELECT pg_catalog.pg_try_advisory_xact_lock(%s)", (LOCK,)).fetchone()
    # a function call always answers one row
    assert locked is not None
    if not locked[0]:
        return None
    connection.execute(_FORGET, (now - DONE_MAX, DAYS_KEPT))
    marks = [(row[0], row[1], row[2]) for row in connection.execute(_MARKS, (MARKS_MAX,)).fetchall()]
    done = [(row[0], row[1], row[2], row[3]) for row in connection.execute(_DONE_MARKS, (MARKS_MAX,)).fetchall()]
    fresh = [(row[0], row[1]) for row in connection.execute(_FRESH, (DAYS_MAX,)).fetchall()]
    if not marks and not done and not fresh:
        return Counted()
    # compiling a statement over many rows would take longer than running it (ADR-1191)
    connection.execute("SET LOCAL jit = off")
    counted = Counted(len(marks), len(done), len(fresh))
    counted.persons = _open(connection, marks) | _days(connection, now, fresh, done)
    counted.persons -= {row[0] for row in connection.execute(_WAITING)}
    if counted.persons:
        # a commit that notifies holds the server's one lock of these commits until it ends (ADR-1191): it waits for no
        # disk. A crash of the database that lost it gives the marks back with the numbers
        connection.execute("SET LOCAL synchronous_commit = off")
    for person in sorted(counted.persons):
        tell(connection, Published(Audience("user", person), FRAME, {}))
    return counted


def drain(context: Any) -> int:
    """One pass of the job: count every marked organization and every new start of a day, and tell the open pages of the
    persons it moved (module docstring); the number of marks of both queues and starts it settled."""
    timed = _PASSES.begin()
    next_pass(JOB, AGAIN_SECONDS)  # holds only for a pass that does not come through: the last call of a pass counts
    settled = 0
    while True:
        with transaction(context.pool) as connection:
            counted = step(connection, context.clock())
        if counted is None:
            next_pass(JOB, SPACING_SECONDS)
            return settled
        settled += counted.settled
        if not counted.full:
            break
    next_pass(JOB, NET_SECONDS)
    _PASSES.ended(settled if timed else 0)
    return settled


@dataclass(frozen=True)
class Asked:
    """What a request of `GET /v1/me/attention/organizations` asks for; `after` the time, the ID and, in the order
    `MOST`, the tasks of the last organization of the page before."""

    of: str
    without: UUID
    since: datetime
    limit: int
    sort: str = NEWEST
    after: tuple[datetime, UUID, int | None] | None = None


def _invalid(name: str) -> HubError:
    return HubError("request_invalid", detail={"pointers": [f"/{name}"]})


def _uuid(text: str) -> UUID:
    parsed = UUID(text)
    if str(parsed) != text:
        raise ValueError("not a canonical UUID")
    return parsed


def _key(row: tuple[UUID, datetime, int], sort: str) -> str:
    """The key of the cursor behind a row: its ID, in the order `MOST` behind its tasks."""
    return f"{row[2]}.{row[0]}" if sort == MOST else str(row[0])


def _most_key(text: str) -> tuple[UUID, int]:
    tasks, _, org = text.partition(".")
    if not tasks.isdecimal() or len(tasks) > len(str(TASKS_MOST)) or str(int(tasks)) != tasks:
        raise ValueError("not a number of tasks")
    if int(tasks) > TASKS_MOST:
        raise ValueError("more tasks than a number holds")
    return _uuid(org), int(tasks)


def _after(before: str, sort: str) -> tuple[datetime, UUID, int | None]:
    """The cursor `before` of a page in the order `sort`; one of the other order is no cursor."""
    if sort == MOST:
        at, (org, tasks) = paging.decode_cursor(before, _most_key)
        return at, org, tasks
    at, org = paging.decode_cursor(before, _uuid)
    return at, org, None


def asked(
    of: str | None,
    without: str | None,
    *,
    since: datetime | None,
    before: str | None,
    limit: str | None,
    sort: str | None,
    now: datetime,
) -> Asked:
    """The parameters of a request; `400 request_invalid` with the pointer of a malformed or missing one, and of `since`
    where it stands beside another situation, reaches back further than `DONE_MAX` or lies more than `DONE_AHEAD` ahead.
    Without it the day begins at the full hour a day ago, a start that stays one for an hour."""
    if of not in LISTED:
        raise _invalid("of")
    try:
        left_out = _uuid(without or "")
    except ValueError:
        raise _invalid("without") from None
    if since is not None and (of != DONE or not now - DONE_MAX <= since <= now + DONE_AHEAD):
        raise _invalid("since")
    if limit is not None and limit not in {str(number) for number in range(1, PAGE_MAX + 1)}:
        raise _invalid("limit")
    order = NEWEST if sort is None else sort
    if order not in SORTS:
        raise _invalid("sort")
    after = None if before is None else _after(before, order)
    start = since or (now - DONE_WINDOW).replace(minute=0, second=0, microsecond=0)
    return Asked(of, left_out, start, PAGE_MAX if limit is None else int(limit), order, after)


def page(connection: Connection, person: UUID, wanted: Asked) -> dict[str, Any]:
    """The organizations of the person other than `wanted.without` that have tasks of `wanted.of`, each with their
    stored number, in the order `wanted.sort`, and how many they are (None until the job counted the one that is left
    out, and where the person is no member of it). No stored number while a mark of the person waits. A start of the day
    that is not stored yet is stored for the job, which counts it and tells the person."""
    at, last, tasks = wanted.after or (None, None, None)
    params: Mapping[str, Any] = {
        "person": person,
        "of": wanted.of,
        "without": wanted.without,
        "since": wanted.since,
        "at": at,
        "id": last,
        "tasks": tasks,
        "limit": wanted.limit + 1,
    }
    found = connection.execute((_DONE_PAGES if wanted.of == DONE else _PAGES)[wanted.sort], params).fetchall()
    known, total = found[0][:2]
    if not known:
        with connection.transaction():
            connection.execute(_ASK, (person, wanted.since))
            wake_job(connection, JOB)
    rows = [(row[2], row[3], int(row[4])) for row in found if row[2] is not None]
    listed, more = paging.cut(rows, wanted.limit)
    return {
        "rows": [{"org_id": str(org), "tasks": number} for org, _at, number in listed],
        "total": total,
        "next_before": paging.encode_cursor(listed[-1][1], _key(listed[-1], wanted.sort)) if more else None,
    }
