"""The reported GitHub budgets in the hub database (ADR-1051 section 2; migration `20261212160512_github_budgets`).

- `record`: one report of a device, in its request - its newest word on each budget (`hub.github_budget_word`, the
  device's row replaced as GitHub's word moves, `WORD_UPSERT`), the counts, holds and longest holds of each lane added
  to the minute of the receipt together with the lowest remaining of the minute (`hub.github_budget_count`, an update
  only adds), its sessions added to the window's (`hub.github_budget_window`, an update only adds), and the report
  itself in one row of `hub.github_budget_report` for the fold.
- `fold`: one pass of the job `github_budgets.fold` (ADR-1914 section 2b), out of every request: the reports not
  folded yet, each as of its receipt, into the hour (`hub.github_budget_hour`, `HOUR_UPSERT`, for the capacity view of
  ADR-1914), the changes of the limit, the breakdown and the defects of its holds (`defects.budget_holds`: the counter
  and an audit row, in every lane), then marked folded.
- `record_hub`: one pass of the hub's own meter (`hub_meter`, ADR-1914 section 2a) into the same hour and limit
  changes - never into the minute rows of the executors' view -, and its holds as defects with `source: hub`.
- `record_apps`, `record_owners`, `apps`, `owners`: the webhook alarms (`view` module docstring) - each executor's
  newest word on its Apps' events and on the open pull requests of the owners with an active hook, and what is missing
  or silent.
- `views`: the merged view of each identity and resource (`view.merge`) from what the database holds now: the newest
  words of every device, the counts of the last `max(view.RATE_S, view.HELD_S)` and the sessions of the window.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import UUID

from psycopg.types.json import Jsonb

from agent_hub.github_budgets import defects, hub_meter, view

LANES = view.LANES


@dataclass(frozen=True)
class Item:
    """One budget of a device's report (`contracts/api/device-github-budgets.request.json`)."""

    identity: str
    resource: str
    limit: int
    remaining: int
    reset: int
    seen: int
    counted: dict[str, int] = field(default_factory=dict)
    held: dict[str, int] = field(default_factory=dict)
    longest: dict[str, int] = field(default_factory=dict)
    sessions: tuple[str, ...] = ()
    calls: tuple[tuple[str, str, str, int], ...] = ()
    """`(kind, endpoint, outcome, count)` since the executor's last report (ADR-1914 addendum)."""
    session_calls: tuple[tuple[str, int], ...] = ()
    """`(session, counted requests)` since the executor's last report."""


CALL_UPSERT = (
    "INSERT INTO hub.github_call_hour AS h (identity, resource, hour, kind, endpoint, outcome, calls)"
    " SELECT i, r, %s, k, e, o, c"
    " FROM unnest(%s::text[], %s::text[], %s::text[], %s::text[], %s::text[], %s::bigint[]) AS t(i, r, k, e, o, c)"
    " ON CONFLICT (identity, resource, hour, kind, endpoint, outcome) DO UPDATE SET calls = h.calls + EXCLUDED.calls"
)
"""A report's requests by budget, type, endpoint and outcome added to the hour (`hub.github_call_hour`): one statement
for the whole report, its keys made unique first."""
TASKS_OF = "SELECT id::text, task_id FROM hub.session WHERE id = ANY(%s::uuid[])"
TASK_UPSERT = (
    "INSERT INTO hub.github_task_hour AS h (identity, resource, hour, task_id, calls)"
    " SELECT i, r, %s, t, c FROM unnest(%s::text[], %s::text[], %s::uuid[], %s::bigint[]) AS u(i, r, t, c)"
    " ON CONFLICT (identity, resource, hour, task_id) DO UPDATE SET calls = h.calls + EXCLUDED.calls"
)
"""A report's counted requests per budget and task added to the hour (`hub.github_task_hour`), one statement: the hub
maps each session to its task (`TASKS_OF`, by the primary key); a session the hub does not know counts for no task."""


