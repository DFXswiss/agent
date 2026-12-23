"""The outcomes of a task's pull requests from the hub's own state, compared first (ADR-1316 work package P8, first
slice; migration `20261223040233_pr_outcome_compare`).

P8 moves the outcomes and obligations of merged pull requests from the device's reads (`agent_runner.contexts.
outcomes`, a `GET /pulls/{n}` per pull request every 15 minutes, and `obligations`) to the hub's state. Before the hub
books anything from its own state, it compares: while the switch `pr_outcomes_compare` of `src/agent_hub/features.json`
is on, the job `contexts.pr_outcomes_compare` (`sweep`, every `INTERVAL_SECONDS`) derives the outcome of every covered
link and keeps it beside the outcome the link has booked, with the kind of their difference. It books, closes, notifies
and answers nothing and reads no GitHub; the device's reports (`agent_hub.tasks.completion.report`) and the watch's
bookings (`completion.settle_watched`) stay exactly as they are.

**Covered** (`_ROWS`): a link for which the watch serves its reader's state (ADR-1316 P3), built from the watch's own
parts, with no second copy of its conditions: the link's own task is open or an open task watches the adopted link
(`agent_hub.contexts.watch.WATCHER`, `WATCHED_OPEN`), and the reader's row of its core pull request is served
(`watch.PULL_STATE`: tied to the watching task `watch.WATCHING_TASK` by `hub.core_pull_task`, a listed coordinated
repository whose reader is `ok`). The row keeps the watching task (`task_id`). One deliberate difference: only a link a
session made (`hub.pr_link.session_id`); a person's link is never booked by anything (no device reports it and the
watch books only a session's links, `completion._WATCHED`), so comparing it would only count `hub_ahead`. A link
outside these conditions is not compared: there is no device fallback and no read of GitHub (ADR-1316 section 5).

**The hub's outcome** (`hub_outcome`): from `hub.core_pull` - `merged` at GitHub's `merged_at`, `closed` at GitHub's
`closed_at`, open (None) while the pull request is open, also after a reopen.

**The kinds** (`kind_of`, `KINDS`), the hub's outcome against the booked one (`hub.pr_link.outcome`, `merged` or
`closed`, cleared again by a reported reopen):

- `same`: both open, or both the same end at the same second;
- `hub_ahead`: the hub's state shows an end that is not booked yet (the device reads every `RECHECK`, never while the
  task's agent works);
- `booked_ended`: an end is booked and the hub's state shows the pull request open;
- `differs`: both ended, one `merged` and the other `closed`;
- `time`: the same end at another second.

Kinds that stay for good: `time` for a link no device reports (`agent_hub.contexts.watch.HUB_OUTCOME`), which the watch
books at its own time of the read; `hub_ahead` for a link whose task was closed before its end was booked (no device
reports a closed task's links); `booked_ended` for a pull request reopened after its task closed; and the last kind of
a link that left coverage with `reader` (below).

**Leaving coverage** (`decide`): a link that was covered in the pass before and is not now is written once more - after
a last comparison (`left_reason` `closed`) when its task closed and the reader's row is still served, which is the
usual end: the report that books the outcome closes the task in the same transaction, so the final kind (`same`,
`time`, `differs`) is compared and counted; else (`reader`: the reader's state is no longer served) with its last
values. `compared_at` is the newest pass that compared the link. A link that becomes covered again is compared as
before. A link removed with its `hub.pr_link` row is removed with it (`ON DELETE CASCADE`); the history trigger keeps
the row (E-66).

**Kept** (`record`, `hub.pr_link_outcome_compare`): one row per link the job ever covered, written for every link it
compares and once when the link leaves coverage. `hub_since` and `hub_changed_at` (the reader row's `changed_at` then)
stay while the hub's outcome and its time stay the same, `kind_since` while the kind stays, `changed_at` while nothing
of the comparison changed; with `booked_seen_at` (`hub.pr_link.outcome_seen_at`) they give the hub's lead over the
booking. **Counted** (`hub.pr_link_outcome_compare_day`): per UTC day and kind, every time a link's kind became that
kind (a new row or a change of its kind), in the same statement; an update only adds.

**Bounded** (ADR-1191): a pass walks the watch rows by their primary key in windows of `PAGE`, each window a read of its
keys (`_KEYS`, the one ordered read), a read of their rows (`_ROWS`, index probes per key) and at most one write
(`_RECORD`) in a transaction of its own; at most `MAX_PAGES` windows per pass, the next pass going on where the last one
stopped (`CURSORS`, per hub process; after the last watch row it starts over). It takes no row lock a request waits for.
Only one hub process walks at a time: a pass takes a session advisory lock with a try (`LOCK_KEY`) and, when another
process holds it, ends at once without a write. Each pass logs the watch rows walked, the links compared, those that
left coverage, whether it was cut, and the kinds of the links it compared.
"""

