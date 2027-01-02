"""The snapshots of the open pull requests of an organization's overview setting: the former chart of the Pull Requests
page. The present page draws `agent_hub.pulls.course` (`form=3`, ADR-1516 section 17); a page from before it, open
during the deployment, still reads the points described here.

The owner's order of 2026-12-19: the page shows how many pull requests were open at each time - an absolute stock,
never creations, merges, throughput or net changes - over exactly the repositories and the pull requests that
`GET /v1/orgs/{org}/pulls/open-counts` counts (ADR-1516 section 3, `agent_hub.pulls.overview.counts`), for everyone, for
a workgroup or for a responsible person in a workgroup.

The hub holds no reliable history of that stock (migration `20261219191842_core_pull_open_history`), so it is taken from
the activation on and never rebuilt from the past. The job `pulls.open_history` (`run_job`) writes all of it every
`PASS_SECONDS`, for every organization with a setting:

- `snapshot`: at most one row per organization and slot of `SLOT_SECONDS` in `hub.core_pull_open_snapshot`, and for a
  complete one a row per responsible person and workgroup in `hub.core_pull_open_person`. Both tables are append-only,
  so a row counts the open pull requests, their responsible tasks with workgroup and person (`shown.PERSON`) and their
  ages themselves (`_opened`), in one transaction of `REPEATABLE READ` at the time `at`: never the stored figures of the
  page (`hub.core_pull_figure`), which are up to one pass older and keep the last facts of a pull request the hub cannot
  work out again. So a changed person, a crossed age or such a pull request makes no point wrong, and a later change
  never rewrites one. The person is a user; a row from before migration `20261229140500_pull_figures` may name one of
  the user's agents. The pull requests without a responsible task are `unattributed`. A row is `complete` when at that
  moment the read of every repository it counts is current (`shown.setting`), the condition of the page's count.
  Else the job looks again until the last minutes of the slot (`LAST_TRY_SECONDS`). Then a core repository without a
  current read makes the row partial, and a covered one leaves the counted ones of this slot (`counted_of`).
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

The coverage: the repositories of a snapshot are those of the page at its time (`shown.setting`), so a repository of an
owner with a webhook counts from its first reconciliation on, one the hub can no longer read or that is archived ends
with that, and a covered one whose read is not current at the end of the slot is not counted in that slot. A core
repository without a current read makes the slot partial. No row is written again when they change. `coverage` of the
stored window says how many repositories its line counts: one entry `{slot, repos}` at its begin and one at each slot
whose snapshot counts another number (`_coverage`), so the chart can mark that a step of the line came with more or
fewer repositories.

The release pull requests of the flow are in no snapshot taken since ADR-1516 section 18. The rows from before it count
them and stay as they are: a row says how many they were together and not which, so none can be counted again. No
present page draws them; the chart it draws is counted anew for every past point (`agent_hub.pulls.course`).
"""

from __future__ import annotations

import logging
from collections.abc import Callable, Iterable, Sequence
from datetime import UTC, datetime, timedelta
from itertools import chain
from typing import Any, LiteralString
from uuid import UUID

import psycopg
from psycopg.types.json import Jsonb

from agent_hub.crypto.encoding import format_time
from agent_hub.crypto.ids import uuid7
from agent_hub.db.pool import transaction
from agent_hub.pulls import age, derive, overview, shown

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

PAGE = 500
"""The open pull requests of one statement of `_opened`."""


def _opened(source: shown.Source) -> LiteralString:
    """One page of the open pull requests of a repository of `source` after the number `after`, by the partial index of
    its open ones (`core_pull_open_number`), without the release pull requests of the flow (ADR-1516 section 18): when
    GitHub opened each, and the workgroup and the person of its responsible task."""
    return (
        "SELECT p.number, p.created_at, tt.wg_id, "
        + shown.PERSON
        + " FROM (SELECT q.number, q.created_at, q.responsible_task FROM "
        + source.pull
        + " q WHERE q.repo_id = %(repo)s AND q.state = 'open' AND q.number > %(after)s AND NOT "
        + derive.flow_release_sql("q")
        + " ORDER BY q.number LIMIT %(page)s) p LEFT JOIN hub.task tt ON tt.id = p.responsible_task ORDER BY p.number"
    )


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


def _open(
    connection: Connection, repo: UUID, source: shown.Source
) -> Iterable[tuple[datetime, UUID | None, UUID | None]]:
    """Every open pull request of the repository, by pages (`_opened`): when it was opened, its workgroup and person."""
    after, more = 0, True
    while more:
        found = connection.execute(_opened(source), {"repo": repo, "after": after, "page": PAGE}).fetchall()
        for _number, opened, wg, person in found:
            yield opened, wg, person
        more = len(found) == PAGE
        after = found[-1][0] if more else after


