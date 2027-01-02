"""The outcomes of a task's pull requests from the hub's own state, compared first (ADR-1316 work package P8, first
slice; migration `20261223040233_pr_outcome_compare`).

P8 moves the outcomes and obligations of merged pull requests from the device's reads (`agent_runner.contexts.
outcomes`, a `GET /pulls/{n}` per pull request every 15 minutes, and `obligations`) to the hub's state. Before the hub
books anything from its own state, it compares: while the switch `pr_outcomes_compare` of `src/agent_hub/features.json`
is on, the job `contexts.pr_outcomes_compare` (`sweep`, every `INTERVAL_SECONDS`) derives the outcome of every covered
link and keeps it beside the outcome the link has booked, with the kind of their difference. The comparison itself
books, closes, notifies and answers nothing and reads no GitHub; the device's reports
(`agent_hub.tasks.completion.report`) and the watch's bookings (`completion.settle_watched`) stay as they are. Only
while the switch `pr_outcomes_book` is on does a pass also book (second slice, "Booking" below); that switch alone
runs the pass, with or without `pr_outcomes_compare`.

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
a link that left coverage with `reader` (below) while the reader does not serve its state again.

**Leaving coverage** (`decide`): a link that was covered in the pass before and is not now is written once more - after
a last comparison (`left_reason` `closed`) when its task closed and the reader's row is still served, which is the
usual end: the report that books the outcome closes the task in the same transaction, so the final kind (`same`,
`time`, `differs`) is compared and counted; else (`reader`: the reader's state is no longer served) with its last
values. A link that left with `reader` gets that last comparison in the first pass that finds the reader serving its
state again while the link is not open; one that is open then is covered and compared as before. A link removed with
its `hub.pr_link` row is removed with it (`ON DELETE CASCADE`); the history trigger keeps the row (E-66).

**Kept** (`record`, `hub.pr_link_outcome_compare`): one row per link the job ever covered, written only when a value of
its comparison changes, the link leaves coverage or returns to it (`changed_at`). `hub_since` and `hub_changed_at` (the
reader row's `changed_at` then) stay while the hub's outcome and its time stay the same, `kind_since` while the kind
stays; with `booked_seen_at` (`hub.pr_link.outcome_seen_at`) they give the hub's lead over the booking. **Counted**
(`hub.pr_link_outcome_compare_day`): per UTC day and kind, every time a link's kind became that kind (a new row or a
change of its kind), in the same statement; an update only adds. **Fresh** (`hub.pr_link_outcome_compare_cycle`, one
row): the newest complete cycle of passes over every watch row, from the pass that began at the first watch row
(`started_at`) to the one that reached the last (`completed_at`); a covered row was compared within that cycle, and its
values held then unless `changed_at` is newer.

**Bounded** (ADR-1191): a pass walks the watch rows by their primary key in windows of `PAGE`, each window a read of its
keys (`_KEYS`, the one ordered read), a read of their rows (`_ROWS`, index probes per key) and at most one write
(`_RECORD`, and `_CYCLE` in the window that reaches the last watch row) in a transaction of its own; at most `MAX_PAGES`
windows per pass, the next pass going on where the last one stopped (`CURSORS`, per hub process; after the last watch
row it starts over). It takes no row lock a request waits for. Only one hub process walks at a time: a pass takes a
session advisory lock with a try (`LOCK_KEY`) and, when another process holds it, ends at once without a write. Each
pass logs the watch rows walked, the links compared, the rows written, those that left coverage, the links it booked,
whether it was cut, and the kinds of the links it compared.

**Window size** (second slice): a window holds `PAGE` 250 watch rows. With 500 the pass in which every task closes at
once - every covered row written, each with its history row - took up to 49.5 ms per window transaction on the work VM
of the first slice and up to 83.5 ms in a reviewer's run; the write and the row read grow with the rows of the window,
so half the rows is expected to take about half that (some 25 to 45 ms), leaving room below 100 ms. That is an
expectation from the measured figures, to be confirmed by a person's heavy run of the timing test. `MAX_PAGES` grows
to 2000, so one pass still reaches as many watch rows.

**Booking** (`agent_hub.tasks.hub_booking`, ADR-1316 P8 second slice): while the switch `pr_outcomes_book` of
`src/agent_hub/features.json` is on - it runs the pass by itself, whatever `pr_outcomes_compare` says -, a pass also
books the hub's outcome of every covered link of an open task (its own task: an adopted link of a closed task is not
booked) whose kind is not `same` and whose end has GitHub's time (`Decision.book`, `bookable`), each in a transaction
of its own after its window's, at most `BOOK_MAX` tried per pass. A booked `merged` is never replaced by an outcome
other than `merged`: a merge is final at GitHub, and a reader that shows the pull request otherwise is behind (the
comparison still counts that kind). A pass books an end the link has not booked only once the link's watch row shows
that end (`Seen.watched`, the device's last report of the hub's own state, `agent_hub.contexts.watch`): a booked end
takes the link out of the watch's assignment, and the device whose outcome round reads nothing of a covered link at
GitHub (ADR-2032) learns the end only from that assignment, so it must have seen the end first - else it never reports
the merge, and the review facts the merge waits for never arrive. A reopen and a new time of the same outcome wait for
nothing: they keep the link in the assignment or change nothing there. Nor waits an end no device's watch can report
(`unwatched`): the device the assignment names reported last that it cannot open the link (`UNOPENED`: the task's
newest main session moved to a device that holds no record of the link's session), or no device reported the link for
more than `watch.BOUND_S` (no device asks for it). The device that opened the pull request then reads it at GitHub
itself (`agent_runner.contexts.outcomes`), and its report of a booked link stays counted (`completion._HELD`), so the
pass books the end alone instead of holding that report without bound. A missing time of the newest report waits.

**Current** (`current`): a pass books only from a reader's row that is current and newer than what is booked. A row can
be behind GitHub while its reader is `ok` (a lost entry of the queue waits for the reconciliation, `agent_hub.pulls.
queue`), and a device may have reported the link's outcome from its own read of GitHub before the link was covered. So
the row's time (`watch.END_COLUMNS`: the newer of its read and the repository's last complete reconciliation, ADR-1490)
must be at most `pulls.device_pull.FRESH_S` old and not older than the booked outcome: for a booked end the time the
hub first saw it (`hub.pr_link.outcome_seen_at`), for a booked open state the pass that last wrote the link's comparison
with it (`Prior.changed_at`; an open state other than the one the comparison keeps changed at a time unknown to the
pass, which then books nothing for the link). A link without a kept comparison (its first pass) has no such time: its
open state is taken as never ended, and its row only has to be current by `FRESH_S`. A link whose row is not current is
compared as before and booked by a later pass, once its reader read it again. The booking reads the link again under
its task's lock and books only over the booked outcome the pass decided over (`Decision.over`, `hub_booking.book`).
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

from agent_hub.contexts.watch import BOUND_S, END_COLUMNS, PULL_STATE, WATCHED_OPEN, WATCHER, WATCHING_TASK
from agent_hub.db import advisory
from agent_hub.features import PR_OUTCOMES_BOOK, PR_OUTCOMES_COMPARE
from agent_hub.pulls.device_pull import FRESH_S
from agent_hub.sessions.effects import Effects

Connection = psycopg.Connection[Any]
LOG = logging.getLogger("agent_hub.contexts")
INTERVAL_SECONDS = 300.0
"""The interval of the job: the round of the device's outcome reads (`agent_runner.contexts.outcomes.ROUND_S`)."""
PAGE = 250
"""The watch rows one window reads at most (module docstring, "Window size")."""
MAX_PAGES = 2000
"""The windows of one pass at most; the next pass goes on after the last window (module docstring, "Bounded")."""
BOOK_MAX = 200
"""The bookings one pass tries at most (module docstring, "Booking"); the rest wait for the next pass."""
LOCK_KEY = 1316_0008
"""The session advisory lock of a pass (`pg_try_advisory_lock`): one hub process walks at a time."""
SAME, HUB_AHEAD, BOOKED_ENDED, DIFFERS, TIME = "same", "hub_ahead", "booked_ended", "differs", "time"
KINDS = (SAME, HUB_AHEAD, BOOKED_ENDED, DIFFERS, TIME)
"""The kinds of a comparison (module docstring, "The kinds"); the check of `kind` in both tables."""
CLOSED, READER = "closed", "reader"
"""Why a link left coverage (`left_reason`, module docstring "Leaving coverage")."""
UNOPENED = "unopened"
"""The reason of a device's report that it cannot open the link (`hub.pr_link_watch.reason`; module docstring,
"Booking", `unwatched`)."""
Key = tuple[UUID, int, str]
START: Key = (UUID(int=0), -(2**31), "")
"""The cursor before the first watch row: no row has a smaller primary key (`epoch` is an `integer`)."""
CURSORS: dict[int, tuple[Key, datetime]] = {}
"""Where the next pass of a hub process goes on, by its pool, and when its cycle began (module docstring, "Bounded" and
"Fresh")."""
JOB = "contexts.pr_outcomes_compare"
"""The job's name: its log line and its row of `hub.pr_link_outcome_compare_cycle`."""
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
    f" c.kind_since, c.changed_at, t.state <> 'closed', w.state, {END_COLUMNS}, w.reason, w.polled_at"
    " FROM unnest(%(wgs)s::uuid[], %(epochs)s::int[], %(tags)s::text[]) AS k(wg_id, epoch, tag)"
    " JOIN hub.pr_link_watch w ON w.wg_id = k.wg_id AND w.epoch = k.epoch AND w.tag = k.tag"
    " JOIN hub.pr_link l ON l.wg_id = w.wg_id AND l.epoch = w.epoch AND l.tag = w.tag AND l.session_id IS NOT NULL"
    f" JOIN hub.task t ON t.id = l.task_id{WATCHER}{PULL_STATE}"
    " LEFT JOIN hub.pr_link_outcome_compare c ON c.wg_id = w.wg_id AND c.epoch = w.epoch AND c.tag = w.tag"
)
"""The rows of a window's links a session made (module docstring, "Covered"): the watching task, whether the link is
watched for an open task, the reader's row when it is served (`cp.state` NULL otherwise), the booked outcome and the
link's kept comparison (`c.covered` NULL without one), whether the link's own task is open, the state the link's
watch row shows, the reader's `END_COLUMNS`, of which the last is how current its row is, and the reason and time of
the watch row's newest report (the booking's conditions, module docstring "Booking" and "Current"); all of rows the
statement joins already."""
_COLUMNS = (
    "wg_id, epoch, tag, task_id, kind, covered, left_reason, hub_outcome, hub_at, booked_outcome, booked_at,"
    " booked_seen_at, hub_changed_at, hub_since, kind_since, changed_at"
)
_RECORD = (
    "WITH k AS (SELECT * FROM unnest(%(wgs)s::uuid[], %(epochs)s::int[], %(tags)s::text[], %(tasks)s::uuid[],"
    " %(kinds)s::text[], %(covered)s::boolean[], %(lefts)s::text[], %(hub_outcomes)s::text[],"
    " %(hub_ats)s::timestamptz[], %(booked_outcomes)s::text[], %(booked_ats)s::timestamptz[],"
    " %(booked_seens)s::timestamptz[], %(hub_changeds)s::timestamptz[], %(hub_sinces)s::timestamptz[],"
    " %(kind_sinces)s::timestamptz[], %(changeds)s::timestamptz[], %(counted)s::boolean[])"
    f" AS k({_COLUMNS}, counted)),"
    f" kept AS (INSERT INTO hub.pr_link_outcome_compare AS c ({_COLUMNS}) SELECT {_COLUMNS} FROM k"
    " ON CONFLICT (wg_id, epoch, tag) DO UPDATE SET task_id = EXCLUDED.task_id, kind = EXCLUDED.kind,"
    " covered = EXCLUDED.covered, left_reason = EXCLUDED.left_reason, hub_outcome = EXCLUDED.hub_outcome,"
    " hub_at = EXCLUDED.hub_at, booked_outcome = EXCLUDED.booked_outcome, booked_at = EXCLUDED.booked_at,"
    " booked_seen_at = EXCLUDED.booked_seen_at, hub_changed_at = EXCLUDED.hub_changed_at,"
    " hub_since = EXCLUDED.hub_since, kind_since = EXCLUDED.kind_since, changed_at = EXCLUDED.changed_at),"
    " counted AS (INSERT INTO hub.pr_link_outcome_compare_day AS d (day, kind, changes)"
    " SELECT %(day)s, kind, count(*) FROM k WHERE counted GROUP BY kind"
    " ON CONFLICT (day, kind) DO UPDATE SET changes = d.changes + EXCLUDED.changes)"
    " SELECT 1"
)
"""The rows `decide` made for one window and the day's counts of their kinds, in one statement (module docstring,
"Kept" and "Counted")."""
_CYCLE = (
    "INSERT INTO hub.pr_link_outcome_compare_cycle (job, started_at, completed_at) VALUES (%s, %s, %s)"
    " ON CONFLICT (job) DO UPDATE SET started_at = EXCLUDED.started_at, completed_at = EXCLUDED.completed_at"
)
"""The newest complete cycle of passes (module docstring, "Fresh"), written by the window that reaches the last watch
row."""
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
    own_open: bool = True
    """The link's own task is open (an adopted link's own task may be closed while its watching task is open)."""
    watched: str | None = None
    """The state the link's watch row shows (`hub.pr_link_watch.state`, the device's last report; module docstring,
    "Booking"), None before its first report."""
    as_of: datetime | None = None
    """How current the reader's row is (the last of `END_COLUMNS`; module docstring, "Current"), None while it is not
    served."""
    watch_reason: str | None = None
    """The reason of the watch row's newest report (`hub.pr_link_watch.reason`; `UNOPENED`: the device the assignment
    names cannot open the link; module docstring, "Booking"), None without one."""
    polled_at: datetime | None = None
    """The time of the watch row's newest report at all (`hub.pr_link_watch.polled_at`), None without one."""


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
    counted: bool