from __future__ import annotations

import logging
from collections import Counter
from collections.abc import Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any
from uuid import UUID

import psycopg

from agent_hub.contexts.watch import PULL_STATE, WATCHED_OPEN, WATCHER, WATCHING_TASK
from agent_hub.features import PR_OUTCOMES_COMPARE

Connection = psycopg.Connection[Any]
LOG = logging.getLogger("agent_hub.contexts")
INTERVAL_SECONDS = 300.0
"""The interval of the job: the round of the device's outcome reads (`agent_runner.contexts.outcomes.ROUND_S`)."""
PAGE = 500
"""The watch rows one window reads at most."""
MAX_PAGES = 1000
"""The windows of one pass at most; the next pass goes on after the last window (module docstring, "Bounded")."""
LOCK_KEY = 1316_0008
"""The session advisory lock of a pass (`pg_try_advisory_lock`): one hub process walks at a time."""
SAME, HUB_AHEAD, BOOKED_ENDED, DIFFERS, TIME = "same", "hub_ahead", "booked_ended", "differs", "time"
KINDS = (SAME, HUB_AHEAD, BOOKED_ENDED, DIFFERS, TIME)
"""The kinds of a comparison (module docstring, "The kinds"); the check of `kind` in both tables."""
CLOSED, READER = "closed", "reader"
"""Why a link left coverage (`left_reason`, module docstring "Leaving coverage")."""
Key = tuple[UUID, int, str]
START: Key = (UUID(int=0), -(2**31), "")
"""The cursor before the first watch row: no row has a smaller primary key (`epoch` is an `integer`)."""
CURSORS: dict[int, Key] = {}
"""Where the next pass of a hub process goes on, by its pool (module docstring, "Bounded")."""
Outcome = tuple[str | None, datetime | None]
"""An outcome and its time: `(None, None)` while open."""

