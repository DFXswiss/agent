"""The history of the open pull requests of an organization's overview setting: the chart of the Pull Requests page.

The owner's order of 2026-12-19: the page shows how many pull requests were open at each time - an absolute stock,
never creations, merges, throughput or net changes - over exactly the repositories and the pull requests that
`GET /v1/orgs/{org}/pulls/open-counts` counts (ADR-1516 section 3, `agent_hub.pulls.overview.counts`), for everyone, for
a workgroup or for a responsible person in a workgroup.

The hub holds no reliable history of that stock (migration `20261219191842_core_pull_open_history`), so it is taken from
the activation on and never rebuilt from the past. The job `pulls.open_history` (`run_job`) writes all of it every
`PASS_SECONDS`, for every organization with a setting:

- `snapshot`: at most one row per organization and slot of `SLOT_SECONDS` in `hub.core_pull_open_snapshot`, and for a
  complete one a row per responsible person and workgroup in `hub.core_pull_open_person`. It copies the stored figures
  (`hub.core_pull_figure`, `agent_hub.pulls.shown`), so a complete row equals the page's total at the same database
  state, and a later change of a task's person never rewrites a point. The person is a user; a row from before migration
  `20261229140500_pull_figures` may name one of the user's agents. The pull requests without a responsible task are
  `unattributed`. A row is `complete` when the hub held a current count of every repository of the setting, the figures
  were checked against the rows within `FRESH_SECONDS`, and - asked of the snapshot's own database state, not of the
  stored check - the rows the figures count are exactly the open pull requests of the setting as it is now
  (`shown.agrees`). A pull request that opened or closed and a setting that changed since the figures were stored
  therefore make no complete count: the job looks again until the last minutes of the slot (`LAST_TRY_SECONDS`) and
  keeps a partial row then. One pull request the hub cannot work out again makes no slot partial: it keeps its last row,
  which the figures count.
- `settle`: what the chart shows, for a request to answer as it is stored (ADR-1516 section 13, KONZEPT E-101): each
  slot up to the newest settled one as `complete`, `partial` or `missing`, and as the age filter shows it, which has no
  figures of an older snapshot (`absent`; `hub.core_pull_open_slot`), the points of a complete slot per scope
  (`hub.core_pull_open_point`: the setting, each workgroup, each person in it), and per window of `DAYS` and age what
  the chart says beside its line (`hub.core_pull_open_window`): its slots, those with a count, its gaps, those older
  than the figures by age, and whether the newest snapshot is older than `STALE_SLOTS` slots. This job alone writes
  that last one, so it does not tell that the job itself stands still: `latest_at` does.

Two hubs of a deployment run the job at once. Each transaction takes the history of its organization first (`lock`) and
never waits for the other hub: where that one holds it, the organization is left to a later pass.

`history(connection, org, scope, days, older)` is `GET /v1/orgs/{org}/pulls/open-history` (a member): one point per
slot of the stored window: `complete` with its count, `partial` (some count was missing) or `missing` (the hub took no
snapshot) - both with a null count, so the chart breaks its line there and never draws a zero or a line across the gap.
The count of a complete slot without a point of the scope is 0.

`first_at` is the first slot of the organization's history (its coverage), `latest_at` the hub's time of its newest row
(its freshness); both null without a row.

The age filter (ADR-1516 section 11, the feature `pulls_age_filter`): every complete row also counts the open pull
requests GitHub opened more than 24 hours, 3 days and 7 days before (the columns `older_24h`, `older_3d`, `older_7d`,
migration `20261222132551_core_pull_open_history_age`), whatever the switch, so the chart has the figures once it is
switched on. `history` with `older` draws those figures - the pull requests that were open and older than the age at
that time, never today's old ones projected back -, and a complete row written before the migration holds none: its
point is `absent`, and `age_since` names the first slot that holds them.
"""

from __future__ import annotations

import logging
from collections.abc import Sequence
from datetime import UTC, datetime, timedelta
from typing import Any, LiteralString
from uuid import UUID

import psycopg

from agent_hub.crypto.encoding import format_time
from agent_hub.crypto.ids import uuid7
from agent_hub.db.pool import transaction
from agent_hub.pulls import age, overview, shown

Connection = psycopg.Connection[Any]
LOG = logging.getLogger(__name__)