def counted_of(setting: Sequence[shown.Listed]) -> list[shown.Listed]:
    """The repositories a snapshot counts: those of the page without the covered ones whose read is not current. The
    hub covers hundreds of them, so with each held to the rule of a core repository one failed read would take the
    slot from all others; that it is not counted is what `repos` of the row, and so `coverage`, says. While no
    repository at all has a current read nothing is left out, and the row holds no count."""
    if not any(one.repo is not None and one.current for one in setting):
        return list(setting)
    return [one for one in setting if one.current or one.source is not shown.COVERED]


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
    setting = shown.setting(connection, org_id, now)
    if not setting:
        return False
    fresh = [
        (one.repo, shown.CREATED if one.only_created else one.source)
        for one in setting
        if one.repo is not None and one.current
    ]
    if len(fresh) < len(setting) and now < slot + timedelta(seconds=SLOT_SECONDS - LAST_TRY_SECONDS):
        return False  # a read may come back within the slot: a row without it only from its last passes
    counted = counted_of(setting)
    uncounted = len(counted) - len(fresh)
    complete = uncounted == 0
    # all open ones, then those older than each bound of `age.AGES`: of the whole setting and of each person
    every = [0] * (1 + len(age.AGES))
    people: dict[tuple[UUID, UUID], list[int]] = {}
    for opened, wg, person in chain.from_iterable(_open(connection, *one) for one in fresh):
        reached = age.bound(opened, now)
        counts = [1, *(int(reached >= hours) for hours in age.AGES.values())]
        every = [a + b for a, b in zip(every, counts, strict=True)]
        if wg is not None and person is not None:
            own = people.get((person, wg), [0] * len(counts))
            people[person, wg] = [a + b for a, b in zip(own, counts, strict=True)]
    total, *aged = every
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
            [one.name for one in counted],
            total if fresh else None,
            uncounted,
            complete,
            total - sum(own[0] for own in people.values()) if complete else None,
            *(aged if complete else [None] * len(aged)),
        ),
    )
    if complete and people:
        with connection.cursor() as cursor:
            cursor.executemany(
                "INSERT INTO hub.core_pull_open_person (snapshot_id, org_id, slot, person_id, wg_id, open, older_24h,"
                " older_3d, older_7d) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s)",
                [(snapshot_id, org_id, slot, person, wg, *own) for (person, wg), own in sorted(people.items())],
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
    " gaps, absent, stale, age_since, coverage) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)"
    " ON CONFLICT (org_id, days, age) DO UPDATE SET first_at = EXCLUDED.first_at, latest_at = EXCLUDED.latest_at,"
    " begins = EXCLUDED.begins, ends = EXCLUDED.ends, slots = EXCLUDED.slots, complete = EXCLUDED.complete,"
    " gaps = EXCLUDED.gaps, absent = EXCLUDED.absent, stale = EXCLUDED.stale, age_since = EXCLUDED.age_since,"
    " coverage = EXCLUDED.coverage"
    " WHERE (w.first_at, w.latest_at, w.begins, w.ends, w.slots, w.complete, w.gaps, w.absent, w.stale, w.age_since,"
    " w.coverage) IS DISTINCT FROM (EXCLUDED.first_at, EXCLUDED.latest_at, EXCLUDED.begins, EXCLUDED.ends,"
    " EXCLUDED.slots, EXCLUDED.complete, EXCLUDED.gaps, EXCLUDED.absent, EXCLUDED.stale, EXCLUDED.age_since,"
    " EXCLUDED.coverage)"
)
CHANGES: LiteralString = (
    "SELECT x.slot, x.repos FROM (SELECT s.slot, cardinality(s.repos) AS repos,"
    " lag(cardinality(s.repos)) OVER (ORDER BY s.slot) AS before FROM hub.core_pull_open_snapshot s"
    + _RANGE
    + ") x WHERE x.repos IS DISTINCT FROM x.before ORDER BY x.slot"
)
"""The first snapshot of the slots from `begin` to `end` and each that counts another number of repositories than the
one before it, with that number."""


def _coverage(changes: Sequence[tuple[datetime, int]], begins: datetime) -> list[dict[str, Any]]:
    """The coverage of a window that begins at `begins` (module docstring) from the rows of `CHANGES` of the longest
    one; the number that holds at its begin stands at that slot."""
    held = [repos for slot, repos in changes if slot <= begins]
    found = [(begins, held[-1])] if held else []
    found += [(slot, repos) for slot, repos in changes if slot > begins]
    return [{"slot": format_time(slot), "repos": repos} for slot, repos in found]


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
    longest = {"org": org_id, "begin": last - timedelta(days=max(DAYS)) + SLOT, "end": last}
    rows = connection.execute(
        "SELECT s.slot, s.state = 'complete', s.state_aged = 'complete' FROM hub.core_pull_open_slot s"
        + _RANGE
        + " ORDER BY s.slot",
        longest,
    ).fetchall()
    changes = connection.execute(CHANGES, longest).fetchall()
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
        coverage = Jsonb(_coverage(changes, begins))
        for older in shown.AGES:
            drawn = whole if older == shown.ALL else aged
            figures = (len(found), drawn, len(found) - drawn, whole - drawn, stale)
            age_since = None if older == shown.ALL or since is None else since[0]
            says = (first, latest_at, begins, last, *figures, age_since, coverage)
            connection.execute(WINDOW, (org_id, days, older, *says))
    return False