_KEYS = (
    "SELECT wg_id, epoch, tag FROM hub.pr_link_watch WHERE (wg_id, epoch, tag) > (%(wg)s, %(epoch)s, %(tag)s)"
    " ORDER BY wg_id, epoch, tag LIMIT %(page)s"
)
"""The keys of one window after the cursor, in the order of the primary key (its index)."""
_ROWS = (
    f"SELECT w.wg_id, w.epoch, w.tag, {WATCHING_TASK}, {WATCHED_OPEN}, cp.state, cp.merged_at, cp.closed_at,"
    " cp.changed_at, l.outcome, l.outcome_at, l.outcome_seen_at, c.task_id, c.kind, c.covered, c.left_reason,"
    " c.hub_outcome, c.hub_at, c.booked_outcome, c.booked_at, c.booked_seen_at, c.hub_changed_at, c.hub_since,"
    " c.kind_since, c.changed_at, c.compared_at"
    " FROM unnest(%(wgs)s::uuid[], %(epochs)s::int[], %(tags)s::text[]) AS k(wg_id, epoch, tag)"
    " JOIN hub.pr_link_watch w ON w.wg_id = k.wg_id AND w.epoch = k.epoch AND w.tag = k.tag"
    " JOIN hub.pr_link l ON l.wg_id = w.wg_id AND l.epoch = w.epoch AND l.tag = w.tag AND l.session_id IS NOT NULL"
    f" JOIN hub.task t ON t.id = l.task_id{WATCHER}{PULL_STATE}"
    " LEFT JOIN hub.pr_link_outcome_compare c ON c.wg_id = w.wg_id AND c.epoch = w.epoch AND c.tag = w.tag"
)
"""The rows of a window's links a session made (module docstring, "Covered"): the watching task, whether the link is
watched for an open task, the reader's row when it is served (`cp.state` NULL otherwise), the booked outcome and the
link's kept comparison (`c.covered` NULL without one)."""
_COLUMNS = (
    "wg_id, epoch, tag, task_id, kind, covered, left_reason, hub_outcome, hub_at, booked_outcome, booked_at,"
    " booked_seen_at, hub_changed_at, hub_since, kind_since, changed_at, compared_at"
)
_RECORD = (
    "WITH k AS (SELECT * FROM unnest(%(wgs)s::uuid[], %(epochs)s::int[], %(tags)s::text[], %(tasks)s::uuid[],"
    " %(kinds)s::text[], %(covered)s::boolean[], %(lefts)s::text[], %(hub_outcomes)s::text[],"
    " %(hub_ats)s::timestamptz[], %(booked_outcomes)s::text[], %(booked_ats)s::timestamptz[],"
    " %(booked_seens)s::timestamptz[], %(hub_changeds)s::timestamptz[], %(hub_sinces)s::timestamptz[],"
    " %(kind_sinces)s::timestamptz[], %(changeds)s::timestamptz[], %(compareds)s::timestamptz[],"
    f" %(counted)s::boolean[]) AS k({_COLUMNS}, counted)),"
    f" kept AS (INSERT INTO hub.pr_link_outcome_compare AS c ({_COLUMNS}) SELECT {_COLUMNS} FROM k"
    " ON CONFLICT (wg_id, epoch, tag) DO UPDATE SET task_id = EXCLUDED.task_id, kind = EXCLUDED.kind,"
    " covered = EXCLUDED.covered, left_reason = EXCLUDED.left_reason, hub_outcome = EXCLUDED.hub_outcome,"
    " hub_at = EXCLUDED.hub_at, booked_outcome = EXCLUDED.booked_outcome, booked_at = EXCLUDED.booked_at,"
    " booked_seen_at = EXCLUDED.booked_seen_at, hub_changed_at = EXCLUDED.hub_changed_at,"
    " hub_since = EXCLUDED.hub_since, kind_since = EXCLUDED.kind_since, changed_at = EXCLUDED.changed_at,"
    " compared_at = EXCLUDED.compared_at),"
    " counted AS (INSERT INTO hub.pr_link_outcome_compare_day AS d (day, kind, changes)"
    " SELECT %(day)s, kind, count(*) FROM k WHERE counted GROUP BY kind"
    " ON CONFLICT (day, kind) DO UPDATE SET changes = d.changes + EXCLUDED.changes)"
    " SELECT 1"
)
"""The rows `decide` made for one window and the day's counts of their kinds, in one statement (module docstring,
"Kept" and "Counted")."""
_TRY_LOCK = "SELECT pg_catalog.pg_try_advisory_lock(%s)"
_UNLOCK = "SELECT pg_catalog.pg_advisory_unlock(%s)"


@dataclass(frozen=True)
class Prior:
    """A link's kept comparison (`hub.pr_link_outcome_compare`)."""

    task_id: UUID
    kind: str
    covered: bool
    left_reason: str | None
    hub: Outcome
    booked: Outcome
    booked_seen_at: datetime | None
    hub_changed_at: datetime | None
    hub_since: datetime
    kind_since: datetime
    changed_at: datetime
    compared_at: datetime


@dataclass(frozen=True)
class Seen:
    """One row of `_ROWS`: a link a session made, as the hub's state shows it now."""

    key: Key
    task_id: UUID
    open: bool
    state: str | None
    """The reader's state of the link's pull request, None while it is not served."""
    merged_at: datetime | None
    closed_at: datetime | None
    changed_at: datetime | None
    booked: Outcome
    booked_seen_at: datetime | None
    prior: Prior | None