def record_breakdown(connection: Any, items: Sequence[Item], hour: datetime) -> None:
    """The breakdown of a report (ADR-1914 addendum): one read of the tasks of all its sessions, one statement for all
    its calls and one for all its tasks, whatever the number of budgets (ADR-1191); nothing for a report without one."""
    sessions = sorted({session for item in items for session, _count in item.session_calls})
    tasks: dict[str, Any] = {}
    if sessions:
        tasks = {str(sid): task for sid, task in connection.execute(TASKS_OF, (sessions,)).fetchall()}
    calls: dict[tuple[str, str, str, str, str], int] = {}
    per_task: dict[tuple[str, str, Any], int] = {}
    for item in items:
        for kind, endpoint, outcome, count in item.calls:
            key = (item.identity, item.resource, kind, endpoint, outcome)
            calls[key] = calls.get(key, 0) + count
        for session, count in item.session_calls:
            task = tasks.get(session)
            if task is not None:
                found = (item.identity, item.resource, task)
                per_task[found] = per_task.get(found, 0) + count
    if calls:
        keys = sorted(calls)
        columns = [[key[index] for key in keys] for index in range(5)]
        connection.execute(CALL_UPSERT, (hour, *columns, [calls[key] for key in keys]))
    if per_task:
        ordered = sorted(per_task, key=lambda key: (key[0], key[1], str(key[2])))
        found_columns = [[key[index] for key in ordered] for index in range(3)]
        connection.execute(TASK_UPSERT, (hour, *found_columns, [per_task[key] for key in ordered]))


WORD_UPSERT = (
    "INSERT INTO hub.github_budget_word AS w"
    " (device_id, identity, resource, rate_limit, remaining, reset_at, seen_at, received_at)"
    " VALUES (%s, %s, %s, %s, %s, %s, %s, %s)"
    " ON CONFLICT (identity, resource, device_id) DO UPDATE SET"
    " rate_limit = CASE WHEN EXCLUDED.reset_at >= w.reset_at THEN EXCLUDED.rate_limit ELSE w.rate_limit END,"
    " remaining = CASE WHEN EXCLUDED.reset_at > w.reset_at THEN EXCLUDED.remaining"
    " WHEN EXCLUDED.reset_at = w.reset_at THEN LEAST(w.remaining, EXCLUDED.remaining) ELSE w.remaining END,"
    " seen_at = CASE WHEN EXCLUDED.reset_at > w.reset_at THEN EXCLUDED.seen_at"
    " WHEN EXCLUDED.reset_at = w.reset_at THEN GREATEST(w.seen_at, EXCLUDED.seen_at) ELSE w.seen_at END,"
    " reset_at = GREATEST(w.reset_at, EXCLUDED.reset_at),"
    " received_at = EXCLUDED.received_at"
)
"""A device's word on a budget (`hub.github_budget_word`). One device can carry two reporters of the same budget - the
CI controller and its runner's daemon both report the App installation under the runner's device - so a word replaces
the row only as GitHub's own word moves: a word of a later window (a later `reset`) replaces it, within the same window
the lower remaining stays (GitHub's remaining only falls in a window; an older, higher word of the other reporter never
replaces a newer, lower one), and a word of an earlier window changes no figure. `received_at` always moves: the
device is alive."""


def _hour_rows(live: bool) -> str:
    """The rows of one report or pass for the hour, one per identity and resource (`_add`), in one statement (ADR-1191:
    a report names up to `routes.MAX_BUDGETS` budgets); `limit_live` whether their word touches the hour."""
    return (
        "INSERT INTO hub.github_budget_hour AS h (identity, resource, hour, rate_limit, remaining_min,"
        " counted_write, counted_read, counted_background, held_write, held_read, held_background,"
        " longest_write, longest_read, longest_background, limit_live)"
        " SELECT i, r, %s, l, m, cw, cr, cb, hw, hr, hb, lw, lr, lb, " + ("true" if live else "false") + " FROM"
        " unnest(%s::text[], %s::text[], %s::integer[], %s::integer[], %s::bigint[], %s::bigint[], %s::bigint[],"
        " %s::bigint[], %s::bigint[], %s::bigint[], %s::integer[], %s::integer[], %s::integer[])"
        " AS t(i, r, l, m, cw, cr, cb, hw, hr, hb, lw, lr, lb)"
    )


_PEAK = "(NOT h.limit_live OR EXCLUDED.rate_limit - EXCLUDED.remaining_min > h.rate_limit - h.remaining_min)"
"""The incoming word names a higher consumption (limit minus remaining) than the word the hour keeps, or the hour
keeps only an older word's figures."""