def _take(context: Any, org_id: UUID, now: datetime) -> bool:
    """`snapshot` in a transaction of its own."""
    with transaction(context.pool) as connection:
        connection.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ")
        lock(connection, org_id)
        return snapshot(connection, org_id, now)


def _draw(context: Any, org_id: UUID, now: datetime) -> bool:
    """`settle` until no slot is left, each step in a transaction of its own."""
    left = True
    while left:
        with transaction(context.pool) as connection:
            lock(connection, org_id)
            left = settle(connection, org_id, now)
    return True


def _apart(step: Callable[[Any, UUID, datetime], bool], context: Any, org_id: UUID, now: datetime) -> bool:
    """What `step` answers for one organization, False where another hub has it or was faster (`snapshot`), so that a
    later pass takes it up, and where it failed: that is logged and holds back nothing else of the pass."""
    try:
        return step(context, org_id, now)
    except (shown.Contended, psycopg.errors.UniqueViolation, psycopg.errors.SerializationFailure):
        return False
    except Exception:
        LOG.exception("open pull request history: the pass of organization %s failed", org_id)
        return False


def run_job(context: Any) -> int:
    """One pass of the job `pulls.open_history`: the row of the current slot for every organization with a setting or a
    repository of an owner with a webhook, in a transaction of REPEATABLE READ, then what the chart shows of it; the
    number of snapshots written. Each of the two fails alone (`_apart`): without a snapshot the slots that are over are
    settled all the same, so the chart shows its gap and that it is old."""
    with transaction(context.pool) as connection:
        orgs = [
            row[0]
            for row in connection.execute(
                "SELECT o.org_id FROM hub.core_pull_overview o UNION SELECT r.org_id FROM hub.covered_repo r"
                " ORDER BY org_id LIMIT %s",
                (ORGS_MAX,),
            ).fetchall()
        ]
    written = 0
    for org_id in orgs:
        now = context.clock()
        written += _apart(_take, context, org_id, now)
        _apart(_draw, context, org_id, now)
    if written:
        LOG.info("open pull request history: %d snapshots written", written)
    return written


# ---------------------------------------------------------------------------------------------------------- the read

_COLUMNS: dict[str, LiteralString] = {shown.ALL: "open", **age.SNAPSHOT_COLUMNS}
_NOTHING: tuple[Any, ...] = (None, None, None, None, 0, 0, 0, 0, False, None, None)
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
        "SELECT first_at, latest_at, begins, ends, slots, complete, gaps, absent, stale, age_since, coverage"
        " FROM hub.core_pull_open_window WHERE org_id = %s AND days = %s AND age = %s",
        (org_id, days, older or shown.ALL),
    ).fetchone()
    first, latest, begins, ends, slots, complete, gaps, absent, stale, since, coverage = window or _NOTHING
    rows: list[Any] = []
    if window is not None:
        # one range of an index each, put together here: joined in one statement they took 200 ms for 1,440 slots
        # where the planner had no statistics yet of the rows the job had just written
        state: LiteralString = "s.state" if older is None else "s.state_aged"
        slots_query: LiteralString = (
            "SELECT s.slot, " + state + " FROM hub.core_pull_open_slot s" + _RANGE + " ORDER BY s.slot"
        )
        points_query: LiteralString = (
            "SELECT s.slot, s." + _COLUMNS[older or shown.ALL] + " FROM hub.core_pull_open_point s" + _RANGE
        ) + scope.where("s")
        connection.execute(overview.NO_JIT)
        asked = {"org": org_id, "begin": begins, "end": ends, **scope.params()}
        counts = dict(connection.execute(points_query, asked, prepare=False).fetchall())
        found = connection.execute(slots_query, asked, prepare=False).fetchall()
        rows = [(slot, says, counts.get(slot)) for slot, says in found]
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
        "coverage": coverage or [],
        **({} if older is None else {"age": older, "age_since": overview.time_of(since)}),
    }


def check_days(value: str | None) -> int | None:
    """`days` of the query as a window of `DAYS`, None when it is none of them."""
    if value is None:
        return DEFAULT_DAYS
    return int(value) if value in {str(day) for day in DAYS} else None
