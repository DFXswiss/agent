"""The reported GitHub budgets in the hub database (ADR-1051 section 2; migration `20261212160512_github_budgets`).

- `record`: one report of a device - its newest word on each budget (`hub.github_budget_word`, the device's row
  replaced as GitHub's word moves, `WORD_UPSERT`), the counts, holds and longest holds of each lane added to the
  minute of the receipt together with the lowest remaining of the minute (`hub.github_budget_count`, an update only
  adds), the same added to the hour of the receipt (`hub.github_budget_hour`, `HOUR_UPSERT`, for the capacity view of
  ADR-1914), and its sessions added to the window's (`hub.github_budget_window`, an update only adds). Every hold the
  report names is a defect (`defects.budget_holds`: the counter and an audit row, in every lane).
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


HOUR_UPSERT = (
    "INSERT INTO hub.github_budget_hour AS h (identity, resource, hour, rate_limit, remaining_min,"
    " counted_write, counted_read, counted_background, held_write, held_read, held_background,"
    " longest_write, longest_read, longest_background)"
    " VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)"
    " ON CONFLICT (identity, resource, hour) DO UPDATE SET rate_limit = GREATEST(h.rate_limit, EXCLUDED.rate_limit),"
    " remaining_min = LEAST(h.remaining_min, EXCLUDED.remaining_min),"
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
as the minute row, but the higher limit of the hour wins, so the capacity view measures against the largest budget
GitHub named in it (`capacity`). Only for a word whose window touches the hour (`_add`)."""

HOUR_ADD = (
    "INSERT INTO hub.github_budget_hour AS h (identity, resource, hour, rate_limit, remaining_min,"
    " counted_write, counted_read, counted_background, held_write, held_read, held_background,"
    " longest_write, longest_read, longest_background)"
    " VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)"
    " ON CONFLICT (identity, resource, hour) DO UPDATE SET"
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
remaining stay; a new row takes the old word's limit as both, so it names no consumption it did not see."""


LIMIT_CHANGE = (
    "INSERT INTO hub.github_limit_change (identity, resource, at, rate_limit)"
    " SELECT %s::text, %s::text, %s::timestamptz, %s::integer"
    " WHERE %s::integer IS DISTINCT FROM (SELECT c.rate_limit FROM hub.github_limit_change c"
    " WHERE c.identity = %s AND c.resource = %s ORDER BY c.at DESC LIMIT 1)"
    " ON CONFLICT (identity, resource, at) DO NOTHING"
)
"""A limit GitHub named that differs from the newest one kept (`hub.github_limit_change`, ADR-1914): read backwards
through the primary key, one row. Only a word of a window that has not ended asks (`_add`), so an idle reporter's old
word never writes rows that alternate with a live reporter's."""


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
    " VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)"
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


def _add(
    connection: Any,
    name: tuple[str, str],
    word: tuple[int, int],
    lanes: tuple[Mapping[str, int], Mapping[str, int], Mapping[str, int]],
    now: datetime,
    *,
    reset: float | None,
    minute_row: bool = True,
    limit_word: bool = True,
) -> None:
    """The minute (unless `minute_row` is False), the hour and a change of the limit of one budget
    `(identity, resource)` with GitHub's word `(limit, remaining)` of the window ending at `reset` (module docstring),
    a statement each by key:

    - a word whose window touches the hour (`touches`) goes into the hour with its counts (`HOUR_UPSERT`);
    - an older word adds only its counts and holds (`HOUR_ADD`), and nothing at all without any - an idle reporter's
      word of an ended window never reads as consumption of a later hour;
    - a change of the limit only from a word whose window has not ended, and only where `limit_word` (the hub's meter:
      only from a reading of GitHub, never from a hold alone).
    """
    (identity, resource), (limit, remaining) = name, word
    minute = now.replace(second=0, microsecond=0)
    counted, held, longest = lanes
    figures = (
        *(int(counted.get(lane, 0)) for lane in LANES),
        *(int(held.get(lane, 0)) for lane in LANES),
        *(int(longest.get(lane, 0)) for lane in LANES),
    )
    if minute_row:
        connection.execute(MINUTE_UPSERT, (identity, resource, minute, limit, remaining, *figures))
    hour = minute.replace(minute=0)
    if touches(reset, now):
        connection.execute(HOUR_UPSERT, (identity, resource, hour, limit, remaining, *figures))
    elif any(figures[:6]):
        connection.execute(HOUR_ADD, (identity, resource, hour, limit, limit, *figures))
    if limit_word and reset is not None and reset > now.timestamp():
        connection.execute(LIMIT_CHANGE, (identity, resource, now, limit, limit, identity, resource))


def record(connection: Any, device: UUID, items: Sequence[Item], now: datetime) -> None:
    """Store one report of `device` (module docstring)."""
    hour = now.replace(minute=0, second=0, microsecond=0)
    held: list[defects.Held] = []
    for item in items:
        reset, seen = _time(item.reset), _time(min(item.seen, now.timestamp()))
        word = (device, item.identity, item.resource, item.limit, item.remaining, reset, seen, now)
        connection.execute(WORD_UPSERT, word)
        lanes = (item.counted, item.held, item.longest)
        name, figures = (item.identity, item.resource), (item.limit, item.remaining)
        _add(connection, name, figures, lanes, now, reset=float(item.reset))
        held.extend(defects.held_of(item.identity, item.resource, item.held, item.longest))
        if item.sessions:
            connection.execute(
                "INSERT INTO hub.github_budget_window (identity, resource, reset_at, sessions)"
                " VALUES (%s, %s, %s, %s::uuid[])"
                " ON CONFLICT (identity, resource, reset_at) DO UPDATE SET sessions = ARRAY(SELECT DISTINCT s"
                " FROM unnest(hub.github_budget_window.sessions || EXCLUDED.sessions) AS s ORDER BY s)"
                # nothing new: no rewrite of the row (a report repeats the window's sessions every 10 s, ADR-1191)
                " WHERE NOT hub.github_budget_window.sessions @> EXCLUDED.sessions",
                (item.identity, item.resource, reset, sorted(set(item.sessions))),
            )
    defects.budget_holds(connection, device, held, now)
    record_breakdown(connection, items, hour)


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
    for item in taken:
        if item.limit is not None and item.remaining is not None:
            lanes = (item.counted, item.held, item.longest)
            name, word = (item.identity, item.resource), (item.limit, item.remaining)
            reset = None if item.reset is None else float(item.reset)
            _add(connection, name, word, lanes, now, reset=reset, minute_row=False, limit_word=item.read)
        held.extend(defects.held_of(item.identity, item.resource, item.held, item.longest))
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