SLOT_SECONDS = 1800
"""One snapshot per organization and 30 minutes: 1,440 points for the longest window of 30 days."""
SLOT = timedelta(seconds=SLOT_SECONDS)
PASS_SECONDS = 60.0
"""How often the job looks for a slot without a row: a slot gets its row within a minute of its start."""
LAST_TRY_SECONDS = 3 * PASS_SECONDS
"""A slot whose counts are not all current is written as partial only in its last minutes: until then a later pass of
the same slot may still find every count current and write a complete row."""
FRESH_SECONDS = 60.0
"""The oldest check of the figures (`shown.Counted.settled_at`) a complete snapshot copies."""
GRACE = timedelta(seconds=60)
"""How long after its end a slot without a snapshot is left open (`settle`): another hub of the deployment may still
commit the one it took at the end of the slot, and a settled slot never changes."""
STALE_SLOTS = 2
DAYS = (1, 7, 30)
"""The windows of the chart, in days; 30 is the page's default."""
DEFAULT_DAYS = 30
ORGS_MAX = 1000
"""The organizations one pass looks at (every organization with a setting; a bound, never reached in practice)."""
SETTLED = 48
"""The slots one transaction settles: a day, so also the first pass over a long history keeps each statement short."""

STATES = ("complete", "partial", "missing", "absent")
"""The states of a point; `absent` only with the query `age` (`history`)."""
MINE = "mine"
"""`person` of the query for the caller, as the page's responsible-person filter writes it (the answer names the
caller's ID)."""

OPEN: LiteralString = (
    "SELECT f.wg_id, f.person_id, f.age, f.value FROM hub.core_pull_figure f"
    " WHERE f.org_id = %s AND f.kind = 'all' AND f.name = 'open' AND f.value > 0"
)
"""The open pull requests of every scope and age."""


def slot_of(now: datetime) -> datetime:
    """The start of the slot `now` lies in (UTC)."""
    seconds = int(now.timestamp()) // SLOT_SECONDS * SLOT_SECONDS
    return datetime.fromtimestamp(seconds, UTC)


LOCK: LiteralString = (
    "SELECT pg_catalog.pg_try_advisory_xact_lock(pg_catalog.hashtextextended('core_pull_open_history:' || %s::uuid, 0))"
)


def lock(connection: Connection, org_id: UUID) -> None:
    """Hold the history of the organization until the transaction ends (module docstring); `shown.Contended` where
    another hub holds it. Only this job takes it, so no request waits for it, and nobody waits for it here either
    (ADR-1191: a statement that waits for another transaction has no bound)."""
    row = connection.execute(LOCK, (org_id,)).fetchone()
    if row is None or not row[0]:
        raise shown.Contended(str(org_id))


