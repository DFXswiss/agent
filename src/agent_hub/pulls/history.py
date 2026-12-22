"""The history of the open pull requests of an organization's overview setting: the chart of the Pull Requests page.

The owner's order of 2026-12-19: the page shows how many pull requests were open at each time - an absolute stock,
never creations, merges, throughput or net changes - over exactly the repositories and the pull requests that
`GET /v1/orgs/{org}/pulls/open-counts` counts (ADR-1516 section 3, `agent_hub.pulls.overview.counts`), for everyone or
for the responsible person a reader chose.

The hub holds no reliable history of that stock (migration `20261219191842_core_pull_open_history`), so it is taken from
the activation on and never rebuilt from the past:

- `snapshot(connection, org, now)`, run by the job `pulls.open_history` (`run_job`) every `PASS_SECONDS` for every
  organization with a setting: at most one row per organization and slot of `SLOT_SECONDS`. One transaction of
  REPEATABLE READ reads the counts with `overview.counts` - the same function and statement as the endpoint, so a
  complete row equals the page's total at the same database state - and, for a complete row only, the open pull
  requests per responsible person and workgroup, page by page of `PAGE` open pull requests per repository
  (`PERSONS`). The person is the one of the pull request's responsible task (ADR-1137 section 6,
  `agent_hub.pulls.tasks.responsible_join`): the task's `assignee_id`, else its owner, in the task's workgroup - at
  the time of the row, so a later change never rewrites a point; never GitHub's author. The pull requests without a
  responsible task are `unattributed`. A row is `complete` when the setting names a repository and the hub held a
  current count of every one; else it is partial.
- `history(connection, org, user, days, person, now)`: `GET /v1/orgs/{org}/pulls/open-history` (a member). One point
  per slot from the first slot the window and the organization's history share up to the newest slot: `complete` with
  its count, `partial` (some count was missing) or `missing` (no row: the hub did not take one) - both with a null
  count, so the chart breaks its line there and never draws a zero or a line across the gap. Without `person` the count
  is the row's `total`; with it, the sum of that person's rows in the workgroups the reader reads (`READABLE`), 0 on a
  complete row without one. The person's own agent accounts (`hub.agent.user_id`) count as the person, as the
  responsible-person filter of the page's table reads them (`agent_hub.pulls.overview.candidates` of the unified
  page). Bounded indexed reads only: the rows of the window by the unique key `(org_id, slot)`, the person's by
  `core_pull_open_person_read`, at most `days * 86400 / SLOT_SECONDS` of each.

`first_at` is the first slot of the organization's history (its coverage), `latest_at` the hub's time of its newest row
(its freshness); both null without a row.

The age filter (ADR-1516 section 11, the feature `pulls_age_filter`): every complete row also counts, from the very rows
`PERSONS` reads for it, the open pull requests GitHub opened more than 24 hours, 3 days and 7 days before the row's
time (`Tally`, the columns `older_24h`, `older_3d`, `older_7d` of the snapshot and of each person row, migration
`20261222132551_core_pull_open_history_age`), whatever the switch, so the chart has the figures once it is switched on.
`history` with `older` draws those figures - the pull requests that were open and older than the age at that time,
never today's old ones projected back -, and a complete row written before the migration holds none: its point is
`absent`, and `age_since` names the first slot that holds them.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import Any, LiteralString
from uuid import UUID

import psycopg

from agent_hub.attention.read import READABLE
from agent_hub.crypto.encoding import format_time
from agent_hub.crypto.ids import uuid7
from agent_hub.db.pool import transaction
from agent_hub.pulls import age, overview
from agent_hub.pulls.tasks import responsible_join

Connection = psycopg.Connection[Any]
LOG = logging.getLogger(__name__)

SLOT_SECONDS = 1800
"""One snapshot per organization and 30 minutes: 1,440 points for the longest window of 30 days."""
PASS_SECONDS = 60.0
"""How often the job looks for a slot without a row: a slot gets its row within a minute of its start."""
LAST_TRY_SECONDS = 3 * PASS_SECONDS
"""A slot whose counts are not all current is written as partial only in its last minutes: until then a later pass of
the same slot may still find every count current and write a complete row."""
DAYS = (1, 7, 30)
"""The windows of the chart, in days; 30 is the page's default."""
DEFAULT_DAYS = 30
ORGS_MAX = 1000
"""The organizations one pass looks at (every organization with a setting; a bound, never reached in practice)."""

STATES = ("complete", "partial", "missing", "absent")
"""The states of a point; `absent` only with the query `age` (`history`)."""
MINE = "mine"
"""`person` of the query for the caller, as the page's responsible-person filter writes it (the answer names the
caller's ID)."""

