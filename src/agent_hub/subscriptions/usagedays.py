"""The token use per hour in one row per day (ADR-2880, ADR-1191), from which the two bar charts "Token use per hour"
read a span of up to 92 days: `GET /v1/orgs/{org}/usage/hours` (`agent_hub.subscriptions.tokens`) and `GET
/v1/me/subscriptions/usage/hours` (`agent_hub.subscriptions.hours`).

**What is kept.** A day row holds the tokens of 24 hours in `h0` to `h23`, for one of the twelve minutes an hour of the
charts can begin at (`minute`, 0 to 55 in steps of 5: `h0` of `day` begins at that minute after midnight UTC), so an
hour of any viewer's clock is one stored figure. Four tables: per organization and person, per organization and access
kind (of `hub.token_usage`), per subscription and organization, per person, subscription and organization (of
`hub.subscription_usage`).

**Who writes them.** The job `subscriptions.sum_usage_days` alone (`step`), one finished UTC hour per transaction, so no
push waits for another one's sum. One row per source (`hub.usage_day_fill`) names the summed hours: every slot from
`folded_from` to `folded_to`. The job moves `folded_to` forward as hours end and `folded_from` backward to the oldest
stored slot (`fill_to`).

**A late row.** A write of a slot that is summed already adds only its difference as a row of `hub.token_usage_late` or
`hub.subscription_usage_late` (a trigger, for every writer; an insert, so it waits for no other push). The job moves
these rows into the day rows. A write of an hour that is not summed holds that hour's shared lock until it commits, and
the job sums an hour only under the exclusive one, which it only tries.

**What a request reads**, in one statement and so at one moment (`Span`, `RANGES`): the day rows, the five-minute rows
of the slots that are not summed, the late rows, and for an hour the span's end cuts the five-minute rows alone. So the
figures are those of the five-minute rows at every moment, also while the job is not done."""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from operator import add
from typing import Any
from uuid import UUID

import psycopg

Connection = psycopg.Connection[Any]

HOUR = timedelta(hours=1)
DAY_HOURS = 24
LATE_ROWS = 500
"""The late rows one step moves into the day rows."""
COLUMNS = tuple(f"h{hour}" for hour in range(DAY_HOURS))
TOKENS = "u.input_tokens + u.output_tokens + u.cache_read_tokens + u.cache_write_tokens"
"""The tokens of a five-minute row of either source: the sum of its four token counts."""


@dataclass(frozen=True)
class Days:
    """A table of day rows: what a row counts for beside its day (`keys`, uuid or text columns of the source)."""

    table: str
    keys: tuple[str, ...]


@dataclass(frozen=True)
class Source:
    """A table of five-minute rows and the day rows summed from it: `hour` its rows of one hour and `late` the late rows
    `ids`, both with the columns the day tables name, `slot` and `tokens`; `oldest` the IDs of the first late rows and
    `drop` their removal once they are in the day rows; `first` its oldest slot; `held` and `late_held`, for rows that
    go with their subscription, the statements that name these subscriptions, which the step holds until it ends."""

    name: str
    hour: str
    late: str
    oldest: str
    drop: str
    first: str
    days: tuple[Days, ...]
    held: str | None = None
    late_held: str | None = None


TOKEN_USAGE = Source(
    name="token_usage",
    hour=(
        f"SELECT u.org_id, u.user_id, u.access, u.slot, {TOKENS} AS tokens FROM hub.token_usage u"
        " WHERE u.slot >= %(hour)s AND u.slot < %(next)s"
    ),
    late="SELECT l.org_id, l.user_id, l.access, l.slot, l.tokens FROM hub.token_usage_late l WHERE l.id = ANY(%(ids)s)",
    oldest=f"SELECT id FROM hub.token_usage_late ORDER BY id LIMIT {LATE_ROWS}",
    drop="DELETE FROM hub.token_usage_late WHERE id = ANY(%(ids)s)",
    first="SELECT min(slot) FROM hub.token_usage",
    days=(
        Days("hub.token_usage_person_day", ("org_id", "user_id")),
        Days("hub.token_usage_access_day", ("org_id", "access")),
    ),
)
SUBSCRIPTION_USAGE = Source(
    name="subscription_usage",
    hour=(
        f"SELECT u.credential_id, u.org_id, u.user_id, u.slot, {TOKENS} AS tokens FROM hub.subscription_usage u"
        " WHERE u.credential_id = ANY(%(held)s) AND u.slot >= %(hour)s AND u.slot < %(next)s"
    ),
    late=(
        "SELECT l.credential_id, l.org_id, l.user_id, l.slot, l.tokens FROM hub.subscription_usage_late l"
        " WHERE l.id = ANY(%(ids)s)"
    ),
    oldest=f"SELECT id FROM hub.subscription_usage_late ORDER BY id LIMIT {LATE_ROWS}",
    drop="DELETE FROM hub.subscription_usage_late WHERE id = ANY(%(ids)s)",
    # only a record of this kind has such rows (`agent_hub.subscriptions.outbox`): its oldest slot by the primary key
    first=(
        "SELECT min(m.slot) FROM hub.credential c CROSS JOIN LATERAL (SELECT u.slot FROM hub.subscription_usage u"
        " WHERE u.credential_id = c.id ORDER BY u.slot LIMIT 1) m WHERE c.kind = 'claude_subscription'"
    ),
    days=(
        Days("hub.subscription_usage_org_day", ("credential_id", "org_id")),
        Days("hub.subscription_usage_person_day", ("user_id", "credential_id", "org_id")),
    ),
    held=(
        "SELECT c.id FROM hub.credential c WHERE c.kind = 'claude_subscription' AND EXISTS (SELECT 1"
        " FROM hub.subscription_usage u WHERE u.credential_id = c.id AND u.slot >= %(hour)s AND u.slot < %(next)s)"
    ),
    late_held="SELECT DISTINCT l.credential_id FROM hub.subscription_usage_late l WHERE l.id = ANY(%(ids)s)",
)
"""The rows of a subscription go with its record, also the day rows and the late rows. A deletion locks the record
first and then these rows, so a step takes the records' locks first as well (`HOLD`) and never waits in a circle with
one."""
SOURCES = (TOKEN_USAGE, SUBSCRIPTION_USAGE)