HOUR_UPSERT = (
    _hour_rows(True) + " ON CONFLICT (identity, resource, hour) DO UPDATE SET"
    # the limit and remaining of one word, the one that named the highest consumption (`_PEAK`); a limit and
    # remaining only an older word set (`limit_live` false) are replaced, never kept or compared
    " rate_limit = CASE WHEN " + _PEAK + " THEN EXCLUDED.rate_limit ELSE h.rate_limit END,"
    " remaining_min = CASE WHEN " + _PEAK + " THEN EXCLUDED.remaining_min ELSE h.remaining_min END,"
    " limit_live = true,"
    " counted_write = h.counted_write + EXCLUDED.counted_write,"
    " counted_read = h.counted_read + EXCLUDED.counted_read,"
    " counted_background = h.counted_background + EXCLUDED.counted_background,"
    " held_write = h.held_write + EXCLUDED.held_write,"
    " held_read = h.held_read + EXCLUDED.held_read,"
    " held_background = h.held_background + EXCLUDED.held_background,"
    " longest_write = GREATEST(h.longest_write, EXCLUDED.longest_write),"
    " longest_read = GREATEST(h.longest_read, EXCLUDED.longest_read),"
    " longest_background = GREATEST(h.longest_background, EXCLUDED.longest_background)"
)
"""The report added to the hour of its receipt (`hub.github_budget_hour`, migration `20261221151506_github_capacity`):
counts and holds add up as in the minute row, but the limit and remaining are those of one word - among the words
whose window touches the hour, the one that named the highest consumption (`limit - remaining`, `_PEAK`) -, so an
hour's `used` never takes the limit of one window and the remaining of another, whether GitHub raised or lowered the
limit within the hour (`capacity.Hour`); a limit and remaining an older word set (`HOUR_ADD`) are replaced by the first
such word. Only for a word whose window touches the hour (`_add`)."""

HOUR_ADD = (
    _hour_rows(False) + " ON CONFLICT (identity, resource, hour) DO UPDATE SET"
    " counted_write = h.counted_write + EXCLUDED.counted_write,"
    " counted_read = h.counted_read + EXCLUDED.counted_read,"
    " counted_background = h.counted_background + EXCLUDED.counted_background,"
    " held_write = h.held_write + EXCLUDED.held_write,"
    " held_read = h.held_read + EXCLUDED.held_read,"
    " held_background = h.held_background + EXCLUDED.held_background,"
    " longest_write = GREATEST(h.longest_write, EXCLUDED.longest_write),"
    " longest_read = GREATEST(h.longest_read, EXCLUDED.longest_read),"
    " longest_background = GREATEST(h.longest_background, EXCLUDED.longest_background)"
)
"""The counts and holds of a word whose window does not touch the hour (`_add`): they add up, the hour's limit and
remaining stay; a new row takes the old word's limit as both with `limit_live` false, so it names no consumption it
did not see and the first word whose window touches the hour replaces them (`HOUR_UPSERT`)."""


LIMIT_CHANGE = (
    "INSERT INTO hub.github_limit_change (identity, resource, at, rate_limit)"
    " SELECT t.i, t.r, %s::timestamptz, t.l FROM unnest(%s::text[], %s::text[], %s::integer[]) AS t(i, r, l)"
    " WHERE t.l IS DISTINCT FROM (SELECT c.rate_limit FROM hub.github_limit_change c"
    " WHERE c.identity = t.i AND c.resource = t.r ORDER BY c.at DESC LIMIT 1)"
    " ON CONFLICT (identity, resource, at) DO NOTHING"
)
"""The limits GitHub named that differ from the newest one kept (`hub.github_limit_change`, ADR-1914), one statement
for a report or pass: each read backwards through the primary key, one row. Only a word of a window that has not ended
asks (`_add`), so an idle reporter's old word never writes rows that alternate with a live reporter's."""


def touches(reset: float | None, now: datetime) -> bool:
    """A word's window touches the hour of `now`: its reset lies after the hour's start (GitHub's window ends at its
    reset), so its remaining is consumption of this hour. An idle reporter keeps the word of a window that ended long
    ago; that one touches no later hour."""
    hour = now.replace(minute=0, second=0, microsecond=0)
    return reset is not None and reset > hour.timestamp()


