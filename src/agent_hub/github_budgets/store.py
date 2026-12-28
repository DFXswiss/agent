"""The reported GitHub budgets in the hub database (ADR-1051 section 2; migration `20261212160512_github_budgets`).

- `record`: one report of a device, in its request - its newest word on each budget (`hub.github_budget_word`, the
  device's row replaced as GitHub's word moves, `WORD_UPSERT`), the counts, holds and longest holds of each lane added
  to the minute of the receipt together with the limit and remaining of the minute's word with the most used (the
  lowest remaining while the limit stays; `hub.github_budget_count`, an update only adds), its sessions added to the
  window's (`hub.github_budget_window`, an update only adds), and the report itself in one row of
  `hub.github_budget_report` for the fold.
- `fold`: one pass of the job `github_budgets.fold` (ADR-1914 section 2b), out of every request: the reports not
  folded yet, each as of its receipt, into the hour (`hub.github_budget_hour`, `HOUR_UPSERT`, for the capacity view of
  ADR-1914), the changes of the limit, the breakdown and the defects of its holds (`defects.budget_holds`: the counter
  and an audit row, in every lane), then deleted in the same transaction (the owner's exception to E-66 of 2026-12-22,
  ADR-1914 gap G6).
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
from dataclasses import dataclass, field, replace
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
    lowest: float | None = None
    """In a kept report the share left of the budget's own word, when it is lower than the share of the word kept in
    its place (`_merged_word`)."""


_WORD_MORE_USED = (
    "(EXCLUDED.rate_limit - EXCLUDED.remaining > w.rate_limit - w.remaining"
    " OR (EXCLUDED.rate_limit - EXCLUDED.remaining = w.rate_limit - w.remaining AND EXCLUDED.seen_at >= w.seen_at))"
)
"""The new word shows more used than the row, or as much and is not older (`view.limit_and_remaining`)."""
_MINUTE_MORE_USED = (
    "(EXCLUDED.rate_limit - EXCLUDED.remaining_min"
    " > hub.github_budget_count.rate_limit - hub.github_budget_count.remaining_min"
    " OR (EXCLUDED.rate_limit - EXCLUDED.remaining_min"
    " = hub.github_budget_count.rate_limit - hub.github_budget_count.remaining_min"
    " AND EXCLUDED.rate_limit >= hub.github_budget_count.rate_limit))"
)
"""The minute's new word shows more used than its row, or as much with no lower limit: the row keeps no time of the
word, so of equally used words the higher limit wins (the first word after a raise shows the used of the last one
before it)."""


CALL_UPSERT = (
    "INSERT INTO hub.github_call_hour AS h (identity, resource, hour, kind, endpoint, outcome, calls)"
    " SELECT i, r, t, k, e, o, c FROM unnest(%s::text[], %s::text[], %s::timestamptz[], %s::text[], %s::text[],"
    " %s::text[], %s::bigint[]) AS u(i, r, t, k, e, o, c)"
    " ON CONFLICT (identity, resource, hour, kind, endpoint, outcome) DO UPDATE SET calls = h.calls + EXCLUDED.calls"
)
"""A pass's requests by budget, hour, type, endpoint and outcome added to the hours (`hub.github_call_hour`): one
statement for the whole pass, its keys made unique and sorted first (`_Pass.write`)."""
TASKS_OF = "SELECT id::text, task_id FROM hub.session WHERE id = ANY(%s::uuid[])"
TASK_UPSERT = (
    "INSERT INTO hub.github_task_hour AS h (identity, resource, hour, task_id, calls)"
    " SELECT i, r, h, t, c FROM unnest(%s::text[], %s::text[], %s::timestamptz[], %s::uuid[], %s::bigint[])"
    " AS u(i, r, h, t, c)"
    " ON CONFLICT (identity, resource, hour, task_id) DO UPDATE SET calls = h.calls + EXCLUDED.calls"
)
"""A pass's counted requests per budget, hour and task added to the hours (`hub.github_task_hour`), one statement: the
hub maps each session to its task (`TASKS_OF`, by the primary key); a session the hub does not know counts for no
task."""


WORD_UPSERT = (
    "INSERT INTO hub.github_budget_word AS w"
    " (device_id, identity, resource, rate_limit, remaining, reset_at, seen_at, received_at)"
    " SELECT %s, i, r, l, m, t, s, %s FROM unnest(%s::text[], %s::text[], %s::integer[], %s::integer[],"
    " %s::timestamptz[], %s::timestamptz[]) AS u(i, r, l, m, t, s)"
    " ON CONFLICT (identity, resource, device_id) DO UPDATE SET"
    " rate_limit = CASE WHEN EXCLUDED.reset_at > w.reset_at THEN EXCLUDED.rate_limit"
    f" WHEN EXCLUDED.reset_at = w.reset_at AND {_WORD_MORE_USED}"
    " THEN EXCLUDED.rate_limit ELSE w.rate_limit END,"
    " remaining = CASE WHEN EXCLUDED.reset_at > w.reset_at THEN EXCLUDED.remaining"
    f" WHEN EXCLUDED.reset_at = w.reset_at AND {_WORD_MORE_USED}"
    " THEN EXCLUDED.remaining ELSE w.remaining END,"
    " seen_at = CASE WHEN EXCLUDED.reset_at > w.reset_at THEN EXCLUDED.seen_at"
    " WHEN EXCLUDED.reset_at = w.reset_at THEN GREATEST(w.seen_at, EXCLUDED.seen_at) ELSE w.seen_at END,"
    " reset_at = GREATEST(w.reset_at, EXCLUDED.reset_at),"
    " received_at = EXCLUDED.received_at"
)
"""A device's words on its budgets (`hub.github_budget_word`), one statement for a report whose budgets are all named
once (`_words_kept`, ADR-1191: one per budget before, a dozen round trips of a report of production). One device can
carry two reporters of the same budget - the CI controller and its runner's daemon both report the App installation
under the runner's device - so a word replaces the row only as GitHub's own word moves: a word of a later window (a
later `reset`) replaces it, within the same window the limit and remaining of the word with the most used stay together
(`view.limit_and_remaining`: what was used only grows in a window, also when an App installation's limit changes, so an
older word of the other reporter never replaces a newer one; of equally used words the one GitHub gave later, since a
304 counts nothing and the first word after a raise shows the used of the last one before it; while the limit stays this
is the lower remaining, and the new limit is never paired with the old limit's remaining), and a word of an earlier
window changes no figure.
`received_at` always moves: the device is alive. GitHub keeps two overlapping windows of one budget (observed, not
documented by GitHub), both count the same calls, and the one that binds is the one with the most used: the row keeps
the later window, and the hour takes a word of the earlier window while it is live and shows more used from the kept
report (`_merged_word`)."""


_PEAK = (
    "(EXCLUDED.limit_live AND (NOT h.limit_live"
    " OR EXCLUDED.rate_limit - EXCLUDED.remaining_min > h.rate_limit - h.remaining_min))"
)
"""The incoming row carries a word whose window touches the hour (`limit_live`) and that word names a higher
consumption (limit minus remaining) than the word the hour keeps, or the hour keeps only an older word's figures."""

_SHARE_LEFT = "GREATEST(LEAST(h.remaining_min::float8 / h.rate_limit, 1), 0)"
"""The share left that the word of an hour's row names (`_share_left`)."""

HOUR_UPSERT = (
    "INSERT INTO hub.github_budget_hour AS h (identity, resource, hour, rate_limit, remaining_min,"
    " counted_write, counted_read, counted_background, held_write, held_read, held_background,"
    " longest_write, longest_read, longest_background, limit_live, share_min, hub_share_min)"
    " SELECT i, r, t, l, m, cw, cr, cb, hw, hr, hb, lw, lr, lb, v, s, o FROM"
    " unnest(%s::text[], %s::text[], %s::timestamptz[], %s::integer[], %s::integer[], %s::bigint[], %s::bigint[],"
    " %s::bigint[], %s::bigint[], %s::bigint[], %s::bigint[], %s::integer[], %s::integer[], %s::integer[],"
    " %s::boolean[], %s::float8[], %s::float8[])"
    " AS u(i, r, t, l, m, cw, cr, cb, hw, hr, hb, lw, lr, lb, v, s, o)"
    " ON CONFLICT (identity, resource, hour) DO UPDATE SET"
    # the limit and remaining of one word, the one that named the highest consumption (`_PEAK`); a limit and
    # remaining only an older word set (`limit_live` false) are replaced, never kept or compared; a row of an older
    # word (`limit_live` false in EXCLUDED) adds only its counts and holds
    " rate_limit = CASE WHEN " + _PEAK + " THEN EXCLUDED.rate_limit ELSE h.rate_limit END,"
    " remaining_min = CASE WHEN " + _PEAK + " THEN EXCLUDED.remaining_min ELSE h.remaining_min END,"
    " limit_live = h.limit_live OR EXCLUDED.limit_live,"
    # LEAST passes over NULL: a row from before the column counts with the word it kept
    " share_min = LEAST(h.share_min, CASE WHEN h.limit_live THEN " + _SHARE_LEFT + " END, EXCLUDED.share_min),"
    " hub_share_min = LEAST(h.hub_share_min, EXCLUDED.hub_share_min),"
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
"""A pass's words added to the hours of their receipt (`hub.github_budget_hour`, migration
`20261221151506_github_capacity`), one statement with one row per identity, resource and hour, the keys sorted:
counts and holds add up as in the minute row, but the limit and remaining are those of one word - among the words
whose window touches the hour (`limit_live` true), the one that named the highest consumption (`limit - remaining`,
`_PEAK`) -, so an hour's `used` never takes the limit of one window and the remaining of another, whether GitHub raised
or lowered the limit within the hour (`capacity.Hour`). A row of an older word only (`limit_live` false) adds its
counts and holds; as a new row it takes the old word's limit as both limit and remaining, so it names no consumption
it did not see, and the first word whose window touches the hour replaces them. `share_min` is the lowest share left of
every word whose window touches the hour (migration `20261227150750_github_quota_shares`): when the limit rises within
the hour, the word with the highest consumption can have requests left although an earlier one had none.
`hub_share_min` is the same of the words of the hub's own clients alone whose window had not ended when they came (same
migration): the hub writes no minutes, so only this tells its hour from one an idle executor's word touches."""


HELD_UPSERT = (
    "INSERT INTO hub.github_held_total AS t (resource, seconds, start, held)"
    " SELECT r, 60, m, h FROM unnest(%s::text[], %s::timestamptz[], %s::bigint[]) AS u(r, m, h)"
    " ON CONFLICT (resource, seconds, start) DO UPDATE SET held = t.held + EXCLUDED.held"
)
"""The held requests of a pass's reports added to the minutes of their receipt, all identities together
(`hub.github_held_total`, migration `20261227150750_github_quota_shares`), in the transaction that adds them to the
hours, whose totals the trigger `github_budget_hour_kept` keeps. The fold writes them and not the report's request, so
the requests of two devices never wait for one row."""


LIMIT_CHANGE = (
    "INSERT INTO hub.github_limit_change (identity, resource, at, rate_limit)"
    " SELECT t.i, t.r, t.a, t.l FROM unnest(%s::text[], %s::text[], %s::timestamptz[], %s::integer[], %s::boolean[])"
    " AS t(i, r, a, l, f)"
    " WHERE NOT t.f OR t.l IS DISTINCT FROM (SELECT c.rate_limit FROM hub.github_limit_change c"
    " WHERE c.identity = t.i AND c.resource = t.r ORDER BY c.at DESC LIMIT 1)"
    " ON CONFLICT (identity, resource, at) DO NOTHING"
)
"""The limits GitHub named that differ from the one before (`hub.github_limit_change`, ADR-1914), one statement for a
pass, its keys sorted: the first change of a budget in the pass (`f`) is compared with the newest kept row, read
backwards through the primary key, the later ones of the same pass were compared with the one before them already
(`_Pass.write`). Only a word of a window that has not ended counts (`_Pass.words`), so an idle reporter's old word
never writes rows that alternate with a live reporter's."""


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
    " longest_write, longest_read, longest_background, limit_live, share_min)"
    " SELECT i, r, %s, l, m, cw, cr, cb, hw, hr, hb, lw, lr, lb, s IS NOT NULL, s FROM"
    " unnest(%s::text[], %s::text[], %s::integer[],"
    " %s::integer[], %s::bigint[], %s::bigint[], %s::bigint[], %s::bigint[], %s::bigint[], %s::bigint[],"
    " %s::integer[], %s::integer[], %s::integer[], %s::float8[])"
    " AS t(i, r, l, m, cw, cr, cb, hw, hr, hb, lw, lr, lb, s)"
    " ON CONFLICT (identity, resource, minute) DO UPDATE SET"
    # a row from before `limit_live` keeps its own word: only that word tells the share the minute had before
    f" rate_limit = CASE WHEN hub.github_budget_count.limit_live IS NOT NULL AND {_MINUTE_MORE_USED}"
    " THEN EXCLUDED.rate_limit ELSE hub.github_budget_count.rate_limit END,"
    f" remaining_min = CASE WHEN hub.github_budget_count.limit_live IS NOT NULL AND {_MINUTE_MORE_USED}"
    " THEN EXCLUDED.remaining_min ELSE hub.github_budget_count.remaining_min END,"
    " counted_write = hub.github_budget_count.counted_write + EXCLUDED.counted_write,"
    " counted_read = hub.github_budget_count.counted_read + EXCLUDED.counted_read,"
    " counted_background = hub.github_budget_count.counted_background + EXCLUDED.counted_background,"
    " held_write = hub.github_budget_count.held_write + EXCLUDED.held_write,"
    " held_read = hub.github_budget_count.held_read + EXCLUDED.held_read,"
    " held_background = hub.github_budget_count.held_background + EXCLUDED.held_background,"
    " longest_write = GREATEST(hub.github_budget_count.longest_write, EXCLUDED.longest_write),"
    " longest_read = GREATEST(hub.github_budget_count.longest_read, EXCLUDED.longest_read),"
    " longest_background = GREATEST(hub.github_budget_count.longest_background, EXCLUDED.longest_background),"
    # a row from before the column stays one: its own words are in no `share_min`, so the read goes on deriving theirs
    " limit_live = CASE WHEN hub.github_budget_count.limit_live IS NOT NULL"
    " THEN hub.github_budget_count.limit_live OR EXCLUDED.limit_live END,"
    " share_min = LEAST(hub.github_budget_count.share_min, EXCLUDED.share_min)"
)
"""The counts, holds and longest holds added to the minute (`hub.github_budget_count`), the limit and remaining of the
word with the most used (`_MINUTE_MORE_USED`) staying together. `share_min` is the lowest share left of the words whose
window had not ended when they came and `limit_live` whether there was one (migration
`20261227150750_github_quota_shares`): an idle executor's word of an ended window names no share. A minute from before
that migration keeps `limit_live` NULL and its own limit and remaining when a new word reaches it, so `quota.MINUTES`
takes the lower of `share_min`, the new word's, and the share its own word names."""


def _more_used(limit: int, remaining: int, than_limit: int, than_remaining: int) -> bool:
    """`_MINUTE_MORE_USED` in Python: the word `(limit, remaining)` shows more used than the other, or as much with no
    lower limit."""
    used, than = limit - remaining, than_limit - than_remaining
    return used > than or (used == than and limit >= than_limit)


def _share_left(limit: int, remaining: int) -> float:
    """The share of the limit a word leaves, 0 to 1."""
    return max(min(remaining / limit, 1.0), 0.0)


@dataclass(frozen=True)
class _Word:
    """One budget of a report or pass for `_add`: GitHub's word `(limit, remaining)` of the window ending at `reset`,
    and the counted, held and longest figures per lane; `limit_word` whether it may name a change of the limit; `lowest`
    a lower share left that the budget's own word named beside this one (`Item.lowest`)."""

    identity: str
    resource: str
    limit: int
    remaining: int
    reset: float | None
    figures: tuple[int, ...]
    limit_word: bool = True
    lowest: float | None = None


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


def _minutes(connection: Any, words: Sequence[_Word], now: datetime) -> None:
    """The minute of a report's words (`MINUTE_UPSERT`, ADR-1051), one statement for all budgets, a budget named twice
    merged first as the upsert would add it up one after the other: the limit and remaining of the word with the most
    used (`_more_used`), the lowest share of those whose window has not ended."""
    minutes: dict[tuple[str, str], tuple[int, int, tuple[int, ...]]] = {}
    shares: dict[tuple[str, str], float] = {}
    for word in words:
        name = (word.identity, word.resource)
        if word.reset is not None and word.reset > now.timestamp():
            left = _share_left(word.limit, word.remaining)
            shares[name] = min(shares.get(name, left), left)
        found = minutes.get(name)
        if found is None:
            minutes[name] = (word.limit, word.remaining, word.figures)
        elif _more_used(word.limit, word.remaining, found[0], found[1]):
            minutes[name] = (word.limit, word.remaining, _merged(found[2], word.figures))
        else:
            minutes[name] = (found[0], found[1], _merged(found[2], word.figures))
    if not minutes:
        return
    keys = sorted(minutes)
    connection.execute(
        MINUTE_UPSERT,
        (
            now.replace(second=0, microsecond=0),
            [key[0] for key in keys],
            [key[1] for key in keys],
            [minutes[key][0] for key in keys],
            [minutes[key][1] for key in keys],
            *([minutes[key][2][index] for key in keys] for index in range(9)),
            [shares.get(key) for key in keys],
        ),
    )


_Key = tuple[str, str, datetime]


class _Pass:
    """What one pass of `fold` or of the hub's meter writes (ADR-1914 sections 2a and 2b), gathered over all its reports
    first and written by `write` in one statement per kind, its keys sorted, in a fixed order - the hours, the changes
    of the limit, the breakdown, the wait counters and last the append of the audit rows. So every pass takes its row
    locks in one order, whichever process runs it, and takes the global audit lock (`audit.chain.AUDIT_LOCK`) only
    right before its commit, after every other lock (the hub's lock order: the audit lock last, ADR-1452)."""

    def __init__(self) -> None:
        self.hours: dict[_Key, tuple[int, int, tuple[int, ...], bool, float | None]] = {}
        self.hub_shares: dict[_Key, float] = {}
        self.held_minutes: dict[tuple[str, datetime], int] = {}
        self.limits: dict[_Key, int] = {}
        self.calls: dict[tuple[str, str, datetime, str, str, str], int] = {}
        self.sessions: list[tuple[str, str, datetime, str, int]] = []
        self.held: list[defects.HeldAt] = []

    def words(self, words: Sequence[_Word], now: datetime) -> None:
        """The words of one report or meter pass as of `now` (its receipt):

        - a word whose window touches the hour (`touches`) goes into the hour with its counts, the hour keeping the
          limit and remaining of the one word with the highest consumption and the lowest share any word left;
        - an older word adds only its counts and holds, and nothing at all without any - an idle reporter's word of an
          ended window never reads as consumption of a later hour;
        - a change of the limit only from a word whose window has not ended, and only where `limit_word` (the hub's
          meter: only from a reading of GitHub, never from a hold alone); the first such word of a budget at `now`.
        """
        hour = now.replace(minute=0, second=0, microsecond=0)
        for word in words:
            key = (word.identity, word.resource, hour)
            live = touches(word.reset, now)
            share = _share_left(word.limit, word.remaining) if live else None
            if share is not None and word.lowest is not None:
                share = min(share, word.lowest)
            found = self.hours.get(key)
            if not live and not any(word.figures[:6]):
                pass
            elif found is None:
                self.hours[key] = (word.limit, word.remaining if live else word.limit, word.figures, live, share)
            else:
                figures = _merged(found[2], word.figures)
                lowest = min((left for left in (found[4], share) if left is not None), default=None)
                if live and (not found[3] or word.limit - word.remaining > found[0] - found[1]):
                    self.hours[key] = (word.limit, word.remaining, figures, True, lowest)
                else:  # as `HOUR_UPSERT`: the limit and remaining of the one word with the higher consumption
                    self.hours[key] = (found[0], found[1], figures, found[3], lowest)
            if word.limit_word and word.reset is not None and word.reset > now.timestamp():
                self.limits.setdefault((word.identity, word.resource, now), word.limit)

    def hub_words(self, words: Sequence[_Word], now: datetime) -> None:
        """The words of a pass of the hub's own meter: as `words`, and beside it the lowest share of those that are an
        observation of this hour (`hub_share_min`): the window is live, or an answer since the last pass named it."""
        self.words(words, now)
        hour = now.replace(minute=0, second=0, microsecond=0)
        for word in words:
            if word.reset is not None and (
                word.reset > now.timestamp() or (word.limit_word and touches(word.reset, now))
            ):
                key, left = (word.identity, word.resource, hour), _share_left(word.limit, word.remaining)
                self.hub_shares[key] = min(self.hub_shares.get(key, left), left)

    def executor_words(self, words: Sequence[_Word], received: datetime) -> None:
        """The words of one report: as `words`, and its held requests in the minute of its receipt (`HELD_UPSERT`)."""
        self.words(words, received)
        minute = received.replace(second=0, microsecond=0)
        for word in words:
            held = sum(word.figures[3:6])
            if held:
                key = (word.resource, minute)
                self.held_minutes[key] = self.held_minutes.get(key, 0) + held

    def breakdown(self, items: Sequence[Item], hour: datetime) -> None:
        """The breakdown of one report into the hour of its receipt (ADR-1914 addendum)."""
        self.told([(item.identity, item.resource, item.calls) for item in items], hour)
        for item in items:
            self.sessions.extend(
                (item.identity, item.resource, hour, session, count) for session, count in item.session_calls
            )

    def told(self, found: Sequence[tuple[str, str, Sequence[tuple[str, str, str, int]]]], at: datetime) -> None:
        """The requests `(kind, endpoint, outcome, count)` of each identity and resource, of a report or of the hub's
        own meter, into the hour of `at`."""
        hour = at.replace(minute=0, second=0, microsecond=0)
        for identity, resource, calls in found:
            for kind, endpoint, outcome, count in calls:
                key = (identity, resource, hour, kind, endpoint, outcome)
                self.calls[key] = self.calls.get(key, 0) + count

    def holds(self, found: Sequence[defects.Held], device: UUID | None, at: datetime) -> None:
        """The holds of one report (`device`) or meter pass (None, the hub's own clients) as of `at`."""
        self.held.extend(defects.HeldAt(held, device, at) for held in found)

    def write(self, connection: Any) -> None:
        """Every row of the pass (class docstring), the audit rows last."""
        if self.hours:
            keys = sorted(self.hours)
            rows = [self.hours[key] for key in keys]
            connection.execute(
                HOUR_UPSERT,
                (
                    *([key[index] for key in keys] for index in range(3)),
                    [row[0] for row in rows],
                    [row[1] for row in rows],
                    *([row[2][index] for row in rows] for index in range(9)),
                    [row[3] for row in rows],
                    [row[4] for row in rows],
                    [self.hub_shares.get(key) for key in keys],
                ),
            )
        if self.held_minutes:
            minutes = sorted(self.held_minutes)
            columns = ([key[0] for key in minutes], [key[1] for key in minutes])
            connection.execute(HELD_UPSERT, (*columns, [self.held_minutes[key] for key in minutes]))
        self._limits(connection)
        self._breakdown(connection)
        defects.write_holds(connection, self.held)

    def _limits(self, connection: Any) -> None:
        kept: list[tuple[_Key, int, bool]] = []
        before: dict[tuple[str, str], int] = {}
        for key in sorted(self.limits):  # per budget oldest first: a change is a limit unlike the one before it
            name, limit = (key[0], key[1]), self.limits[key]
            if name in before and before[name] == limit:
                continue
            kept.append((key, limit, name not in before))
            before[name] = limit
        if kept:
            connection.execute(
                LIMIT_CHANGE,
                (
                    *([key[index] for key, _limit, _first in kept] for index in range(3)),
                    [limit for _key, limit, _first in kept],
                    [first for _key, _limit, first in kept],
                ),
            )

    def _breakdown(self, connection: Any) -> None:
        if self.calls:
            keys = sorted(self.calls)
            columns = [[key[index] for key in keys] for index in range(6)]
            connection.execute(CALL_UPSERT, (*columns, [self.calls[key] for key in keys]))
        if not self.sessions:
            return
        sessions = sorted({session for *_key, session, _count in self.sessions})
        tasks = {str(sid): task for sid, task in connection.execute(TASKS_OF, (sessions,)).fetchall()}
        per_task: dict[tuple[str, str, datetime, Any], int] = {}
        for identity, resource, hour, session, count in self.sessions:
            task = tasks.get(session)
            if task is not None:
                found = (identity, resource, hour, task)
                per_task[found] = per_task.get(found, 0) + count
        if per_task:
            ordered = sorted(per_task, key=lambda key: (key[0], key[1], key[2], str(key[3])))
            columns = [[key[index] for key in ordered] for index in range(4)]
            connection.execute(TASK_UPSERT, (*columns, [per_task[key] for key in ordered]))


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
"""A report held for the fold (`hub.github_budget_report`, ADR-1914 section 2b): one row until its fold deletes it."""
FOLD_ROWS = (
    "SELECT id, device_id, received_at, budgets FROM hub.github_budget_report"
    " ORDER BY id LIMIT %s FOR UPDATE SKIP LOCKED"
)
"""The oldest reports not folded yet (the table holds no other), through the primary key; a second pass skips the
rows one holds."""
FOLDED = "DELETE FROM hub.github_budget_report WHERE id = ANY(%s::bigint[])"
"""The reports a pass folded, deleted in the transaction that wrote what they held into the hours, the changes of the
limit, the breakdown and the defects: the owner's explicit exception to E-66 of 2026-12-22 for exactly these rows
(ADR-1914 gap G6, KONZEPT part D). A failed pass deletes nothing, so the next pass folds the same reports."""
FOLD_MAX_REPORTS = 8
"""The reports one pass of `fold` reads at most: a quarter of the 32 before, so a pass deletes and writes little and
its commit and its hold of the audit lock stay short (ADR-1191, ADR-1914 section 2b, hub-call-inventory.md M70, V65)."""
FOLD_MAX_WEIGHT = 250
"""The work one pass of `fold` takes at most, counted as budgets, held lanes, labels and session counts (`_weight`): a
quarter of the 1,000 before. A report of production's shape weighs about 63 (12 budgets, 3 held lanes, 36 labels, 12
session counts), so a pass takes three of them; a busier one (one report at the contract's maximum weighs 856: 64
budgets, 192 held lanes, 400 labels, 200 session counts) is folded alone, since a pass always takes one report. The
fold keeps up at one pass a second: ADR-1914 section 2b."""


def _kept(item: Item) -> list[Any]:
    """The form of one budget in `hub.github_budget_report.budgets` (`_item` reads it back). `lowest` follows the nine
    figures only when there is one: hub code from before it reads the nine and passes over it."""
    return [
        item.identity,
        item.resource,
        item.limit,
        item.remaining,
        item.reset,
        item.seen,
        [int(lanes.get(lane, 0)) for lanes in (item.counted, item.held, item.longest) for lane in LANES]
        + ([] if item.lowest is None else [item.lowest]),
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
        lowest=figures[9] if len(figures) > 9 else None,
    )


def _weight(items: Sequence[Item]) -> int:
    return sum(
        1 + sum(1 for value in item.held.values() if value > 0) + len(item.calls) + len(item.session_calls)
        for item in items
    )


PRIOR_WORDS = (
    "SELECT w.identity, w.resource, w.rate_limit, w.remaining, w.reset_at, w.received_at, w.seen_at, h.share_min"
    " FROM unnest(%s::text[], %s::text[]) AS u(i, r)"
    " JOIN hub.github_budget_word w ON w.identity = u.i AND w.resource = u.r AND w.device_id = %s"
    " LEFT JOIN hub.github_budget_hour h ON h.identity = u.i AND h.resource = u.r AND h.hour = %s"
)
"""The device's words on the budgets of a report before it (`hub.github_budget_word`) and the lowest share the hour of
the report has so far (`hub.github_budget_hour`), each by its primary key."""


def _needed(item: Item, prior: tuple[Any, ...] | None, hour_share: float | None, now: datetime) -> bool:
    """Whether the fold needs a budget of a report (ADR-1914 section 2b): requests counted or held, a breakdown, or a
    word the hours do not have yet - the device's first word on the budget, a merged word (`_merged_word`, as
    `WORD_UPSERT` keeps it) with another reset, limit or remaining than the device's word before (a new window, more
    used in the window, also by other consumers, or a word GitHub gave later with as much used and another limit; the
    word of a reporter of an older window, or one of the window that shows less used, moves nothing, Review 1 of
    a6f8aa2) or the device's first report in this hour (its word's `received_at` before the hour). An idle budget whose
    word did not move is folded by nothing, so the kept reports grow with use, not with time - also while the device's
    other reporter keeps naming a word with less used. A kept budget carries that merged word, also when its own
    reporter names an older window or less used: a report that is not kept never names a word the fold does not
    already have, whichever reporter of the device reports first in an hour (Review 2 of d833f1e). A word of a live
    window that leaves a lower share than the merged word and than the hour has so far (`hour_share`, None for none) is
    needed too, although it shows less used: the hour keeps the lowest share (`_merged_word`), whichever reporter of the
    device tells first and however long ago GitHub gave the word (Review 2 of 15c18cbb). Once the fold wrote it, an
    idle reporter that goes on repeating it keeps no more reports. One case is left: a word of the earlier of two live
    windows that shows more used than the device's word of the later one. `WORD_UPSERT` keeps the later window, so each
    repetition is kept until the earlier window ends, an hour at most; the figures stay the same."""
    if any(item.counted.values()) or any(item.held.values()) or item.calls or item.session_calls:
        return True
    if prior is None:
        return True
    limit, remaining, reset_at, received_at, _seen = prior
    merged = _merged_word(item, prior, now)
    hour = now.replace(minute=0, second=0, microsecond=0)
    return bool(
        (merged.limit, merged.remaining, merged.reset) != (int(limit), int(remaining), int(reset_at.timestamp()))
        or received_at < hour
        or (merged.lowest is not None and (hour_share is None or merged.lowest < hour_share))
    )


def _merged_word(item: Item, prior: tuple[Any, ...] | None, now: datetime) -> Item:
    """`_most_used` of a budget and the device's word before it, with the item's own share left (`Item.lowest`) when its
    window is live and that share is lower than the merged word's: the word with the most used is not always the one
    that leaves the least, for example 900 of 6,000 left and then 0 of 5,000."""
    merged = _most_used(item, prior, now)
    own = _share_left(item.limit, item.remaining)
    if item.reset > now.timestamp() and own < _share_left(merged.limit, merged.remaining):
        return replace(merged, lowest=own)
    return merged


def _most_used(item: Item, prior: tuple[Any, ...] | None, now: datetime) -> Item:
    """A kept budget with the device's merged word, as `WORD_UPSERT` keeps it, and the item's own counts, holds and
    breakdown: within the window of the device's word the limit and remaining of one word, the one that shows the most
    used, of equally used ones the one GitHub gave later (`view.limit_and_remaining`; the item's `seen` as
    `WORD_UPSERT` takes it, not after `now`), never the item's limit with the device's remaining; for an item of an
    older window that has ended, or that shows no more used than the device's word, the device's word itself (its
    limit, remaining and reset), which `WORD_UPSERT` keeps against that item; for an item of an older window that is
    still live and shows more used, the item's own word: GitHub keeps two overlapping windows of one budget (observed,
    not documented by GitHub), both count the same calls, and the one that binds is the one with the most used, so the
    hour takes it although the device's row keeps the later window; for a newer window the item's own word, which
    replaces the device's. One device can carry two reporters of
    one budget (the CI controller and its runner's daemon): the device's first report in an hour, kept for the fold,
    then names the newest window and the most used word GitHub named to the device in it, also when the reporter that
    saw it reports only later and is not kept (Review 1 of 3e3dd5c), and also when the first reporter is an idle one
    with the word of an ended window (Review 2 of d833f1e)."""
    if prior is None:
        return item
    limit, remaining, reset_at, _received, seen_at = prior
    reset = int(reset_at.timestamp())
    used, before = item.limit - item.remaining, int(limit) - int(remaining)
    if item.reset < reset:
        binding = item.reset > now.timestamp() and (used > before or (used == before and item.limit > int(limit)))
        return item if binding else replace(item, limit=int(limit), remaining=int(remaining), reset=reset)
    if item.reset > reset:
        return item
    if used > before or (used == before and min(item.seen, now.timestamp()) >= seen_at.timestamp()):
        return item
    return replace(item, limit=int(limit), remaining=int(remaining))


def _words_kept(connection: Any, device: UUID, items: Sequence[Item], now: datetime) -> None:
    """The device's words of a report (`WORD_UPSERT`), the rows sorted by budget, so two reports of one device take
    their row locks in one order. A budget the report names again goes into a further statement, after the one before:
    one statement changes a row only once, and the second word is judged against the row the first one left."""
    rounds: list[dict[tuple[str, str], Item]] = []
    for item in items:
        name = (item.identity, item.resource)
        free = next((found for found in rounds if name not in found), None)
        if free is None:
            free = {}
            rounds.append(free)
        free[name] = item
    for found in rounds:
        rows = [found[name] for name in sorted(found)]
        connection.execute(
            WORD_UPSERT,
            (
                device,
                now,
                [item.identity for item in rows],
                [item.resource for item in rows],
                [item.limit for item in rows],
                [item.remaining for item in rows],
                [_time(item.reset) for item in rows],
                [_time(min(item.seen, now.timestamp())) for item in rows],
            ),
        )


def record(connection: Any, device: UUID, items: Sequence[Item], now: datetime) -> None:
    """Store one report of `device` (module docstring): in the request only what the executors' view needs and what
    ADR-1051 wrote before - each budget's word, the minutes and the windows' sessions, one statement each for all
    budgets - and, when the fold needs any of its budgets (`_needed`), those budgets in one row of
    `hub.github_budget_report` (`REPORT_INSERT`), each with the device's merged word of its window (`_merged_word`),
    read before this report's words. The hours, the changes of the limit, the breakdown and the defects of
    its holds are written by the job `github_budgets.fold` (`fold`, ADR-1914 section 2b), out of the request (ADR-1191:
    a report at the contract's maximum that wrote them itself took up to 151 ms on a 1-core work VM)."""
    prior: dict[tuple[str, str], tuple[Any, ...]] = {}
    shares: dict[tuple[str, str], float | None] = {}
    if items:
        names = sorted({(item.identity, item.resource) for item in items})
        hour = now.replace(minute=0, second=0, microsecond=0)
        asked = ([n[0] for n in names], [n[1] for n in names], device, hour)
        for identity, resource, *word_before, share in connection.execute(PRIOR_WORDS, asked).fetchall():
            prior[(identity, resource)], shares[(identity, resource)] = tuple(word_before), share
    needed = [
        _merged_word(item, prior.get(name), now)
        for item in items
        if _needed(item, prior.get(name := (item.identity, item.resource)), shares.get(name), now)
    ]
    words: list[_Word] = []
    windows: dict[tuple[str, str, datetime], set[str]] = {}
    _words_kept(connection, device, items, now)
    for item in items:
        figures = _figures((item.counted, item.held, item.longest))
        words.append(_Word(item.identity, item.resource, item.limit, item.remaining, float(item.reset), figures))
        if item.sessions:
            windows.setdefault((item.identity, item.resource, _time(item.reset)), set()).update(item.sessions)
    if windows:
        keys = sorted(windows)
        literals = ["{" + ",".join(sorted(windows[key])) + "}" for key in keys]
        connection.execute(WINDOW_UPSERT, (*([key[index] for key in keys] for index in range(3)), literals))
    _minutes(connection, words, now)
    if needed:
        connection.execute(REPORT_INSERT, (device, now, Jsonb([_kept(item) for item in needed])))


def fold(connection: Any) -> int:
    """One pass of the job `github_budgets.fold` (ADR-1914 section 2b): the oldest reports not folded yet, at most
    `FOLD_MAX_REPORTS` and `FOLD_MAX_WEIGHT` (always at least one), each gathered as of its receipt - its words and
    counts for the hour and the changes of the limit, its breakdown for the hour, its holds for the defect signal
    (counter and audit rows, actor the reporting device) -, deleted (`FOLDED`, the owner's exception to E-66 for exactly
    these rows) and then written by `_Pass.write` in one statement per kind with the audit rows last, all in one
    transaction, so the global audit lock stays the last lock of the pass (ADR-1452); the reports it folded."""
    taken: list[int] = []
    weight = 0
    gathered = _Pass()
    for report, device, received, budgets in connection.execute(FOLD_ROWS, (FOLD_MAX_REPORTS,)).fetchall():
        items = [_item(kept) for kept in budgets]
        weight += _weight(items)
        if taken and weight > FOLD_MAX_WEIGHT:
            break
        words = [
            _Word(
                item.identity,
                item.resource,
                item.limit,
                item.remaining,
                float(item.reset),
                _figures((item.counted, item.held, item.longest)),
                lowest=item.lowest,
            )
            for item in items
        ]
        gathered.executor_words(words, received)
        gathered.breakdown(items, received.replace(minute=0, second=0, microsecond=0))
        held = [
            found for item in items for found in defects.held_of(item.identity, item.resource, item.held, item.longest)
        ]
        gathered.holds(held, device, received)
        taken.append(int(report))
    if not taken:
        return 0
    # the rows this pass locked already; deleted before the writes, so the audit lock stays the last lock
    connection.execute(FOLDED, (taken,))
    gathered.write(connection)
    return len(taken)


HUB_WORD_UPSERT = (
    "INSERT INTO hub.github_hub_word AS w (identity, resource, rate_limit, remaining, reset_at, written_at)"
    " SELECT i, r, l, m, t, %s FROM unnest(%s::text[], %s::text[], %s::integer[], %s::integer[], %s::timestamptz[])"
    " AS u(i, r, l, m, t)"
    " ON CONFLICT (identity, resource) DO UPDATE SET rate_limit = EXCLUDED.rate_limit,"
    " remaining = EXCLUDED.remaining, reset_at = EXCLUDED.reset_at, written_at = EXCLUDED.written_at"
    " WHERE w.reset_at <= EXCLUDED.written_at"
    " OR EXCLUDED.rate_limit - EXCLUDED.remaining > w.rate_limit - w.remaining"
    " OR (EXCLUDED.rate_limit - EXCLUDED.remaining = w.rate_limit - w.remaining AND EXCLUDED.rate_limit > w.rate_limit)"
)
"""The hub's own newest word per budget (`hub.github_hub_word`), only of a window that has not ended (`record_hub`): it
replaces one whose window ended, and within live windows one that shows less used, as the meter itself does
(`hub_meter.Meter.reading`)."""
HUB_WORDS = (
    "SELECT w.identity, w.rate_limit, w.remaining, w.reset_at FROM unnest(%s::text[]) AS n(identity)"
    " JOIN hub.github_hub_word w ON w.identity = n.identity AND w.resource = %s AND w.reset_at > %s"
)
"""The hub's own words whose window has not ended, by the primary key."""


def _hub_words(connection: Any, words: Sequence[_Word], now: datetime) -> None:
    live = {
        (word.identity, word.resource): (word, word.reset)
        for word in words
        if word.reset is not None and word.reset > now.timestamp()
    }
    if not live:
        return
    keys = sorted(live)
    found = [live[key] for key in keys]
    connection.execute(
        HUB_WORD_UPSERT,
        (
            now,
            [key[0] for key in keys],
            [key[1] for key in keys],
            [word.limit for word, _reset in found],
            [word.remaining for word, _reset in found],
            [_time(reset) for _word, reset in found],
        ),
    )


def record_hub(connection: Any, taken: Sequence[hub_meter.Taken], now: datetime) -> None:
    """Store one pass of the hub's own meter (`hub_meter`, ADR-1914 section 2a): every identity and resource with a
    word of GitHub goes into the hour and the changes of the limit as a report's fold does (`_Pass`: the word only
    while its window touches the hour, a change of the limit only from a reading of this pass, the audit rows last);
    every hold is a defect, actor `hub`, also one of a client that has no word of GitHub yet (it then has no hour row
    to add to). Its requests by caller, endpoint and outcome go into `hub.github_call_hour` beside the executors'
    (`_Pass.told`, ADR-1914 addendum), their types all beginning `hub.` (`github_calls.kind_of`).
    Never into the minute rows (`hub.github_budget_count`) or a device's word: those make the executors' view - the
    rates, floors and holds `views` hands to the executors, the budget gauges and `GET /v1/platform/github-budgets` -,
    and the hub's own requests must not raise the floors of the executors' lanes (ADR-1051 section 3). The newest word
    itself stays in a table of its own (`hub.github_hub_word`), for the current figure of the quota chart. The
    answer that left the lowest share of an hour (`hub_meter.Low`) goes into the hour it came in as a word of its own,
    without a count and without a change of the limit, so the hour keeps its share. The capacity
    view measures every consumer anyway through GitHub's remaining."""
    held: list[defects.Held] = []
    words: list[_Word] = []
    for item in taken:
        if item.limit is not None and item.remaining is not None:
            figures = _figures((item.counted, item.held, item.longest))
            reset = None if item.reset is None else float(item.reset)
            words.append(_Word(item.identity, item.resource, item.limit, item.remaining, reset, figures, item.read))
        held.extend(defects.held_of(item.identity, item.resource, item.held, item.longest))
    _hub_words(connection, words, now)
    gathered = _Pass()
    gathered.hub_words(words, now)
    for item in taken:
        for low in item.lows:  # in the hour it came in, which can be one before this pass
            figures = _figures(({}, {}, {}))
            word = _Word(item.identity, item.resource, low.limit, low.remaining, float(low.reset), figures, False)
            gathered.hub_words([word], _time(low.seen))
    gathered.told([(item.identity, item.resource, item.calls) for item in taken], now)
    gathered.holds(held, None, now)
    gathered.write(connection)


def record_apps(connection: Any, device: UUID, apps: Sequence[tuple[str, tuple[str, ...]]], now: datetime) -> None:
    """The device's newest word on the events of each App (`hub.github_app_word`, the device's row replaced), one
    statement for all of them, none without one; of an App named twice the last word. Each App's events go as an array
    literal of quoted names (`[a-z_]` alone, by the contract): `unnest` takes no array of arrays of unlike length."""
    newest = dict(apps)
    if not newest:
        return
    slugs = sorted(newest)
    literals = ["{" + ",".join(f'"{event}"' for event in sorted(set(newest[slug]))) + "}" for slug in slugs]
    connection.execute(
        "INSERT INTO hub.github_app_word (device_id, slug, events, received_at)"
        " SELECT %s, s, e::text[], %s FROM unnest(%s::text[], %s::text[]) AS u(s, e)"
        " ON CONFLICT (slug, device_id) DO UPDATE SET events = EXCLUDED.events, received_at = EXCLUDED.received_at",
        (device, now, slugs, literals),
    )


ACTIVE_HOOKS = "SELECT owner FROM hub.github_hook WHERE kind = 'owner' AND (retired_at IS NULL OR retired_at > %s)"
"""The owners of the active `owner` hooks: an `app` hook (ADR-1937 W2, ADR-2032 S2) names the account its App belongs
to, no owner whose webhook is live."""


def record_owners(connection: Any, device: UUID, owners: Sequence[tuple[str, int]], now: datetime) -> None:
    """The device's newest word on the open pull requests of each owner that has an active hook
    (`hub.github_owner_word`), one statement for all of them, none without one; an owner without a hook is not kept -
    the hub keeps no other owner's name. Of an owner named twice the last word."""
    newest = dict(owners)
    if not newest:
        return
    names = sorted(newest)
    connection.execute(
        "INSERT INTO hub.github_owner_word (device_id, owner, open_changes, received_at)"
        " SELECT %s, o, c, %s FROM unnest(%s::text[], %s::integer[]) AS u(o, c)"
        f" WHERE o IN ({ACTIVE_HOOKS})"
        " ON CONFLICT (owner, device_id) DO UPDATE SET open_changes = EXCLUDED.open_changes,"
        " received_at = EXCLUDED.received_at",
        (device, now, names, [newest[name] for name in names], now),
    )


def apps(connection: Any, now: datetime, slugs: Iterable[str] | None = None) -> list[tuple[str, list[str]]]:
    """`(slug, missing events)` of every App an executor named within `view.APP_FRESH_S` (its newest word;
    `view.missing_events`), ordered by slug; only `slugs` when named, and nothing is read for none of them."""
    wanted = None if slugs is None else set(slugs)
    if wanted is not None and not wanted:
        return []
    rows = connection.execute(
        "SELECT DISTINCT ON (slug) slug, events FROM hub.github_app_word WHERE received_at >= %s"
        " ORDER BY slug, received_at DESC",
        (now - timedelta(seconds=view.APP_FRESH_S),),
    ).fetchall()
    return [(str(slug), view.missing_events(events)) for slug, events in rows if wanted is None or str(slug) in wanted]


def owners(connection: Any, now: datetime, names: Iterable[str] | None = None) -> list[tuple[str, int, int]]:
    """`(owner, open pull requests, seconds since its hooks' last delivery)` of every owner with an active `owner` hook
    (an `app` hook names no owner, `ACTIVE_HOOKS`) and open
    pull requests an executor named within `view.FRESH_S` (the most any executor named), ordered by owner; the seconds
    count from the newest of each active hook's last delivery (its creation while it has none), read through the index
    of the deliveries per hook, one row each. Only `names` when named, and nothing is read for none of them."""
    wanted = None if names is None else set(names)
    if wanted is not None and not wanted:
        return []
    rows = connection.execute(
        "SELECT w.owner, max(w.open_changes),"
        " (SELECT max(coalesce(last.received_at, h.created_at)) FROM hub.github_hook h"
        "  LEFT JOIN LATERAL (SELECT d.received_at FROM hub.github_delivery d WHERE d.hook_id = h.id"
        "   ORDER BY d.seq DESC LIMIT 1) last ON true"
        "  WHERE h.kind = 'owner' AND h.owner = w.owner AND (h.retired_at IS NULL OR h.retired_at > %s))"
        " FROM hub.github_owner_word w WHERE w.received_at >= %s GROUP BY w.owner ORDER BY w.owner",
        (now, now - timedelta(seconds=view.FRESH_S)),
    ).fetchall()
    found: list[tuple[str, int, int]] = []
    for owner, count, last in rows:
        if last is None or int(count) <= 0 or (wanted is not None and str(owner) not in wanted):
            continue
        found.append((str(owner), int(count), max(int((now - last).total_seconds()), 0)))
    return found


_WORD = "w.identity, w.resource, w.device_id, w.received_at, w.rate_limit, w.remaining, w.reset_at, w.seen_at"
WORDS = (
    f"SELECT {_WORD} FROM hub.github_budget_word w WHERE w.received_at >= %s"
    " ORDER BY w.identity, w.resource, w.device_id"
)
WORDS_OF = (
    f"SELECT {_WORD} FROM unnest(%s::text[], %s::text[]) AS n(identity, resource)"
    " JOIN hub.github_budget_word w ON w.identity = n.identity AND w.resource = n.resource AND w.received_at >= %s"
    " ORDER BY w.identity, w.resource, w.device_id"
)
"""The fresh words of the named budgets alone, by the primary key `(identity, resource, device_id)`."""


def _words(connection: Any, names: Iterable[tuple[str, str]] | None, since: datetime) -> list[tuple[Any, ...]]:
    if names is None:
        return list(connection.execute(WORDS, (since,)).fetchall())
    wanted = sorted(set(names))
    return list(connection.execute(WORDS_OF, ([n[0] for n in wanted], [n[1] for n in wanted], since)).fetchall())


VIEW_COUNTS = (
    "SELECT c.identity, c.resource, c.minute, c.counted_write, c.counted_read, c.counted_background, c.held_write,"
    " c.held_read, c.held_background, c.longest_write, c.longest_read, c.longest_background"
    " FROM unnest(%s::text[], %s::text[]) AS n(identity, resource)"
    " JOIN hub.github_budget_count c ON c.identity = n.identity AND c.resource = n.resource AND c.minute >= %s"
    " ORDER BY c.identity, c.resource, c.minute"
)
"""The minutes since a time of every budget of `views`, one statement for all of them: per budget a range of the
primary key `(identity, resource, minute)`, each budget's minutes in their order."""
VIEW_SESSIONS = (
    "SELECT n.position, cardinality(w.sessions)"
    " FROM unnest(%s::text[], %s::text[], %s::timestamptz[]) WITH ORDINALITY"
    " AS n(identity, resource, reset_at, position)"
    " JOIN hub.github_budget_window w"
    " ON w.identity = n.identity AND w.resource = n.resource AND w.reset_at = n.reset_at"
)
"""The sessions of the window of every view of `views` that has one, one statement for all of them: per window one
probe of the primary key `(identity, resource, reset_at)`, answered by its position in the arrays (a window without a
row has no sessions)."""


def views(
    connection: Any,
    now: datetime,
    names: Iterable[tuple[str, str]] | None = None,
    own: Mapping[tuple[str, str], view.Word] | None = None,
) -> list[view.View]:
    """The merged views (module docstring) of the identities and resources `names` (every one with a fresh word when
    None), ordered by identity and resource. `own`: the words of the daemon the views are answered to, by identity and
    resource - each view is then the one of the window that daemon's scheduler goes by (`view.window_for`), with that
    window's sessions; the same statements either way. At most three statements whatever the number of budgets
    (ADR-1191): the fresh words (`_words`), the minutes of every budget (`VIEW_COUNTS`) and the sessions of every
    window (`VIEW_SESSIONS`), the windows computed from the words first; none of the latter two without a budget or a
    window."""
    fresh = now - timedelta(seconds=view.FRESH_S)
    words: dict[tuple[str, str], list[view.Word]] = {}
    for identity, resource, device, received, limit, remaining, reset, seen in _words(connection, names, fresh):
        words.setdefault((identity, resource), []).append(
            view.Word(
                str(device), received.timestamp(), int(limit), int(remaining), reset.timestamp(), seen.timestamp()
            )
        )
    names_in_order = sorted(words)
    if not names_in_order:
        return []
    since = now - timedelta(seconds=max(view.RATE_S, view.HELD_S))
    wall = now.timestamp()
    counts: dict[tuple[str, str], list[view.Count]] = {}
    for row in connection.execute(
        VIEW_COUNTS, ([name[0] for name in names_in_order], [name[1] for name in names_in_order], since)
    ).fetchall():
        counts.setdefault((row[0], row[1]), []).append(
            view.Count(
                row[2].timestamp(),
                dict(zip(LANES, (int(value) for value in row[3:6]), strict=True)),
                dict(zip(LANES, (int(value) for value in row[6:9]), strict=True)),
                dict(zip(LANES, (float(value) for value in row[9:12]), strict=True)),
            )
        )
    mine = {name: None if own is None else own.get(name) for name in names_in_order}
    # the window of each view and of its sessions: the one `view.merge` takes, of the same fresh words, computed from
    # the words alone before the one read of the sessions of every window
    resets = {name: view.window_for(words[name], wall, mine[name]) for name in names_in_order}
    windows = [(name, reset) for name, reset in resets.items() if reset is not None]
    sessions: dict[tuple[str, str], int] = {}
    if windows:
        rows = connection.execute(
            VIEW_SESSIONS,
            (
                [name[0] for name, _reset in windows],
                [name[1] for name, _reset in windows],
                [_time(reset) for _name, reset in windows],
            ),
        ).fetchall()
        sessions = {windows[int(position) - 1][0]: int(count) for position, count in rows}
    found: list[view.View] = []
    for name in names_in_order:
        identity, resource = name
        found_counts, found_sessions = counts.get(name, []), sessions.get(name, 0)
        merged = view.merge(
            identity, resource, words[name], found_counts, sessions=found_sessions, now=wall, own=mine[name]
        )
        if merged is not None:
            found.append(merged)
    return found