REPO_IDS: LiteralString = (
    "SELECT r.id FROM hub.core_pull_overview o CROSS JOIN LATERAL unnest(o.repos) AS s(name)"
    " JOIN hub.core_repo r ON r.org_id = o.org_id AND r.unlisted_at IS NULL AND r.full_name = lower(s.name)"
    " WHERE o.org_id = %(org)s"
)
"""The listed repositories of the setting (the rows `overview.COUNTS` counts; read only for a complete row, where every
one has its current count)."""

PAGE = 250
"""The open pull requests of one statement of `PERSONS`."""
PERSONS: LiteralString = (
    "SELECT p.number, COALESCE(tt.assignee_id, tt.owner_id), tt.wg_id, p.created_at FROM (SELECT q.repo_id, q.number,"
    " q.title, q.created_at FROM hub.core_pull q WHERE q.repo_id = %(repo)s AND q.state = 'open'"
    " AND q.number > %(after)s ORDER BY q.number LIMIT %(page)s) p"
    + responsible_join(repo="p.repo_id", number="p.number", title="p.title")
    + " LEFT JOIN hub.task tt ON tt.id = t.id ORDER BY p.number"
)
"""One page of the open pull requests of a repository after the number `after`, each with the person and workgroup of
its responsible task (module docstring), both null without one, and GitHub's time of its opening (the age of
`agent_hub.pulls.age`): the partial index `core_pull_open_number`, and per pull request the probes of
`responsible_join` and one of the primary key of `hub.task`."""


@dataclass
class Tally:
    """The open pull requests of one person and workgroup, or of the whole snapshot, a snapshot counts: all of them and
    those older than each bound of `age.AGES` at the snapshot's time (`older`, in the order of `age.AGES`)."""

    open: int = 0
    older: list[int] = field(default_factory=lambda: [0] * len(age.AGES))

    def add(self, opened: datetime, now: datetime) -> None:
        """Count one open pull request GitHub opened at `opened`, at the snapshot's time `now`: older than a bound when
        it was opened before `now` minus the bound (`age.OLDER`, strictly)."""
        self.open += 1
        for index, hours in enumerate(age.AGES.values()):
            if opened < now - timedelta(hours=hours):
                self.older[index] += 1


def slot_of(now: datetime) -> datetime:
    """The start of the slot `now` lies in (UTC)."""
    seconds = int(now.timestamp()) // SLOT_SECONDS * SLOT_SECONDS
    return datetime.fromtimestamp(seconds, UTC)


def snapshot(connection: Connection, org_id: UUID, now: datetime) -> bool:
    """Write the row of the organization's slot of `now` (module docstring) in the caller's transaction of REPEATABLE
    READ; False when the slot has its row already or the setting names no repository."""
    slot = slot_of(now)
    taken = connection.execute(
        "SELECT 1 FROM hub.core_pull_open_snapshot WHERE org_id = %s AND slot = %s", (org_id, slot)
    ).fetchone()
    if taken is not None:
        return False
    setting = overview.setting(connection, org_id)
    if not setting:
        return False
    counts = overview.counts(connection, org_id, now)
    total, uncounted = counts["total"], counts["uncounted"]
    complete = uncounted == 0 and total is not None
    if not complete and now < slot + timedelta(seconds=SLOT_SECONDS - LAST_TRY_SECONDS):
        return False  # a count may come back within the slot: a partial row only from its last passes
    persons: dict[tuple[UUID, UUID], Tally] = {}
    every = Tally()
    if complete:
        for (repo_id,) in connection.execute(REPO_IDS, {"org": org_id}).fetchall():
            _attribute(connection, org_id, repo_id, now=now, persons=persons, every=every)
    seen = every.open
    attributed = sum(tally.open for tally in persons.values())
    if complete and (seen != total or attributed > total):
        # every open pull request once, as the count has it: anything else would draw a false stock, so no row
        raise RuntimeError(f"open history of {org_id}: {seen} read, {attributed} attributed, {total} counted")
    snapshot_id = uuid7(int(now.timestamp() * 1000))
    unattributed = total - attributed if complete else None
    # the open pull requests older than each bound, counted from the very rows read: only for a complete row
    older = every.older if complete else [None] * len(age.AGES)
    # a pass of another hub process that wrote the slot meanwhile makes this insert fail (the unique key, or a
    # serialization failure of REPEATABLE READ): the transaction rolls back and `run_job` logs it; the slot keeps the
    # other pass's row
    connection.execute(
        "INSERT INTO hub.core_pull_open_snapshot (id, org_id, slot, at, repos, total, uncounted, complete,"
        " unattributed, older_24h, older_3d, older_7d) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)",
        (snapshot_id, org_id, slot, now, setting, total, uncounted, complete, unattributed, *older),
    )
    if persons:
        with connection.cursor() as cursor:
            cursor.executemany(
                "INSERT INTO hub.core_pull_open_person (snapshot_id, org_id, slot, person_id, wg_id, open, older_24h,"
                " older_3d, older_7d) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s)",
                [
                    (snapshot_id, org_id, slot, person, wg, tally.open, *tally.older)
                    for (person, wg), tally in sorted(persons.items())
                ],
            )
    return True