def _time(seconds: float) -> datetime:
    return datetime.fromtimestamp(seconds, UTC)


MINUTE_UPSERT = (
    "INSERT INTO hub.github_budget_count (identity, resource, minute, rate_limit, remaining_min,"
    " counted_write, counted_read, counted_background, held_write, held_read, held_background,"
    " longest_write, longest_read, longest_background)"
    " SELECT i, r, %s, l, m, cw, cr, cb, hw, hr, hb, lw, lr, lb FROM unnest(%s::text[], %s::text[], %s::integer[],"
    " %s::integer[], %s::bigint[], %s::bigint[], %s::bigint[], %s::bigint[], %s::bigint[], %s::bigint[],"
    " %s::integer[], %s::integer[], %s::integer[]) AS t(i, r, l, m, cw, cr, cb, hw, hr, hb, lw, lr, lb)"
    " ON CONFLICT (identity, resource, minute) DO UPDATE SET rate_limit = EXCLUDED.rate_limit,"
    " remaining_min = LEAST(hub.github_budget_count.remaining_min, EXCLUDED.remaining_min),"
    " counted_write = hub.github_budget_count.counted_write + EXCLUDED.counted_write,"
    " counted_read = hub.github_budget_count.counted_read + EXCLUDED.counted_read,"
    " counted_background = hub.github_budget_count.counted_background + EXCLUDED.counted_background,"
    " held_write = hub.github_budget_count.held_write + EXCLUDED.held_write,"
    " held_read = hub.github_budget_count.held_read + EXCLUDED.held_read,"
    " held_background = hub.github_budget_count.held_background + EXCLUDED.held_background,"
    " longest_write = GREATEST(hub.github_budget_count.longest_write, EXCLUDED.longest_write),"
    " longest_read = GREATEST(hub.github_budget_count.longest_read, EXCLUDED.longest_read),"
    " longest_background = GREATEST(hub.github_budget_count.longest_background, EXCLUDED.longest_background)"
)
"""The counts, holds and longest holds added to the minute (`hub.github_budget_count`), the lowest remaining wins."""


@dataclass(frozen=True)
class _Word:
    """One budget of a report or pass for `_add`: GitHub's word `(limit, remaining)` of the window ending at `reset`,
    and the counted, held and longest figures per lane; `limit_word` whether it may name a change of the limit."""

    identity: str
    resource: str
    limit: int
    remaining: int
    reset: float | None
    figures: tuple[int, ...]
    limit_word: bool = True


def _figures(lanes: tuple[Mapping[str, int], Mapping[str, int], Mapping[str, int]]) -> tuple[int, ...]:
    counted, held, longest = lanes
    return (
        *(int(counted.get(lane, 0)) for lane in LANES),
        *(int(held.get(lane, 0)) for lane in LANES),
        *(int(longest.get(lane, 0)) for lane in LANES),
    )


def _merged(first: tuple[int, ...], second: tuple[int, ...]) -> tuple[int, ...]:
    """Two words' figures of one budget in one report, as the upserts add them: counts and holds add up, the longer
    hold wins."""
    return (*(a + b for a, b in zip(first[:6], second[:6], strict=True)), *map(max, first[6:], second[6:]))


def _hour_columns(hour: datetime, rows: Mapping[tuple[str, str], tuple[int, int, tuple[int, ...]]]) -> tuple[Any, ...]:
    keys = sorted(rows)
    return (
        hour,
        [key[0] for key in keys],
        [key[1] for key in keys],
        [rows[key][0] for key in keys],
        [rows[key][1] for key in keys],
        *([rows[key][2][index] for key in keys] for index in range(9)),
    )