def snapshot(connection: Connection, org_id: UUID, now: datetime) -> bool:
    """Write the row of the organization's slot of `now` (module docstring) in the caller's transaction of REPEATABLE
    READ, which holds `lock`; False when the slot has its row already, the setting names no repository, or a later pass
    of the slot may still find a complete count."""
    slot = slot_of(now)
    taken = connection.execute(
        "SELECT 1 FROM hub.core_pull_open_snapshot WHERE org_id = %s AND slot = %s", (org_id, slot)
    ).fetchone()
    if taken is not None:
        return False
    counted, setting = shown.counted(connection, org_id), shown.setting(connection, org_id, now)
    if not setting:
        return False
    held = {(repo["name"], repo["id"]) for repo in counted.repos if repo["current"]}
    uncounted = sum(not fresh or (name, str(repo)) not in held for name, repo, fresh in setting)
    checked = counted.settled_at is not None and counted.settled_at >= now - timedelta(seconds=FRESH_SECONDS)
    complete = checked and uncounted == 0 and counted.uncovered == 0
    if complete:  # the stored check is of an earlier moment: only the rows themselves say what is open in this snapshot
        complete = shown.agrees(connection, org_id, [repo for _name, repo, _fresh in setting])
    if not complete and now < slot + timedelta(seconds=SLOT_SECONDS - LAST_TRY_SECONDS):
        return False  # a count may come back within the slot: a partial row only from its last passes
    figures: dict[tuple[UUID | None, UUID | None], dict[str, int]] = {}
    for wg, person, older, value in connection.execute(OPEN, (org_id,)).fetchall():
        figures.setdefault((wg, person), {})[older] = value

    def values(found: dict[str, int]) -> list[int]:
        return [found.get(older, 0) for older in shown.AGES]

    total, *aged = values(figures.get((None, None), {}))
    persons = [(person, wg, values(found)) for (wg, person), found in figures.items() if person is not None]
    snapshot_id = uuid7(int(now.timestamp() * 1000))
    # where another hub committed the slot between this transaction's snapshot and its lock, the unique key refuses this
    # insert at once: `run_job` leaves the organization to its next pass, and the slot keeps the other hub's row
    connection.execute(
        "INSERT INTO hub.core_pull_open_snapshot (id, org_id, slot, at, repos, total, uncounted, complete,"
        " unattributed, older_24h, older_3d, older_7d) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)",
        (
            snapshot_id,
            org_id,
            slot,
            now,
            [name for name, _repo, _fresh in setting],
            total if counted.known else None,
            uncounted,
            complete,
            total - sum(found[0] for _person, _wg, found in persons) if complete else None,
            *(aged if complete else [None] * len(aged)),
        ),
    )
    if complete and persons:
        with connection.cursor() as cursor:
            cursor.executemany(
                "INSERT INTO hub.core_pull_open_person (snapshot_id, org_id, slot, person_id, wg_id, open, older_24h,"
                " older_3d, older_7d) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s)",
                [(snapshot_id, org_id, slot, person, wg, *found) for person, wg, found in persons],
            )
    return True


# -------------------------------------------------------------------------------------------- what the chart shows

_RANGE: LiteralString = " WHERE s.org_id = %(org)s AND s.slot >= %(begin)s AND s.slot <= %(end)s"
SLOTS: LiteralString = (
    "INSERT INTO hub.core_pull_open_slot (org_id, slot, state, state_aged)"
    " SELECT %(org)s, g.slot, CASE WHEN s.id IS NULL THEN 'missing' WHEN s.complete THEN 'complete' ELSE 'partial' END,"
    " CASE WHEN s.id IS NULL THEN 'missing' WHEN NOT s.complete THEN 'partial'"
    " WHEN s.older_24h IS NULL THEN 'absent' ELSE 'complete' END"
    " FROM generate_series(%(begin)s::timestamptz, %(end)s::timestamptz, make_interval(secs => %(step)s)) AS g(slot)"
    " LEFT JOIN hub.core_pull_open_snapshot s ON s.org_id = %(org)s AND s.slot = g.slot"
    " ON CONFLICT (org_id, slot) DO NOTHING"
)
_INTO: LiteralString = (
    "INSERT INTO hub.core_pull_open_point (org_id, wg_id, person_id, slot, open, older_24h, older_3d, older_7d) "
)
_ONCE: LiteralString = " ON CONFLICT ON CONSTRAINT core_pull_open_point_once DO NOTHING"
WHOLE: LiteralString = (
    _INTO
    + "SELECT s.org_id, NULL, NULL, s.slot, s.total, s.older_24h, s.older_3d, s.older_7d"
    + " FROM hub.core_pull_open_snapshot s"
    + _RANGE
    + " AND s.complete AND s.total > 0"
    + _ONCE
)
SCOPED: LiteralString = (
    _INTO
    + "SELECT x.org_id, x.wg_id, x.person_id, x.slot, sum(x.open), sum(x.older_24h), sum(x.older_3d), sum(x.older_7d)"
    " FROM (SELECT s.org_id, s.wg_id, COALESCE(g.user_id, s.person_id) AS person_id, s.slot, s.open, s.older_24h,"
    " s.older_3d, s.older_7d FROM hub.core_pull_open_person s LEFT JOIN hub.agent g ON g.id = s.person_id"
    + _RANGE
    + ") x GROUP BY GROUPING SETS ((x.org_id, x.wg_id, x.slot), (x.org_id, x.wg_id, x.person_id, x.slot))"
    + _ONCE
)
"""The points of the slots from `begin` to `end`: of the setting, and of each workgroup and each person in it."""
ENDS: LiteralString = (
    "SELECT (SELECT s.slot FROM hub.core_pull_open_snapshot s WHERE s.org_id = %(org)s ORDER BY s.slot LIMIT 1),"
    " (SELECT s.at FROM hub.core_pull_open_snapshot s WHERE s.org_id = %(org)s ORDER BY s.slot DESC LIMIT 1),"
    " (SELECT s.slot FROM hub.core_pull_open_slot s WHERE s.org_id = %(org)s ORDER BY s.slot DESC LIMIT 1)"
)
"""The slot of the first snapshot of the organization, the time of its newest one and its newest settled slot, by the
ends of the indexes."""
TAKEN: LiteralString = (
    "SELECT s.slot FROM hub.core_pull_open_snapshot s WHERE s.org_id = %s AND s.slot > %s ORDER BY s.slot LIMIT 3"
)
"""The slots with a snapshot after the given one; at most the one still in its `GRACE` and the present one follow it."""
WINDOW: LiteralString = (
    "INSERT INTO hub.core_pull_open_window AS w (org_id, days, age, first_at, latest_at, begins, ends, slots, complete,"
    " gaps, absent, stale, age_since) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)"
    " ON CONFLICT (org_id, days, age) DO UPDATE SET first_at = EXCLUDED.first_at, latest_at = EXCLUDED.latest_at,"
    " begins = EXCLUDED.begins, ends = EXCLUDED.ends, slots = EXCLUDED.slots, complete = EXCLUDED.complete,"
    " gaps = EXCLUDED.gaps, absent = EXCLUDED.absent, stale = EXCLUDED.stale, age_since = EXCLUDED.age_since"
    " WHERE (w.first_at, w.latest_at, w.begins, w.ends, w.slots, w.complete, w.gaps, w.absent, w.stale, w.age_since)"
    " IS DISTINCT FROM (EXCLUDED.first_at, EXCLUDED.latest_at, EXCLUDED.begins, EXCLUDED.ends, EXCLUDED.slots,"
    " EXCLUDED.complete, EXCLUDED.gaps, EXCLUDED.absent, EXCLUDED.stale, EXCLUDED.age_since)"
)