@dataclass(frozen=True)
class Row:
    """One row `record` writes (`_COLUMNS`) and whether its kind is counted (a new kind of the link)."""

    key: Key
    task_id: UUID
    kind: str
    covered: bool
    left_reason: str | None
    hub: Outcome
    booked: Outcome
    booked_seen_at: datetime | None
    hub_changed_at: datetime | None
    hub_since: datetime
    kind_since: datetime
    changed_at: datetime
    compared_at: datetime
    counted: bool


def hub_outcome(state: str, merged_at: datetime | None, closed_at: datetime | None) -> Outcome:
    """The hub's outcome of a core pull request (module docstring, "The hub's outcome")."""
    if state == "merged":
        return ("merged", merged_at)
    if state == "closed":
        return ("closed", closed_at)
    return (None, None)


def _second(value: datetime | None) -> datetime | None:
    return None if value is None else value.replace(microsecond=0)


def kind_of(hub: Outcome, booked: Outcome) -> str:
    """The kind of the difference of the hub's outcome and the booked one (module docstring, "The kinds")."""
    if hub[0] is None:
        return SAME if booked[0] is None else BOOKED_ENDED
    if booked[0] is None:
        return HUB_AHEAD
    if booked[0] != hub[0]:
        return DIFFERS
    same_second = hub[1] is not None and _second(hub[1]) == _second(booked[1])
    return SAME if same_second else TIME


def seen(row: Sequence[Any]) -> Seen:
    """A row of `_ROWS`."""
    prior = None
    if row[14] is not None:
        prior = Prior(
            task_id=row[12],
            kind=row[13],
            covered=row[14],
            left_reason=row[15],
            hub=(row[16], row[17]),
            booked=(row[18], row[19]),
            booked_seen_at=row[20],
            hub_changed_at=row[21],
            hub_since=row[22],
            kind_since=row[23],
            changed_at=row[24],
            compared_at=row[25],
        )
    return Seen(
        (row[0], int(row[1]), str(row[2])),
        row[3],
        bool(row[4]),
        row[5],
        row[6],
        row[7],
        row[8],
        (row[9], row[10]),
        row[11],
        prior,
    )


def _left(prior: Prior, item: Seen, now: datetime) -> Row:
    """The row of a link that left coverage without a last comparison (`reader`): its last values."""
    return Row(
        item.key,
        prior.task_id,
        prior.kind,
        False,
        READER,
        prior.hub,
        prior.booked,
        prior.booked_seen_at,
        prior.hub_changed_at,
        prior.hub_since,
        prior.kind_since,
        now,
        prior.compared_at,
        False,
    )


def decide(item: Seen, now: datetime) -> Row | None:
    """What a pass writes for one link (module docstring, "Covered", "Leaving coverage" and "Kept"); None for a link
    that is not covered now and was not covered in the pass before."""
    prior = item.prior
    covered = item.open and item.state is not None
    if not covered:
        if prior is None or not prior.covered:
            return None
        if item.state is None:
            return _left(prior, item, now)
    hub = hub_outcome(str(item.state), item.merged_at, item.closed_at)
    kind = kind_of(hub, item.booked)
    left = None if covered else CLOSED
    values = (item.task_id, kind, covered, left, hub, item.booked, item.booked_seen_at)
    if prior is None:
        return Row(item.key, *values, item.changed_at, now, now, now, now, True)
    same_hub = prior.hub == hub
    before = (
        prior.task_id,
        prior.kind,
        prior.covered,
        prior.left_reason,
        prior.hub,
        prior.booked,
        prior.booked_seen_at,
    )
    return Row(
        item.key,
        *values,
        prior.hub_changed_at if same_hub else item.changed_at,
        prior.hub_since if same_hub else now,
        prior.kind_since if prior.kind == kind else now,
        prior.changed_at if before == values else now,
        now,
        prior.kind != kind,
    )


def window_keys(connection: Connection, cursor: Key) -> list[Key]:
    """The keys of the window after `cursor` (`_KEYS`)."""
    params = {"wg": cursor[0], "epoch": cursor[1], "tag": cursor[2], "page": PAGE}
    return [(row[0], int(row[1]), str(row[2])) for row in connection.execute(_KEYS, params).fetchall()]