def _add(
    connection: Any, words: Sequence[_Word], now: datetime, *, minute_row: bool = True, hour_row: bool = True
) -> None:
    """The minutes (unless `minute_row` is False), the hour and the changes of the limit (unless `hour_row` is False)
    of the budgets of one report or pass (module docstring), one statement each for all budgets (ADR-1191), a budget
    named twice merged first as the upserts would add it up one after the other:

    - a word whose window touches the hour (`touches`) goes into the hour with its counts (`HOUR_UPSERT`), the hour
      keeping the limit and remaining of the one word with the highest consumption;
    - an older word adds only its counts and holds (`HOUR_ADD`, after the live words, so it never sets an hour's
      limit), and nothing at all without any - an idle reporter's word of an ended window never reads as consumption
      of a later hour;
    - a change of the limit only from a word whose window has not ended, and only where `limit_word` (the hub's meter:
      only from a reading of GitHub, never from a hold alone); the first such word of a budget, as `at` is the same.
    """
    minute = now.replace(second=0, microsecond=0)
    hour = minute.replace(minute=0)
    minutes: dict[tuple[str, str], tuple[int, int, tuple[int, ...]]] = {}
    live: dict[tuple[str, str], tuple[int, int, tuple[int, ...]]] = {}
    old: dict[tuple[str, str], tuple[int, int, tuple[int, ...]]] = {}
    limits: dict[tuple[str, str], int] = {}
    for word in words:
        name = (word.identity, word.resource)
        found = minutes.get(name)  # as `MINUTE_UPSERT` one after the other: the last limit, the lowest remaining
        minutes[name] = (
            (word.limit, word.remaining, word.figures)
            if found is None
            else (word.limit, min(found[1], word.remaining), _merged(found[2], word.figures))
        )
        if touches(word.reset, now):
            found = live.get(name)
            if found is None:
                live[name] = (word.limit, word.remaining, word.figures)
            else:  # as `HOUR_UPSERT`: the limit and remaining of the one word with the higher consumption
                peak = word.limit - word.remaining > found[0] - found[1]
                kept = (word.limit, word.remaining) if peak else (found[0], found[1])
                live[name] = (*kept, _merged(found[2], word.figures))
        elif any(word.figures[:6]):
            found = old.get(name)
            figures = word.figures if found is None else _merged(found[2], word.figures)
            old[name] = (word.limit, word.limit, figures) if found is None else (found[0], found[1], figures)
        if word.limit_word and word.reset is not None and word.reset > now.timestamp():
            limits.setdefault(name, word.limit)
    if minute_row and minutes:
        connection.execute(MINUTE_UPSERT, _hour_columns(minute, minutes))
    if not hour_row:
        return
    if live:
        connection.execute(HOUR_UPSERT, _hour_columns(hour, live))
    if old:
        connection.execute(HOUR_ADD, _hour_columns(hour, old))
    if limits:
        keys = sorted(limits)
        connection.execute(
            LIMIT_CHANGE, (now, [key[0] for key in keys], [key[1] for key in keys], [limits[key] for key in keys])
        )


WINDOW_UPSERT = (
    "INSERT INTO hub.github_budget_window AS w (identity, resource, reset_at, sessions)"
    " SELECT i, r, t, s::uuid[] FROM unnest(%s::text[], %s::text[], %s::timestamptz[], %s::text[]) AS u(i, r, t, s)"
    " ON CONFLICT (identity, resource, reset_at) DO UPDATE SET sessions = ARRAY(SELECT DISTINCT s"
    " FROM unnest(w.sessions || EXCLUDED.sessions) AS s ORDER BY s)"
    # nothing new: no rewrite of the row (a report repeats the window's sessions every 10 s, ADR-1191)
    " WHERE NOT w.sessions @> EXCLUDED.sessions"
)
"""The sessions of a report added to each budget's window (`hub.github_budget_window`), one statement for all budgets
of the report (ADR-1191): one row per window, its sessions sorted and without duplicates as an array literal (each
session matches the contract's UUID pattern), so the database neither groups nor sorts them."""


REPORT_INSERT = "INSERT INTO hub.github_budget_report (device_id, received_at, budgets) VALUES (%s, %s, %s)"
"""A report kept for the fold (`hub.github_budget_report`, ADR-1914 section 2b): one row, never deleted (E-66)."""
FOLD_ROWS = (
    "SELECT id, device_id, received_at, budgets FROM hub.github_budget_report WHERE folded_at IS NULL"
    " ORDER BY id LIMIT %s FOR UPDATE SKIP LOCKED"
)
"""The oldest reports not folded yet, through the partial index on them; a second pass skips the rows one holds."""
FOLDED = "UPDATE hub.github_budget_report SET folded_at = %s WHERE id = ANY(%s::bigint[])"
FOLD_REPORTS = 32
"""The reports one pass of `fold` reads at most."""
FOLD_WEIGHT = 1000
"""The work one pass of `fold` takes at most, counted as budgets, held lanes, labels and session counts (`_weight`):
a report at the contract's maximum weighs 856 (64 budgets, 192 held lanes, 400 labels, 200 session counts), so a pass
folds at least one report and stays within 100 ms (ADR-1191, hub-call-inventory.md M65)."""