def settle(connection: Connection, org_id: UUID, now: datetime) -> bool:
    """Settle at most `SETTLED` more slots of the organization and, once none is left, its windows; True while slots
    are left. A slot is settled by its snapshot, or as `missing` once it is over for `GRACE` without one, and never
    before the slots before it. The caller holds `lock`."""
    ends = connection.execute(ENDS, {"org": org_id}).fetchone()
    assert ends is not None  # a select of scalar subqueries always answers one row
    first, latest_at, settled = ends
    if first is None:
        return False
    begin = first if settled is None else settled + SLOT
    last = max(slot_of(now - GRACE) - SLOT, begin - SLOT)
    for (taken,) in connection.execute(TAKEN, (org_id, last)).fetchall():
        if taken == last + SLOT:
            last = taken
    if begin <= last:
        end = min(last, begin + (SETTLED - 1) * SLOT)
        for statement in (SLOTS, WHOLE, SCOPED):
            connection.execute(statement, {"org": org_id, "begin": begin, "end": end, "step": SLOT_SECONDS})
        if end < last:
            return True
    rows = connection.execute(
        "SELECT s.slot, s.state = 'complete', s.state_aged = 'complete' FROM hub.core_pull_open_slot s"
        + _RANGE
        + " ORDER BY s.slot",
        {"org": org_id, "begin": last - timedelta(days=max(DAYS)) + SLOT, "end": last},
    ).fetchall()
    since = connection.execute(
        "SELECT s.slot FROM hub.core_pull_open_slot s WHERE s.org_id = %s AND s.state_aged = 'complete'"
        " ORDER BY s.slot LIMIT 1",
        (org_id,),
    ).fetchone()
    stale = latest_at < now - STALE_SLOTS * SLOT
    for days in DAYS:
        begins = max(last - timedelta(days=days) + SLOT, first)
        found = [row for row in rows if row[0] >= begins]
        whole = sum(complete for _slot, complete, _aged in found)
        aged = sum(aged for _slot, _complete, aged in found)
        for older in shown.AGES:
            drawn = whole if older == shown.ALL else aged
            figures = (len(found), drawn, len(found) - drawn, whole - drawn, stale)
            age_since = None if older == shown.ALL or since is None else since[0]
            connection.execute(WINDOW, (org_id, days, older, first, latest_at, begins, last, *figures, age_since))
    return False