@dataclass(frozen=True)
class Decision:
    """What a pass does with one link: the kind it compared (None: the link was not compared) and the row it writes
    (None: nothing changed)."""

    kind: str | None
    row: Row | None
    book: tuple[Key, Outcome] | None = None
    """The link and the hub's outcome to book while the switch `pr_outcomes_book` is on: a covered link of an open task
    whose outcome the hub may book (`bookable`, module docstring "Booking"); None otherwise."""
    over: Outcome | None = None
    """The booked outcome the booking was decided over (module docstring, "Current"), with `book`."""


NOTHING = Decision(None, None)
"""A link a pass neither compares nor writes."""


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


def bookable(hub: Outcome, booked: Outcome) -> bool:
    """The hub books its outcome over the booked one (module docstring, "Booking"): they differ, the hub's end has
    GitHub's time (a reader row without it books nothing), and the booked one is no merge the hub does not show - a
    merge is final at GitHub, so a reader that shows it otherwise is behind."""
    if kind_of(hub, booked) == SAME or (hub[0] is not None and hub[1] is None):
        return False
    return booked[0] != "merged" or hub[0] == "merged"


def seen_end(item: Seen, hub: Outcome, now: datetime) -> bool:
    """Whether the hub may book the end `hub` (module docstring, "Booking"): always for a reopen and for a new time of
    the booked outcome, else once the device's last report named that end or no device's watch can report it
    (`unwatched`)."""
    return hub[0] is None or hub[0] == item.booked[0] or item.watched == hub[0] or unwatched(item, now)