def _kept(item: Item) -> list[Any]:
    """The form of one budget in `hub.github_budget_report.budgets` (`_item` reads it back)."""
    return [
        item.identity,
        item.resource,
        item.limit,
        item.remaining,
        item.reset,
        item.seen,
        [int(lanes.get(lane, 0)) for lanes in (item.counted, item.held, item.longest) for lane in LANES],
        [list(call) for call in item.calls],
        [list(call) for call in item.session_calls],
    ]


def _item(kept: Sequence[Any]) -> Item:
    identity, resource, limit, remaining, reset, seen, figures, calls, session_calls = kept
    lanes = [dict(zip(LANES, figures[index : index + 3], strict=True)) for index in (0, 3, 6)]
    return Item(
        identity=identity,
        resource=resource,
        limit=limit,
        remaining=remaining,
        reset=reset,
        seen=seen,
        counted=lanes[0],
        held=lanes[1],
        longest=lanes[2],
        calls=tuple((str(k), str(e), str(o), int(c)) for k, e, o, c in calls),
        session_calls=tuple((str(s), int(c)) for s, c in session_calls),
    )


def _weight(items: Sequence[Item]) -> int:
    return sum(
        1 + sum(1 for value in item.held.values() if value > 0) + len(item.calls) + len(item.session_calls)
        for item in items
    )


def record(connection: Any, device: UUID, items: Sequence[Item], now: datetime) -> None:
    """Store one report of `device` (module docstring): in the request only what the executors' view needs and what
    ADR-1051 wrote before - each budget's word, the minutes and the windows' sessions, the latter two one statement
    each for all budgets - and the report itself in one row of `hub.github_budget_report` (`REPORT_INSERT`). The hours,
    the changes of the limit, the breakdown and the defects of its holds are written by the job
    `github_budgets.fold` (`fold`, ADR-1914 section 2b), out of the request (ADR-1191: a report at the contract's
    maximum that wrote them itself took up to 151 ms on a 1-core work VM)."""
    words: list[_Word] = []
    windows: dict[tuple[str, str, datetime], set[str]] = {}
    for item in items:
        reset, seen = _time(item.reset), _time(min(item.seen, now.timestamp()))
        word = (device, item.identity, item.resource, item.limit, item.remaining, reset, seen, now)
        connection.execute(WORD_UPSERT, word)
        figures = _figures((item.counted, item.held, item.longest))
        words.append(_Word(item.identity, item.resource, item.limit, item.remaining, float(item.reset), figures))
        if item.sessions:
            windows.setdefault((item.identity, item.resource, reset), set()).update(item.sessions)
    if windows:
        keys = sorted(windows)
        literals = ["{" + ",".join(sorted(windows[key])) + "}" for key in keys]
        connection.execute(WINDOW_UPSERT, (*([key[index] for key in keys] for index in range(3)), literals))
    _add(connection, words, now, hour_row=False)
    if items:
        connection.execute(REPORT_INSERT, (device, now, Jsonb([_kept(item) for item in items])))


def fold(connection: Any, now: datetime) -> int:
    """One pass of the job `github_budgets.fold` (ADR-1914 section 2b): the oldest reports not folded yet, at most
    `FOLD_REPORTS` and `FOLD_WEIGHT` (always at least one), each folded as of its receipt - its words and counts into
    the hour and the changes of the limit (`_add`), its holds into the defect signal (`defects.budget_holds`: counter
    and audit rows, actor the reporting device) and its breakdown into the hour (`record_breakdown`) -, then marked
    folded (`folded_at`, never deleted, E-66); the reports it folded."""
    taken: list[int] = []
    weight = 0
    for report, device, received, budgets in connection.execute(FOLD_ROWS, (FOLD_REPORTS,)).fetchall():
        items = [_item(kept) for kept in budgets]
        weight += _weight(items)
        if taken and weight > FOLD_WEIGHT:
            break
        words = [
            _Word(
                item.identity,
                item.resource,
                item.limit,
                item.remaining,
                float(item.reset),
                _figures((item.counted, item.held, item.longest)),
            )
            for item in items
        ]
        held = [
            found for item in items for found in defects.held_of(item.identity, item.resource, item.held, item.longest)
        ]
        _add(connection, words, received, minute_row=False)
        defects.budget_holds(connection, device, held, received)
        record_breakdown(connection, items, received.replace(minute=0, second=0, microsecond=0))
        taken.append(int(report))
    if taken:
        connection.execute(FOLDED, (now, taken))
    return len(taken)