NO_DISK_WAIT = "SELECT set_config('synchronous_commit', 'off', true)"
"""A step's commit does not wait for the disk: rows, late rows and mark change together, so a crash of the database
forgets the step as a whole and the job does it again."""
STATE = "SELECT folded_from, folded_to, fill_to FROM hub.usage_day_fill WHERE source = %(source)s"
ENTER = (
    "INSERT INTO hub.usage_day_fill (source, folded_from, folded_to, fill_to)"
    " VALUES (%(source)s, %(start)s, %(start)s, %(goal)s) ON CONFLICT (source) DO NOTHING"
)
LOCK = (
    "SELECT pg_try_advisory_xact_lock(hashtext('hub.usage_day.' || %(source)s),"
    " (extract(epoch FROM %(hour)s::timestamptz) / 3600)::integer)"
)
"""The hour's exclusive lock against its writers, whose trigger holds the shared one."""
HOLD = "SELECT id FROM hub.credential WHERE id = ANY(%(wanted)s) ORDER BY id FOR KEY SHARE SKIP LOCKED"
"""Keep the subscriptions of a step until it ends; one that a request changes or deletes now is left out."""
FORWARD = "UPDATE hub.usage_day_fill SET folded_to = %(next)s WHERE source = %(source)s"
BACKWARD = "UPDATE hub.usage_day_fill SET folded_from = %(hour)s WHERE source = %(source)s"


def _sum(days: Days, rows: str) -> str:
    """Add the rows of the statement `rows` to the day rows of `days`: each slot to its hour for each of the twelve
    minutes. In the order of the minute first, so the rows a request reads of a day lie side by side."""
    keys = ", ".join(days.keys)
    figures = ", ".join(
        f"coalesce(sum(r.tokens) FILTER (WHERE extract(hour FROM m.at) = {hour}), 0)::bigint"
        for hour in range(DAY_HOURS)
    )
    added = ", ".join(f"{name} = t.{name} + EXCLUDED.{name}" for name in COLUMNS)
    order = ", ".join(str(place + 3) for place in range(len(days.keys)))
    return (
        f"INSERT INTO {days.table} AS t (minute, day, {keys}, {', '.join(COLUMNS)})"
        f" SELECT m.minute, m.at::date, {', '.join(f'r.{key}' for key in days.keys)}, {figures}"
        f" FROM (SELECT {keys}, slot, sum(tokens) AS tokens FROM ({rows}) s WHERE tokens <> 0 GROUP BY {keys}, slot) r"
        " CROSS JOIN LATERAL (SELECT g.minute, (r.slot - make_interval(mins => g.minute)) AT TIME ZONE 'UTC' AS at"
        " FROM generate_series(0, 55, 5) AS g(minute)) m"
        f" GROUP BY 1, 2, {order} ORDER BY 1, 2, {order}"
        f" ON CONFLICT ({keys}, minute, day) DO UPDATE SET {added}"
    )


HOUR_SUMS = {source.name: tuple(_sum(days, source.hour) for days in source.days) for source in SOURCES}
LATE_SUMS = {source.name: tuple(_sum(days, source.late) for days in source.days) for source in SOURCES}


def hour_of(at: datetime) -> datetime:
    """The start of the UTC hour of `at`."""
    return at.astimezone(UTC).replace(minute=0, second=0, microsecond=0)