def unwatched(item: Seen, now: datetime) -> bool:
    """No device's watch can report the link's end (module docstring, "Booking"): the device the assignment names
    reported last that it cannot open the link (`UNOPENED`), or the newest report is more than `BOUND_S` old at `now`; a
    missing time of the newest report waits."""
    stale = item.polled_at is not None and (now - item.polled_at).total_seconds() > BOUND_S
    return item.watch_reason == UNOPENED or stale


def current(item: Seen, now: datetime) -> bool:
    """Whether the reader's row is current enough to book over the booked outcome (module docstring, "Current"): at most
    `FRESH_S` old at `now` and not older than the booked outcome - a booked end's `booked_seen_at`, a booked open
    state's `Prior.changed_at` while the comparison keeps that state (another kept state: nothing is booked; no kept
    comparison: no bound)."""
    as_of = item.as_of
    if as_of is None or (now - as_of).total_seconds() > FRESH_S:
        return False
    if item.booked[0] is not None:
        return item.booked_seen_at is None or as_of >= item.booked_seen_at
    prior = item.prior
    return prior is None or (prior.booked == item.booked and as_of >= prior.changed_at)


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
        bool(row[25]),
        None if row[26] is None else str(row[26]),
        row[29],
        None if row[30] is None else str(row[30]),
        row[31],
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
        False,
    )