def window_rows(connection: Connection, keys: Sequence[Key]) -> list[Seen]:
    """The rows of the window's links a session made (`_ROWS`); nothing without a key."""
    if not keys:
        return []
    params = {"wgs": [key[0] for key in keys], "epochs": [key[1] for key in keys], "tags": [key[2] for key in keys]}
    return [seen(row) for row in connection.execute(_ROWS, params).fetchall()]


def record(connection: Connection, rows: Sequence[Row], now: datetime) -> None:
    """Write the rows of a window and count their new kinds (`_RECORD`); nothing without a row."""
    if not rows:
        return
    connection.execute(
        _RECORD,
        {
            "day": now.astimezone(UTC).date(),
            "wgs": [row.key[0] for row in rows],
            "epochs": [row.key[1] for row in rows],
            "tags": [row.key[2] for row in rows],
            "tasks": [row.task_id for row in rows],
            "kinds": [row.kind for row in rows],
            "covered": [row.covered for row in rows],
            "lefts": [row.left_reason for row in rows],
            "hub_outcomes": [row.hub[0] for row in rows],
            "hub_ats": [row.hub[1] for row in rows],
            "booked_outcomes": [row.booked[0] for row in rows],
            "booked_ats": [row.booked[1] for row in rows],
            "booked_seens": [row.booked_seen_at for row in rows],
            "hub_changeds": [row.hub_changed_at for row in rows],
            "hub_sinces": [row.hub_since for row in rows],
            "kind_sinces": [row.kind_since for row in rows],
            "changeds": [row.changed_at for row in rows],
            "compareds": [row.compared_at for row in rows],
            "counted": [row.counted for row in rows],
        },
    )


@dataclass
class Pass:
    """What one pass did (module docstring, "Bounded"): the figures of its log line."""

    walked: int = 0
    compared: int = 0
    left: int = 0
    cut: bool = True
    kinds: Counter[str] = field(default_factory=Counter)

    def line(self) -> str:
        figures = " ".join(f"{kind}={self.kinds[kind]}" for kind in KINDS)
        return (
            f"contexts.pr_outcomes_compare walked={self.walked} compared={self.compared} left={self.left}"
            f" cut={int(self.cut)} {figures}"
        )


def walk(connection: Connection, cursor: Key, now: datetime) -> tuple[Pass, Key]:
    """The windows of one pass from `cursor`, each in a transaction of its own; the pass and where the next one goes
    on."""
    done = Pass()
    for _ in range(MAX_PAGES):
        with connection.transaction():
            keys = window_keys(connection, cursor)
            rows = [row for row in (decide(item, now) for item in window_rows(connection, keys)) if row is not None]
            record(connection, rows, now)
        compared = [row for row in rows if row.left_reason != READER]
        done.walked += len(keys)
        done.compared += len(compared)
        done.left += sum(not row.covered for row in rows)
        done.kinds.update(row.kind for row in compared)
        if len(keys) < PAGE:
            done.cut = False
            return done, START
        cursor = keys[-1]
    return done, cursor


def sweep(context: Any) -> Pass | None:
    """One pass of the job `contexts.pr_outcomes_compare` (module docstring), logged; None while the switch is off or
    another hub process walks (then logged as skipped, with no write)."""
    if not context.config.features.enabled(PR_OUTCOMES_COMPARE):
        return None
    now = context.clock()
    with context.pool.connection() as connection:
        with connection.transaction():
            locked = bool(connection.execute(_TRY_LOCK, (LOCK_KEY,)).fetchone()[0])
        if not locked:
            LOG.info("contexts.pr_outcomes_compare skipped=locked")
            return None
        try:
            done, CURSORS[id(context.pool)] = walk(connection, CURSORS.get(id(context.pool), START), now)
        finally:
            with connection.transaction():
                connection.execute(_UNLOCK, (LOCK_KEY,))
    LOG.info(done.line())
    return done