def record_hub(connection: Any, taken: Sequence[hub_meter.Taken], now: datetime) -> None:
    """Store one pass of the hub's own meter (`hub_meter`, ADR-1914 section 2a): every identity and resource with a
    word of GitHub goes into the hour and the changes of the limit as a report does (`_add`: the word only while its
    window touches the hour, a change of the limit only from a reading of this pass); every hold is a defect
    (`defects.hub_holds`), also one of a client that has no word of GitHub yet (it then has no hour row to add to).
    Never into the minute rows (`hub.github_budget_count`) or a device's word: those make the executors' view - the
    rates, floors and holds `views` hands to the executors, the budget gauges and `GET /v1/platform/github-budgets` -,
    and the hub's own requests must not raise the floors of the executors' lanes (ADR-1051 section 3). The capacity
    view measures every consumer anyway through GitHub's remaining."""
    held: list[defects.Held] = []
    words: list[_Word] = []
    for item in taken:
        if item.limit is not None and item.remaining is not None:
            figures = _figures((item.counted, item.held, item.longest))
            reset = None if item.reset is None else float(item.reset)
            words.append(_Word(item.identity, item.resource, item.limit, item.remaining, reset, figures, item.read))
        held.extend(defects.held_of(item.identity, item.resource, item.held, item.longest))
    _add(connection, words, now, minute_row=False)
    defects.hub_holds(connection, held, now)


def record_apps(connection: Any, device: UUID, apps: Sequence[tuple[str, tuple[str, ...]]], now: datetime) -> None:
    """The device's newest word on the events of each App (`hub.github_app_word`, the device's row replaced)."""
    for slug, events in apps:
        connection.execute(
            "INSERT INTO hub.github_app_word (device_id, slug, events, received_at) VALUES (%s, %s, %s, %s)"
            " ON CONFLICT (slug, device_id) DO UPDATE SET events = EXCLUDED.events, received_at = EXCLUDED.received_at",
            (device, slug, sorted(set(events)), now),
        )


ACTIVE_HOOKS = "SELECT owner FROM hub.github_hook WHERE retired_at IS NULL OR retired_at > %s"


def record_owners(connection: Any, device: UUID, owners: Sequence[tuple[str, int]], now: datetime) -> None:
    """The device's newest word on the open pull requests of each owner that has an active hook
    (`hub.github_owner_word`); an owner without one is not kept - the hub keeps no other owner's name."""
    hooked = {str(row[0]) for row in connection.execute(ACTIVE_HOOKS, (now,)).fetchall()}
    for owner, count in owners:
        if owner not in hooked:
            continue
        connection.execute(
            "INSERT INTO hub.github_owner_word (device_id, owner, open_changes, received_at) VALUES (%s, %s, %s, %s)"
            " ON CONFLICT (owner, device_id) DO UPDATE SET open_changes = EXCLUDED.open_changes,"
            " received_at = EXCLUDED.received_at",
            (device, owner, count, now),
        )


def apps(connection: Any, now: datetime, slugs: Iterable[str] | None = None) -> list[tuple[str, list[str]]]:
    """`(slug, missing events)` of every App an executor named within `view.APP_FRESH_S` (its newest word;
    `view.missing_events`), ordered by slug; only `slugs` when named."""
    rows = connection.execute(
        "SELECT DISTINCT ON (slug) slug, events FROM hub.github_app_word WHERE received_at >= %s"
        " ORDER BY slug, received_at DESC",
        (now - timedelta(seconds=view.APP_FRESH_S),),
    ).fetchall()
    wanted = None if slugs is None else set(slugs)
    return [(str(slug), view.missing_events(events)) for slug, events in rows if wanted is None or str(slug) in wanted]