def decide(item: Seen, now: datetime) -> Decision:
    """What a pass does with one link (module docstring, "Covered", "Leaving coverage" and "Kept"): a covered link is
    compared; a link that left is compared a last time while its reader's state is served and it is not open - once
    after it was covered (the usual end) or after it left with `reader`; a link whose reader's state goes leaves with
    its last values. A row is written only when something of it changes."""
    prior = item.prior
    covered = item.open and item.state is not None
    if not covered:
        if prior is None:
            return NOTHING
        if prior.covered and item.state is None:
            return Decision(None, _left(prior, item, now))
        if item.state is None or not (prior.covered or prior.left_reason == READER):
            return NOTHING
    hub = hub_outcome(str(item.state), item.merged_at, item.closed_at)
    kind = kind_of(hub, item.booked)
    left = None if covered else CLOSED
    values = (item.task_id, kind, covered, left, hub, item.booked, item.booked_seen_at)
    book: tuple[Key, Outcome] | None = None
    over: Outcome | None = None
    if covered and item.own_open and bookable(hub, item.booked) and seen_end(item, hub, now) and current(item, now):
        book, over = (item.key, hub), item.booked
    if prior is None:
        return Decision(kind, Row(item.key, *values, item.changed_at, now, now, now, True), book, over)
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
    if before == values:
        return Decision(kind, None, book, over)
    row = Row(
        item.key,
        *values,
        prior.hub_changed_at if same_hub else item.changed_at,
        prior.hub_since if same_hub else now,
        prior.kind_since if prior.kind == kind else now,
        now,
        prior.kind != kind,
    )
    return Decision(kind, row, book, over)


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
            "counted": [row.counted for row in rows],
        },
    )