def enter(connection: Connection, source: Source, now: datetime) -> None:
    """Write the source's mark when it is missing: no hour is summed, the hour of now is where both directions begin,
    and the hour of the oldest stored slot is where the past ends."""
    if connection.execute(STATE, {"source": source.name}).fetchone() is not None:
        return
    start = hour_of(now)
    row = connection.execute(source.first).fetchone()
    first = None if row is None else row[0]
    goal = start if first is None else min(start, hour_of(first))
    connection.execute(ENTER, {"source": source.name, "start": start, "goal": goal})


def _held(connection: Connection, statement: str | None, params: Mapping[str, Any]) -> list[UUID] | None:
    """The subscriptions `statement` names, held until the step ends (`HOLD`); None when one of them is not free."""
    if statement is None:
        return []
    wanted = [row[0] for row in connection.execute(statement, params).fetchall()]
    held = [row[0] for row in connection.execute(HOLD, {"wanted": wanted}).fetchall()]
    return held if len(held) == len(wanted) else None


def _late(connection: Connection, source: Source) -> bool:
    """Move the oldest late rows into the day rows; false when there is none or a subscription of them is not free."""
    found = connection.execute(source.oldest).fetchall()
    if not found:
        return False
    params = {"ids": [row[0] for row in found]}
    if _held(connection, source.late_held, params) is None:
        return False
    for statement in LATE_SUMS[source.name]:
        connection.execute(statement, params)
    connection.execute(source.drop, params)
    return True


def _hour(connection: Connection, source: Source, hour: datetime, move: str) -> bool:
    """Sum the hour from its five-minute rows and move the mark over it (`move`); false when a writer holds the hour or
    a request one of its subscriptions now."""
    params: dict[str, Any] = {"source": source.name, "hour": hour, "next": hour + HOUR}
    locked = connection.execute(LOCK, params).fetchone()
    if locked is None or not locked[0]:
        return False
    params["held"] = _held(connection, source.held, params)
    if params["held"] is None:
        return False
    for statement in HOUR_SUMS[source.name]:
        connection.execute(statement, params)
    connection.execute(move, params)
    return True


def step(connection: Connection, source: Source, now: datetime) -> bool:
    """One step of the job, in its own transaction: the late rows, else the next hour that ended, else the next hour of
    the past. It waits for nobody: false when nothing is left, or when a writer holds the hour, a request one of its
    subscriptions or another hub process the mark (the job's next pass goes on; meanwhile a request reads what is not
    summed from the five-minute rows)."""
    connection.execute(NO_DISK_WAIT)
    row = connection.execute(f"{STATE} FOR UPDATE SKIP LOCKED", {"source": source.name}).fetchone()
    if row is None:
        return False
    folded_from, folded_to, goal = row
    if _late(connection, source):
        return True
    if folded_to + HOUR <= now and _hour(connection, source, folded_to, FORWARD):
        return True
    return bool(folded_from > goal) and _hour(connection, source, folded_from - HOUR, BACKWARD)


RANGES = (
    "f AS MATERIALIZED (SELECT coalesce(min(folded_from), 'infinity'::timestamptz) AS lo,"
    " coalesce(min(folded_to), 'infinity'::timestamptz) AS hi FROM hub.usage_day_fill WHERE source = '{source}'),"
    " r AS MATERIALIZED (SELECT v.lo, v.hi FROM f CROSS JOIN LATERAL (VALUES"
    " (%(since)s::timestamptz, least(f.lo, %(cut)s::timestamptz)),"
    " (greatest(f.hi, %(since)s::timestamptz), %(cut)s::timestamptz),"
    " (%(cut)s::timestamptz, %(until)s::timestamptz)) AS v(lo, hi) WHERE v.lo < v.hi)"
)
"""The stretches `r` of the span a request reads from the five-minute rows of `source`: before and after the summed
hours, and the hour the end of the span cuts (from `cut`). No mark: the whole span."""
IN_DAYS = "d.minute = %(minute)s AND d.day BETWEEN %(first_day)s AND %(last_day)s"
"""The day rows `d` that hold hours of the span."""
DAY_AT = "(d.day - %(first_day)s::date) * 24 - %(shift)s"
"""The place of a day row's `h0` among the hours of the span; negative when the span begins later that day."""
SLOT_AT = "floor(extract(epoch FROM u.slot - %(since)s) / 3600)::int"
"""The place of a slot's hour among the hours of the span."""
LATE_IN = "u.slot >= %(since)s AND u.slot < %(cut)s"
"""The late rows `u` the day rows of the span lack."""
DAY = f"ARRAY[{', '.join(f'd.{name}' for name in COLUMNS)}]"
DAY_SUMS = f"ARRAY[{', '.join(f'sum(d.{name})::bigint' for name in COLUMNS)}]"
DAY_TEXT = f"concat_ws(',', {', '.join(f'd.{name}' for name in COLUMNS)})"
"""The 24 figures of a day row as an answer's JSON holds them (`Line`)."""
DAY_TOTAL = f"({' + '.join(f'd.{name}' for name in COLUMNS)})::bigint"
NO_USE = ",".join(["0"] * DAY_HOURS), 0
"""The text and the total of a day without use."""
NO_JIT = "SET LOCAL jit = off"
"""A chart's statement sums 24 columns, whose compilation would take longer than the read (the planner's estimate of the
stretches is a guess, so it may ask for one)."""


