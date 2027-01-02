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
  access and the deletion of a record wake it with the commit, by the trigger. A gap of the bus wakes it as well.
- After the commit of a step each person whose numbers moved gets the live frame `attention_orgs`. So does every person
  whose memberships or accesses changed, and every reader of a workgroup whose closed tasks did: that may move "Finished
  today" alone, which no stored number shows. Who has a newer mark of their own is told by the step that counts it.
- A pass that fails or finds another process counting looks again after `AGAIN_SECONDS`. `NET_SECONDS` is only the
  safety net: marks that a pass finds with no wake are logged as a defect of the event path (`LOST`).

**Finished today** (`of=done`) is counted while the hub answers, an open deviation from E-101 (KONZEPT part D): its day
begins at the local midnight of the browser that asks, which the hub does not store. The count is that
of `closed_since` of the summary, so the tile and this list agree, and it reads the closed tasks of at most
`DONE_MAX`."""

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
from agent_hub.stream.bus import ORGANIZATIONS_JOB
from agent_hub.stream.publish import Audience, publish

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
"""When a pass looks again after one that failed or found another process counting."""
LOST = "attention.organizations: the timed pass found %d mark(s), no event woke the job (a defect of the event path)"
LOCK = 742182206
"""The advisory lock of the counting process (transaction-scoped, tried and never waited for)."""
MARKS_MAX = 1000
"""The marks one step reads and removes."""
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
_MEMBER: LiteralString = " AND m.removed_seq IS NULL AND m.role IN ('admin', 'member')"
_MARKS: LiteralString = "SELECT id, person_id, org_id, closed_wg FROM hub.attention_org_due ORDER BY id LIMIT %s"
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
_BEHIND: LiteralString = (
    " AND (%(at)s::timestamptz IS NULL OR (o.created_at, o.id) < (%(at)s, %(id)s::uuid))"
    " ORDER BY o.created_at DESC, o.id DESC LIMIT %(limit)s"
)
_WAITS: LiteralString = (
    "EXISTS (SELECT 1 FROM hub.attention_org_due d WHERE d.org_id IS NULL"
    " AND (d.person_id = %(person)s OR d.person_id IS NULL))"
)
"""The rights of the person changed and no count holds the change yet, or everybody waits for the first count."""
_WAITING: LiteralString = (
    "SELECT DISTINCT person_id FROM hub.attention_org_due WHERE org_id IS NULL AND person_id IS NOT NULL"
)
"""The persons whose rights changed since the marks of a step were read. The step tells them nothing: it may have read
their accesses before the change and the tasks after it. The step that counts their mark tells them."""
_PAGE: LiteralString = (
    "WITH waits AS MATERIALIZED (SELECT " + _WAITS + " AS yes),"
    " page AS (SELECT o.id, o.created_at, t.tasks FROM hub.attention_org_total t JOIN hub.org o ON o.id = t.org_id"
    " JOIN hub.org_member m ON m.org_id = t.org_id AND m.principal_id = t.person_id"
    + _MEMBER
    + " WHERE t.person_id = %(person)s AND t.of = %(of)s AND t.tasks > 0 AND t.org_id <> %(without)s"
    " AND NOT (SELECT yes FROM waits)"
    + _BEHIND
    + "), stored AS (SELECT (SELECT t.others FROM hub.attention_org_total t WHERE t.person_id = %(person)s"
    " AND t.of = %(of)s AND t.org_id = %(without)s AND NOT (SELECT yes FROM waits)) AS total)"
    " SELECT n.total, p.id, p.created_at, p.tasks FROM stored n LEFT JOIN page p ON true"
    " ORDER BY p.created_at DESC, p.id DESC"
)
"""A page of the stored rows and the stored total, of one snapshot (module docstring, "No number outlives a right")."""
_FINISHED: LiteralString = (
    "WITH counted AS MATERIALIZED (SELECT m.org_id, c.tasks FROM hub.org_member m CROSS JOIN LATERAL ("
    "SELECT count(*) AS tasks FROM hub.task_attention t WHERE t.org_id = m.org_id AND t.category = 'done'"
    " AND t.since >= %(since)s AND t.reason = 'closed' AND t.wg_id IN (SELECT a.wg_id FROM hub.wg_access a"
    " WHERE a.user_id = m.principal_id AND a.revoked_seq IS NULL)) c"
    " WHERE m.principal_id = %(person)s AND m.org_id <> %(without)s" + _MEMBER + " AND c.tasks > 0),"
    " page AS (SELECT o.id, o.created_at, c.tasks FROM counted c JOIN hub.org o ON o.id = c.org_id WHERE true"
    + _BEHIND
    + ") SELECT n.total, p.id, p.created_at, p.tasks FROM (SELECT CASE WHEN EXISTS (SELECT 1 FROM hub.org_member m"
    " WHERE m.org_id = %(without)s AND m.principal_id = %(person)s"
    + _MEMBER
    + ") THEN (SELECT count(*) FROM counted) END AS total) n"
    " LEFT JOIN page p ON true ORDER BY p.created_at DESC, p.id DESC"
)
"""The same page and its total of the tasks closed since a time (module docstring, "Finished today"), per organization
the range of `task_attention_list` from then on."""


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
    """What one step did: the marks it settled and the persons whose pages it moved."""

    marks: int = 0
    persons: set[UUID] = field(default_factory=set)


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


def _count(connection: Connection, orgs: list[UUID], closed: set[UUID]) -> tuple[set[UUID], set[UUID]]:
    """Store the numbers of `orgs`; the persons whose numbers changed, and the readers of the workgroups `closed`."""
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
    return {key[0] for key in (*gone, *kept)}, {row[1] for row in readers if closed.intersection(row[2])}


def step(connection: Connection) -> Counted | None:
    """One step of the job in the caller's transaction; None while another process counts."""
    locked = connection.execute("SELECT pg_catalog.pg_try_advisory_xact_lock(%s)", (LOCK,)).fetchone()
    # a function call always answers one row
    assert locked is not None
    if not locked[0]:
        return None
    marks = connection.execute(_MARKS, (MARKS_MAX,)).fetchall()
    if not marks:
        return Counted()
    # compiling a statement over many rows would take longer than running it (ADR-1191)
    connection.execute("SET LOCAL jit = off")
    persons = sorted({person for _id, person, _org, _closed in marks if person is not None})
    everybody = any(person is None and org is None for _id, person, org, _closed in marks)
    orgs = {org for _id, _person, org, _closed in marks if org is not None}
    if persons or everybody:
        orgs |= {row[0] for row in connection.execute(_ORGS, {"all": everybody, "persons": persons})}
    closed = {wg for _id, _person, _org, wg in marks if wg is not None}
    # a right to closed tasks alone moves no stored number
    counted = Counted(len(marks), set(persons))
    moved: set[UUID] = set()
    ordered = sorted(orgs)
    for start in range(0, len(ordered), ORGS_MAX):
        changed, told = _count(connection, ordered[start : start + ORGS_MAX], closed)
        moved |= changed
        counted.persons |= told
    if moved:
        connection.execute(_OTHERS, (sorted(moved),))
    counted.persons |= moved
    connection.execute("DELETE FROM hub.attention_org_due WHERE id = ANY(%s::bigint[])", ([row[0] for row in marks],))
    counted.persons -= {row[0] for row in connection.execute(_WAITING)}
    return counted