@dataclass
class Pass:
    """What one pass did (module docstring, "Bounded"): the figures of its log line."""

    walked: int = 0
    compared: int = 0
    written: int = 0
    left: int = 0
    booked: int = 0
    cut: bool = True
    kinds: Counter[str] = field(default_factory=Counter)
    tried: int = 0
    """The bookings tried (`BOOK_MAX`), booked or not."""

    def line(self) -> str:
        figures = " ".join(f"{kind}={self.kinds[kind]}" for kind in KINDS)
        return (
            f"{JOB} walked={self.walked} compared={self.compared} written={self.written} left={self.left}"
            f" booked={self.booked} cut={int(self.cut)} {figures}"
        )


def _book(connection: Connection, decisions: Sequence[Decision], now: datetime, done: Pass) -> None:
    """Book the hub's outcome of each decision that asks for it (module docstring, "Booking"), each in a transaction
    of its own whose effects are sent after its commit, until the pass tried `BOOK_MAX`. A booked outcome is a new state
    of its link: the pass of the stored states begins after the commit (`agent_hub.contexts.linkstates.wake`)."""
    from agent_hub.contexts import linkstates  # noqa: PLC0415 - the contexts area imports the tasks area
    from agent_hub.pulls.covered import created as created_pulls  # noqa: PLC0415 - the pulls area imports the tasks
    from agent_hub.records import outside_hold  # noqa: PLC0415 - it imports the pulls area
    from agent_hub.tasks import completion, hub_booking  # noqa: PLC0415 - the booking imports this module

    for decision in decisions:
        if decision.book is None or done.tried >= BOOK_MAX:
            continue
        done.tried += 1
        effects = Effects()
        with connection.transaction():
            booked = hub_booking.book(connection, *decision.book, now, effects, over=decision.over)
        if booked:
            created_pulls.wake()  # the outcome of a link is stored
            outside_hold.wake()  # and the `off` of a merged one holds nothing any more
            completion.link_ended(*decision.book[0])
        effects.flush()
        if booked:
            wg, epoch, tag = decision.book[0]
            linkstates.HOLDING.leave(wg, [(epoch, tag)])
            linkstates.wake()
        done.booked += booked