@dataclass(frozen=True)
class Span:
    """The hours of an answer: `count` of them from `since`, of which the first `whole` end by `until`."""

    since: datetime
    until: datetime
    minute: int
    count: int
    whole: int

    @property
    def start(self) -> datetime:
        """The full UTC hour of the span's first hour: its day is the first day row's, its hour the place in it."""
        return self.since.astimezone(UTC) - timedelta(minutes=self.minute)

    @property
    def params(self) -> dict[str, Any]:
        """The parameters the parts above name."""
        cut = self.since + self.whole * HOUR
        start = self.start
        # the last instant the day rows count for; a span of less than an hour reads its first day row and uses none
        end = max(cut.astimezone(UTC) - timedelta(minutes=self.minute, microseconds=1), start)
        return {
            "since": self.since,
            "until": self.until,
            "cut": cut,
            "minute": self.minute,
            "first_day": start.date(),
            "last_day": end.date(),
            "shift": start.hour,
        }

    def line(self) -> list[int]:
        """The tokens of a line without use: one 0 per hour."""
        return [0] * self.count

    def put(self, line: list[int], at: int, figures: Sequence[int]) -> None:
        """Add the figures of consecutive hours from the place `at` to a line: the one hour of a five-minute or late
        read, or the 24 of a day row, of which the hours before the span and from `whole` on do not count."""
        if len(figures) == 1:
            line[at] += figures[0]
            return
        first, last = max(at, 0), min(at + len(figures), self.whole)
        if first < last:
            line[first:last] = map(add, line[first:last], figures[first - at : last - at])


class Line:
    """The tokens per hour of one line of an answer, written as JSON text. A day whose hours all lie in the span keeps
    the text the database wrote (`DAY_TEXT`): the figures of 40 people over 90 days are 86,400 numbers, and reading,
    adding and writing them one by one held the hub's process for so long that six requests at once took more than 100
    ms. Only the days the span cuts and those a single hour is added to are read as numbers."""

    def __init__(self, span: Span) -> None:
        self.span, self.shift = span, span.start.hour
        self.days: dict[int, tuple[str, int]] = {}
        self.hours: dict[int, int] = defaultdict(int)

    def put(self, at: int, text: str, total: int) -> None:
        """The day row whose `h0` is at the place `at`: its figures (`DAY_TEXT`) and their sum (`DAY_TOTAL`)."""
        self.days[(at + self.shift) // DAY_HOURS] = text, total

    def add(self, at: int, tokens: int) -> None:
        """Tokens of the hour at the place `at`, of a five-minute or late read."""
        self.hours[at + self.shift] += tokens

    def _numbers(self) -> dict[int, list[int]]:
        """The figures of the days that are no whole day row, without the hours their day row does not count for."""
        whole, count = self.span.whole + self.shift, self.span.count + self.shift
        places = {*range(whole // DAY_HOURS, -(-count // DAY_HOURS)), *(at // DAY_HOURS for at in self.hours)}
        if self.shift:
            places.add(0)
        found = {}
        for place in places:
            figures = enumerate(self.days.get(place, NO_USE)[0].split(","), place * DAY_HOURS)
            found[place] = [int(text) if self.shift <= at < whole else 0 for at, text in figures]
        for at, tokens in self.hours.items():
            found[at // DAY_HOURS][at % DAY_HOURS] += tokens
        return found

    def written(self) -> tuple[str, int]:
        """The figure of every hour of the span, separated by commas, and their sum."""
        numbers, count = self._numbers(), self.span.count + self.shift
        texts, total = [], 0
        for place in range(-(-count // DAY_HOURS)):
            text, tokens = self.days.get(place, NO_USE)
            if place in numbers:
                first = place * DAY_HOURS
                figures = numbers[place][max(self.shift - first, 0) : count - first]
                text, tokens = ",".join(map(str, figures)), sum(figures)
            texts.append(text)
            total += tokens
        return ",".join(texts), total


def span_of(since: datetime, until: datetime, minute: int) -> Span:
    """The hours from `since`, the start of an hour that begins at `minute`, that begin before `until`."""
    length = until - since
    return Span(since, until, minute, -(-length // HOUR), length // HOUR)