def _attribute(
    connection: Connection,
    org_id: UUID,
    repo_id: UUID,
    *,
    now: datetime,
    persons: dict[tuple[UUID, UUID], Tally],
    every: Tally,
) -> None:
    """Add the open pull requests of one repository by `PERSONS`, page by page, to `every` and to the tally of the
    person and workgroup of each one's responsible task in `persons`, with their ages at the snapshot's time `now`."""
    after = 0
    while True:
        page = connection.execute(PERSONS, {"repo": repo_id, "org": org_id, "after": after, "page": PAGE}).fetchall()
        for number, person, wg, opened in page:
            every.add(opened, now)
            if person is not None:
                persons.setdefault((person, wg), Tally()).add(opened, now)
            after = int(number)
        if len(page) < PAGE:
            return


def run_job(context: Any) -> int:
    """One pass of the job `pulls.open_history`: the row of the current slot for every organization with a setting,
    each in its own transaction of REPEATABLE READ; the number of rows written. A failure of one organization (its
    transaction rolls back, no row) is logged and leaves the others' snapshots of the pass untouched."""
    with transaction(context.pool) as connection:
        orgs = [
            row[0]
            for row in connection.execute(
                "SELECT org_id FROM hub.core_pull_overview ORDER BY org_id LIMIT %s", (ORGS_MAX,)
            ).fetchall()
        ]
    written = 0
    for org_id in orgs:
        now = context.clock()
        try:
            with transaction(context.pool) as connection:
                connection.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ")
                written += snapshot(connection, org_id, now)
        except Exception:
            LOG.exception("open pull request history: the snapshot of organization %s failed", org_id)
    if written:
        LOG.info("open pull request history: %d snapshots written", written)
    return written


def _window(days: int, now: datetime) -> tuple[datetime, datetime]:
    """The slots of the window: from the slot `days` before the newest one (exclusive) up to the newest one."""
    newest = slot_of(now)
    return newest - timedelta(days=days) + timedelta(seconds=SLOT_SECONDS), newest


_ROWS: dict[str | None, LiteralString] = {
    None: "SELECT slot, complete, total FROM hub.core_pull_open_snapshot"
    " WHERE org_id = %s AND slot >= %s AND slot <= %s ORDER BY slot LIMIT %s",
    **{
        choice: "SELECT slot, complete, " + column + " FROM hub.core_pull_open_snapshot"
        " WHERE org_id = %s AND slot >= %s AND slot <= %s ORDER BY slot LIMIT %s"
        for choice, column in age.SNAPSHOT_COLUMNS.items()
    },
}
"""The snapshots of the window by the unique key `(org_id, slot)`, each with its figure: the open total, or with an age
the open pull requests older than it (null in a snapshot written before the figures by age existed)."""
_PERSON_COLUMNS: list[tuple[str | None, LiteralString]] = [(None, "open"), *age.SNAPSHOT_COLUMNS.items()]
_MINE: dict[str | None, LiteralString] = {
    choice: "SELECT slot, sum(" + column + ") FROM hub.core_pull_open_person WHERE org_id = %s"
    " AND person_id = ANY(ARRAY(SELECT %s::uuid UNION SELECT g.id FROM hub.agent g WHERE g.user_id = %s))"
    " AND slot >= %s AND slot <= %s AND wg_id = ANY(%s::uuid[]) GROUP BY slot"
    for choice, column in _PERSON_COLUMNS
}
"""The person's figure per slot of the window over the rows of the workgroups the reader reads (module docstring), by
the index `core_pull_open_person_read`: the open pull requests, or with an age those older than it."""
_AGE_SINCE: dict[str, LiteralString] = {
    choice: "SELECT s.slot FROM hub.core_pull_open_snapshot s WHERE s.org_id = %s AND s." + column + " IS NOT NULL"
    " ORDER BY s.slot LIMIT 1"
    for choice, column in age.SNAPSHOT_COLUMNS.items()
}
"""The first slot whose snapshot holds the figures by age (`age_since`): the unique key `(org_id, slot)` from the first
slot on, past the snapshots written before the migration `20261222132551_core_pull_open_history_age` (a fixed number,
which no later snapshot adds to but the partial ones, which hold no figure)."""