def run_job(context: Any) -> int:
    """One pass of the job `pulls.open_history`: the row of the current slot for every organization with a setting, in
    a transaction of REPEATABLE READ, then what the chart shows of it; the number of snapshots written. An organization
    another hub works on is left to a later pass (`lock`). A failure of one organization (its transaction rolls back) is
    logged and leaves the others' of the pass untouched."""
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
                lock(connection, org_id)
                wrote = snapshot(connection, org_id, now)
            written += wrote
            left = True
            while left:
                with transaction(context.pool) as connection:
                    lock(connection, org_id)
                    left = settle(connection, org_id, now)
        except (shown.Contended, psycopg.errors.UniqueViolation, psycopg.errors.SerializationFailure):
            continue  # another hub has it or was faster (`snapshot`): the next pass takes it up
        except Exception:
            LOG.exception("open pull request history: the pass of organization %s failed", org_id)
    if written:
        LOG.info("open pull request history: %d snapshots written", written)
    return written


# ---------------------------------------------------------------------------------------------------------- the read

_COLUMNS: dict[str, LiteralString] = {shown.ALL: "open", **age.SNAPSHOT_COLUMNS}
_NOTHING: tuple[Any, ...] = (None, None, None, None, 0, 0, 0, 0, False, None)
"""The window of an organization without a snapshot."""


def _points(rows: Sequence[Sequence[Any]]) -> list[dict[str, Any]]:
    """The points `{at, open, state}` of the stored slots; a complete one without a stored count is 0."""
    return [
        {"at": format_time(slot), "open": (count or 0) if state == "complete" else None, "state": state}
        for slot, state, count in rows
    ]


def history(
    connection: Connection, org_id: UUID, *, scope: shown.Scope = shown.WHOLE, days: int, older: str | None = None
) -> dict[str, Any]:
    """The answer of `GET /v1/orgs/{org}/pulls/open-history` (module docstring) for the pull requests of `scope`. With
    `older` (the query `age` of the feature `pulls_age_filter`, one of `age.AGES`) each point counts only the open pull
    requests that were older than that at the snapshot's time, and the answer names the choice (`age`) and the first
    slot whose snapshot holds the figures by age (`age_since`, null while none does)."""
    window = connection.execute(
        "SELECT first_at, latest_at, begins, ends, slots, complete, gaps, absent, stale, age_since"
        " FROM hub.core_pull_open_window WHERE org_id = %s AND days = %s AND age = %s",
        (org_id, days, older or shown.ALL),
    ).fetchone()
    first, latest, begins, ends, slots, complete, gaps, absent, stale, since = window or _NOTHING
    rows: list[Any] = []
    if window is not None:
        state: LiteralString = "s.state" if older is None else "s.state_aged"
        query: LiteralString = (
            "SELECT s.slot, " + state + ", p." + _COLUMNS[older or shown.ALL] + " FROM hub.core_pull_open_slot s"
            " LEFT JOIN hub.core_pull_open_point p ON p.org_id = %(org)s AND p.slot = s.slot"
            " AND p.slot >= %(begin)s AND p.slot <= %(end)s" + scope.where("p") + _RANGE + " ORDER BY s.slot"
        )
        connection.execute(overview.NO_JIT)
        asked = {"org": org_id, "begin": begins, "end": ends, **scope.params()}
        rows = connection.execute(query, asked, prepare=False).fetchall()
    person, wg = None if scope.person is None else str(scope.person), None if scope.wg is None else str(scope.wg)
    return {
        "slot_seconds": SLOT_SECONDS,
        "days": days,
        "person": person,
        "counts": {"wg": wg, "person": person, "age": older},
        "first_at": overview.time_of(first),
        "latest_at": overview.time_of(latest),
        "slots": slots,
        "complete": complete,
        "gaps": gaps,
        "absent": absent,
        "stale": stale,
        "points": _points(rows),
        **({} if older is None else {"age": older, "age_since": overview.time_of(since)}),
    }


def check_days(value: str | None) -> int | None:
    """`days` of the query as a window of `DAYS`, None when it is none of them."""
    if value is None:
        return DEFAULT_DAYS
    return int(value) if value in {str(day) for day in DAYS} else None