def walk(
    connection: Connection, cursor: Key, started: datetime, now: datetime, *, booking: bool = False
) -> tuple[Pass, Key]:
    """The windows of one pass from `cursor` of the cycle that began at `started`, each in a transaction of its own;
    the window that reaches the last watch row records the complete cycle (`_CYCLE`); while `booking`, the bookings of
    each window follow its commit (`_book`). The pass and where the next one goes on."""
    done = Pass()
    for _ in range(MAX_PAGES):
        with connection.transaction():
            keys = window_keys(connection, cursor)
            decisions = [decide(item, now) for item in window_rows(connection, keys)]
            rows = [decision.row for decision in decisions if decision.row is not None]
            record(connection, rows, now)
            if len(keys) < PAGE:
                connection.execute(_CYCLE, (JOB, started, now))
        compared = [decision.kind for decision in decisions if decision.kind is not None]
        done.walked += len(keys)
        done.compared += len(compared)
        done.written += len(rows)
        done.left += sum(not row.covered for row in rows)
        done.kinds.update(compared)
        if booking:
            _book(connection, decisions, now, done)
        if len(keys) < PAGE:
            done.cut = False
            return done, START
        cursor = keys[-1]
    return done, cursor


def sweep(context: Any) -> Pass | None:
    """One pass of the job `contexts.pr_outcomes_compare` (module docstring), logged; None while both switches are off
    (`pr_outcomes_book` alone runs the pass, "Booking") or another hub process walks (then logged as skipped, with no
    write)."""
    switches = context.config.features
    booking = switches.enabled(PR_OUTCOMES_BOOK)
    if not booking and not switches.enabled(PR_OUTCOMES_COMPARE):
        return None
    now = context.clock()
    with context.pool.connection() as connection:
        with connection.transaction():
            locked = bool(connection.execute(_TRY_LOCK, (LOCK_KEY,)).fetchone()[0])
        if not locked:
            LOG.info("%s skipped=locked", JOB)
            return None
        try:
            cursor, started = CURSORS.get(id(context.pool), (START, now))
            if cursor == START:
                started = now  # a new cycle begins with this pass
            done, cursor = walk(connection, cursor, started, now, booking=booking)
            CURSORS[id(context.pool)] = (cursor, started)
        finally:  # a failed unlock closes the connection, so the lock never stays on a pooled one
            advisory.unlock(connection, _UNLOCK, (LOCK_KEY,), key=LOCK_KEY, owner=JOB)
    LOG.info(done.line())
    return done