def history(
    connection: Connection,
    org_id: UUID,
    user: UUID,
    *,
    days: int,
    person: UUID | None,
    now: datetime,
    older: str | None = None,
) -> dict[str, Any]:
    """The answer of `GET /v1/orgs/{org}/pulls/open-history` (module docstring) at the hub's time `now`. With `older`
    (the query `age` of the feature `pulls_age_filter`, one of `age.AGES`) each point counts only the open pull requests
    that were older than that at the snapshot's time, and the answer names the choice (`age`) and the first slot whose
    snapshot holds the figures by age (`age_since`, null while none does): a complete snapshot of an earlier slot holds
    none, so its point is `absent` with a null count - a gap of the chart, never a zero and never an estimate."""
    start, newest = _window(days, now)
    # the first and the newest row by the two ends of the unique index (org_id, slot): one row per slot, so the newest
    # slot holds the newest snapshot; never a scan of the organization's whole history
    # a select of two scalar subqueries always answers one row
    first, latest = connection.execute(
        "SELECT (SELECT s.slot FROM hub.core_pull_open_snapshot s WHERE s.org_id = %(org)s ORDER BY s.slot LIMIT 1),"
        " (SELECT s.at FROM hub.core_pull_open_snapshot s WHERE s.org_id = %(org)s ORDER BY s.slot DESC LIMIT 1)",
        {"org": org_id},
    ).fetchone() or (None, None)
    answer: dict[str, Any] = {
        "slot_seconds": SLOT_SECONDS,
        "days": days,
        "person": None if person is None else str(person),
        "first_at": None if first is None else format_time(first),
        "latest_at": None if latest is None else format_time(latest),
        "points": [],
    }
    if older is not None:
        answer["age"] = older
        answer["age_since"] = None
    if first is None:
        return answer
    if older is not None:
        since = connection.execute(_AGE_SINCE[older], (org_id,)).fetchone()
        answer["age_since"] = None if since is None else format_time(since[0])
    begin = max(start, first)
    rows = connection.execute(_ROWS[older], (org_id, begin, newest, _slots(days))).fetchall()
    found = {row[0]: (bool(row[1]), row[2]) for row in rows}
    # a complete snapshot without the figure of the age: written before the figures by age existed
    absent = frozenset(slot for slot, (complete, count) in found.items() if complete and count is None)
    mine: dict[datetime, int] = {}
    if person is not None:
        # a reader of no workgroup reads no person's row (an empty list matches none): zero on a complete slot
        wgs = [row[0] for row in connection.execute(READABLE, (org_id, user)).fetchall()]
        mine = {
            row[0]: int(row[1])
            for row in connection.execute(_MINE[older], (org_id, person, person, begin, newest, wgs)).fetchall()
            if row[1] is not None
        }
    answer["points"] = points(begin, newest, found, mine, person is not None, absent=absent)
    return answer


def _slots(days: int) -> int:
    return days * 86_400 // SLOT_SECONDS


def points(
    begin: datetime,
    newest: datetime,
    found: dict[datetime, tuple[bool, int | None]],
    mine: dict[datetime, int],
    by_person: bool,
    *,
    absent: frozenset[datetime] = frozenset(),
) -> list[dict[str, Any]]:
    """One point `{at, open, state}` per slot from `begin` to `newest` (module docstring); a slot of `absent` (a
    complete snapshot without the figure by age the read asked for, `history`) is `absent` with a null count."""
    answer: list[dict[str, Any]] = []
    slot = begin
    while slot <= newest:
        row = found.get(slot)
        at = format_time(slot)
        if row is None:
            answer.append({"at": at, "open": None, "state": "missing"})
        elif not row[0]:
            answer.append({"at": at, "open": None, "state": "partial"})
        elif slot in absent:
            answer.append({"at": at, "open": None, "state": "absent"})
        else:
            answer.append({"at": at, "open": mine.get(slot, 0) if by_person else row[1], "state": "complete"})
        slot += timedelta(seconds=SLOT_SECONDS)
    return answer


def check_days(value: str | None) -> int | None:
    """`days` of the query as a window of `DAYS`, None when it is none of them."""
    if value is None:
        return DEFAULT_DAYS
    return int(value) if value in {str(day) for day in DAYS} else None