def owners(connection: Any, now: datetime, names: Iterable[str] | None = None) -> list[tuple[str, int, int]]:
    """`(owner, open pull requests, seconds since its hooks' last delivery)` of every owner with an active hook and open
    pull requests an executor named within `view.FRESH_S` (the most any executor named), ordered by owner; the seconds
    count from the newest of each active hook's last delivery (its creation while it has none), read through the index
    of the deliveries per hook, one row each. Only `names` when named."""
    rows = connection.execute(
        "SELECT w.owner, max(w.open_changes),"
        " (SELECT max(coalesce(last.received_at, h.created_at)) FROM hub.github_hook h"
        "  LEFT JOIN LATERAL (SELECT d.received_at FROM hub.github_delivery d WHERE d.hook_id = h.id"
        "   ORDER BY d.seq DESC LIMIT 1) last ON true"
        "  WHERE h.owner = w.owner AND (h.retired_at IS NULL OR h.retired_at > %s))"
        " FROM hub.github_owner_word w WHERE w.received_at >= %s GROUP BY w.owner ORDER BY w.owner",
        (now, now - timedelta(seconds=view.FRESH_S)),
    ).fetchall()
    wanted = None if names is None else set(names)
    found: list[tuple[str, int, int]] = []
    for owner, count, last in rows:
        if last is None or int(count) <= 0 or (wanted is not None and str(owner) not in wanted):
            continue
        found.append((str(owner), int(count), max(int((now - last).total_seconds()), 0)))
    return found


def _words(connection: Any, names: Iterable[tuple[str, str]] | None, since: datetime) -> list[tuple[Any, ...]]:
    rows = connection.execute(
        "SELECT identity, resource, device_id, received_at, rate_limit, remaining, reset_at"
        " FROM hub.github_budget_word WHERE received_at >= %s ORDER BY identity, resource, device_id",
        (since,),
    ).fetchall()
    wanted = None if names is None else set(names)
    return [row for row in rows if wanted is None or (row[0], row[1]) in wanted]


def views(connection: Any, now: datetime, names: Iterable[tuple[str, str]] | None = None) -> list[view.View]:
    """The merged views (module docstring) of the identities and resources `names` (every one with a fresh word when
    None), ordered by identity and resource."""
    fresh = now - timedelta(seconds=view.FRESH_S)
    words: dict[tuple[str, str], list[view.Word]] = {}
    for identity, resource, device, received, limit, remaining, reset in _words(connection, names, fresh):
        words.setdefault((identity, resource), []).append(
            view.Word(str(device), received.timestamp(), int(limit), int(remaining), reset.timestamp())
        )
    found: list[view.View] = []
    since = now - timedelta(seconds=max(view.RATE_S, view.HELD_S))
    wall = now.timestamp()
    for (identity, resource), listed in sorted(words.items()):
        rows = connection.execute(
            "SELECT minute, counted_write, counted_read, counted_background, held_write, held_read, held_background,"
            " longest_write, longest_read, longest_background FROM hub.github_budget_count"
            " WHERE identity = %s AND resource = %s AND minute >= %s ORDER BY minute",
            (identity, resource, since),
        ).fetchall()
        counts = [
            view.Count(
                row[0].timestamp(),
                dict(zip(LANES, (int(value) for value in row[1:4]), strict=True)),
                dict(zip(LANES, (int(value) for value in row[4:7]), strict=True)),
                dict(zip(LANES, (float(value) for value in row[7:10]), strict=True)),
            )
            for row in rows
        ]
        reset = min((item.reset for item in listed if item.reset > wall), default=None)
        sessions = 0
        if reset is not None:
            row = connection.execute(
                "SELECT cardinality(sessions) FROM hub.github_budget_window"
                " WHERE identity = %s AND resource = %s AND reset_at = %s",
                (identity, resource, _time(reset)),
            ).fetchone()
            sessions = 0 if row is None else int(row[0])
        merged = view.merge(identity, resource, listed, counts, sessions=sessions, now=wall)
        if merged is not None:
            found.append(merged)
    return found