def drain(context: Any) -> int:
    """One pass of the job: count every marked organization and tell the open pages of the persons it moved (module
    docstring); the number of marks it settled."""
    timed = _PASSES.begin()
    next_pass(JOB, AGAIN_SECONDS)  # holds only for a pass that does not come through: the last call of a pass counts
    settled = 0
    while True:
        with transaction(context.pool) as connection:
            counted = step(connection)
        if counted is None:
            return settled
        for person in sorted(counted.persons):
            publish(Audience("user", person), FRAME, {})
        settled += counted.marks
        if counted.marks < MARKS_MAX:
            break
    next_pass(JOB, NET_SECONDS)
    _PASSES.ended(settled if timed else 0)
    return settled


@dataclass(frozen=True)
class Asked:
    """What a request of `GET /v1/me/attention/organizations` asks for."""

    of: str
    without: UUID
    since: datetime
    limit: int
    after: tuple[datetime, UUID] | None = None


def _invalid(name: str) -> HubError:
    return HubError("request_invalid", detail={"pointers": [f"/{name}"]})


def _uuid(text: str) -> UUID:
    parsed = UUID(text)
    if str(parsed) != text:
        raise ValueError("not a canonical UUID")
    return parsed


def asked(
    of: str | None,
    without: str | None,
    *,
    since: datetime | None,
    before: str | None,
    limit: str | None,
    now: datetime,
) -> Asked:
    """The parameters of a request; `400 request_invalid` with the pointer of a malformed or missing one, and of `since`
    where it stands beside a stored number or reaches back further than `DONE_MAX`."""
    if of not in LISTED:
        raise _invalid("of")
    try:
        left_out = _uuid(without or "")
    except ValueError:
        raise _invalid("without") from None
    if since is not None and (of != DONE or since < now - DONE_MAX):
        raise _invalid("since")
    if limit is not None and limit not in {str(number) for number in range(1, PAGE_MAX + 1)}:
        raise _invalid("limit")
    after = None if before is None else paging.decode_cursor(before, _uuid)
    return Asked(of, left_out, since or now - DONE_WINDOW, PAGE_MAX if limit is None else int(limit), after)


def page(connection: Connection, person: UUID, wanted: Asked) -> dict[str, Any]:
    """The organizations of the person other than `wanted.without` that have tasks of `wanted.of`, each with their
    number, the newest organization first as in `GET /v1/me`, and how many they are (None until the job counted the one
    that is left out, and where the person is no member of it). No stored number while a mark of the person waits."""
    at, last = wanted.after or (None, None)
    params: Mapping[str, Any] = {
        "person": person,
        "of": wanted.of,
        "without": wanted.without,
        "since": wanted.since,
        "at": at,
        "id": last,
        "limit": wanted.limit + 1,
    }
    found = connection.execute(_FINISHED if wanted.of == DONE else _PAGE, params).fetchall()
    total = None if found[0][0] is None else int(found[0][0])
    rows = [row[1:] for row in found if row[1] is not None]
    listed, more = paging.cut(rows, wanted.limit)
    return {
        "rows": [{"org_id": str(org), "tasks": int(tasks)} for org, _at, tasks in listed],
        "total": total,
        "next_before": paging.encode_cursor(listed[-1][1], str(listed[-1][0])) if more else None,
    }
