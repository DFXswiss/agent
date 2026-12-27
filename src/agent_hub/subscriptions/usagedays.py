"""The token use per hour in one row per day (ADR-2880, ADR-1191), from which the two bar charts "Token use per hour"
read a span of up to 92 days: `GET /v1/orgs/{org}/usage/hours` (`agent_hub.subscriptions.tokens`) and `GET
/v1/me/subscriptions/usage/hours` (`agent_hub.subscriptions.hours`).

**What is kept.** A day row holds the tokens of 24 hours in `h0` to `h23`, for one of the twelve minutes an hour of the
charts can begin at (`minute`, 0 to 55 in steps of 5: `h0` of `day` begins at that minute after midnight UTC), so an
hour of any viewer's clock is one stored figure. Four tables: per organization and person, per organization and access
kind (of `hub.token_usage`), per subscription and organization, per person, subscription and organization (of
`hub.subscription_usage`).

**Who writes them.** The job `subscriptions.sum_usage_days` alone (`step`), one finished UTC hour per transaction, of
the past before the hub serves `BACK_HOURS` at once, so no push waits for another one's sum. One row per source
(`hub.usage_day_fill`) names the summed hours: every slot from `folded_from` to `folded_to`. The job moves
`folded_to` forward as hours end and `folded_from` backward to the oldest stored slot (`fill_to`), and further back
when a slot older than that is written later (`_older`).
Before a hub serves a request, the job sums what is not summed yet, for a bounded time
(`agent_hub.subscriptions.jobs.start_usage_days`).

**A late row.** A write of a slot that is summed already adds only its difference as a row of `hub.token_usage_late` or
`hub.subscription_usage_late` (a trigger, for every writer; an insert, so it waits for no other push). The job moves
these rows into the day rows. A write of an hour that is not summed holds that hour's shared lock until it commits, and
the job sums an hour only under the exclusive one, which it only tries.

**What an answer reads** (`Span`, `BOUNDED`): the day rows, the five-minute rows of the hour the span's end cuts and of
the newest `RAW_HOURS` after the summed ones, and the oldest `LATE_READ` late rows. That one statement is bounded
whatever is stored, and it is all there is while the job keeps up. When the job left more of either, further bounded
statements read the rest (`rest`) in the same snapshot, so at the same moment. Only the past the job has still to sum is
never read: when it holds use of the answer, the answer says so (`WHOLE`, its field `prepared`, SUB-HOURS-PREPARED);
else its figures are those of the five-minute rows. How much the hub has left for somebody else changes no answer."""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Iterator, Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from operator import add
from typing import Any
from uuid import UUID

import psycopg

from agent_hub.subscriptions.shared import SERVING_KIND

Connection = psycopg.Connection[Any]

HOUR = timedelta(hours=1)
DAY_HOURS = 24
EPOCH = datetime(1970, 1, 1, tzinfo=UTC)
EPOCH_DAYS = 2_440_588
"""The days from the first one a time of PostgreSQL can name (4714-11-24 BC) to 1970-01-01."""
LATE_ROWS = 500
"""The late rows one step moves into the day rows."""
BACK_HOURS = 6
"""The hours of the past one step sums before the hub serves: a step writes each of its day rows once, not once per
hour (ADR-2880)."""
BESIDE_HOURS = 1
"""The hours of the past one step sums beside requests: a step of `BACK_HOURS` keeps a processor for so long that a
request beside it took more than 100 ms (ADR-2880)."""
EMPTY = 7 * DAY_HOURS * HOUR
"""The hours of the past one step passes over at once while no slot is stored in them: one very old slot, which a device
may report, would otherwise cost a step for each hour between it and the next one."""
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
    `drop` their removal once they are in the day rows; `first` its oldest slot; `before` its newest slot before an
    hour; `held` and `late_held`, for rows that go with their subscription, the statements that name these
    subscriptions, which the step holds until it ends."""

    name: str
    hour: str
    late: str
    oldest: str
    drop: str
    first: str
    before: str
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
    before="SELECT max(slot) FROM hub.token_usage WHERE slot < %(hour)s",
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
    # only a subscription that serves sessions has such rows (`agent_hub.subscriptions.outbox`): its oldest slot by the
    # primary key
    first=(
        "SELECT min(m.slot) FROM hub.credential c CROSS JOIN LATERAL (SELECT u.slot FROM hub.subscription_usage u"
        " WHERE u.credential_id = c.id ORDER BY u.slot LIMIT 1) m WHERE " + SERVING_KIND
    ),
    before=(
        "SELECT max(m.slot) FROM hub.credential c CROSS JOIN LATERAL (SELECT u.slot FROM hub.subscription_usage u"
        " WHERE u.credential_id = c.id AND u.slot < %(hour)s ORDER BY u.slot DESC LIMIT 1) m"
        " WHERE " + SERVING_KIND
    ),
    days=(
        Days("hub.subscription_usage_org_day", ("credential_id", "org_id")),
        Days("hub.subscription_usage_person_day", ("user_id", "credential_id", "org_id")),
    ),
    held=(
        f"SELECT c.id FROM hub.credential c WHERE {SERVING_KIND} AND EXISTS (SELECT 1"
        " FROM hub.subscription_usage u WHERE u.credential_id = c.id AND u.slot >= %(hour)s AND u.slot < %(next)s)"
    ),
    late_held="SELECT DISTINCT l.credential_id FROM hub.subscription_usage_late l WHERE l.id = ANY(%(ids)s)",
)
"""The rows of a subscription go with its record, also the day rows and the late rows. A deletion locks the record
first and then these rows, so a step takes the records' locks first as well (`HOLD`) and never waits in a circle with
one."""
SOURCES = (TOKEN_USAGE, SUBSCRIPTION_USAGE)

NO_DISK_WAIT = "SELECT set_config('synchronous_commit', 'off', true)"
"""The commit of a step and of a new mark does not wait for the disk: rows, late rows and mark change together, so a
crash of the database forgets the step as a whole and the job does it again."""
STATE = "SELECT folded_from, folded_to, fill_to FROM hub.usage_day_fill WHERE source = %(source)s"
ENTER = (
    "INSERT INTO hub.usage_day_fill (source, folded_from, folded_to, fill_to)"
    " VALUES (%(source)s, %(start)s, %(start)s, %(goal)s) ON CONFLICT (source) DO NOTHING"
)
ENTERS = "SELECT pg_try_advisory_xact_lock(hashtext('hub.usage_day_fill'), hashtext(%(source)s))"
"""The lock of the one that enters a source's mark: an insert waits for another one of the same key that is not
committed, so only its holder inserts, and nobody waits for it."""
LOCK = (
    "SELECT bool_and(pg_try_advisory_xact_lock(hashtext('hub.usage_day.' || %(source)s),"
    " (extract(epoch FROM h.hour) / 3600)::integer))"
    " FROM generate_series(%(hour)s::timestamptz, %(next)s::timestamptz - interval '1 hour', interval '1 hour')"
    " AS h(hour)"
)
"""The exclusive lock of each hour against its writers, whose trigger holds the shared one."""
HOLD = "SELECT id FROM hub.credential WHERE id = ANY(%(wanted)s) ORDER BY id FOR KEY SHARE SKIP LOCKED"
"""Keep the subscriptions of a step until it ends; one that a request changes or deletes now is left out."""
FORWARD = "UPDATE hub.usage_day_fill SET folded_to = %(next)s WHERE source = %(source)s"
BACKWARD = "UPDATE hub.usage_day_fill SET folded_from = %(hour)s WHERE source = %(source)s"
OLDER = "UPDATE hub.usage_day_fill SET fill_to = %(goal)s WHERE source = %(source)s"


def _sum(days: Days, rows: str) -> str:
    """Add the rows of the statement `rows` to the day rows of `days`: each slot to its hour for each of the twelve
    minutes. In the order of the minute first, so the rows a request reads of a day lie side by side. The minutes are
    counted in whole numbers from the first day a time can name (`EPOCH_DAYS`), not from 1970: the division of SQL cuts
    toward zero and its remainder has the sign of the dividend, so a time before the origin would fall into the wrong
    hour and day. The hours are summed before they are spread over the 24 columns, so no row's time is computed once per
    column."""
    keys = ", ".join(days.keys)
    named = {place: ", ".join(f"{place}.{key}" for key in days.keys) for place in "hr"}
    figures = ", ".join(
        f"coalesce(sum(h.tokens) FILTER (WHERE h.hour = {hour}), 0)::bigint" for hour in range(DAY_HOURS)
    )
    added = ", ".join(f"{name} = t.{name} + EXCLUDED.{name}" for name in COLUMNS)
    order = ", ".join(str(place + 3) for place in range(len(days.keys)))
    counted = "(r.at - g.minute) / 60"
    return (
        f"INSERT INTO {days.table} AS t (minute, day, {keys}, {', '.join(COLUMNS)})"
        f" SELECT h.minute, date '1970-01-01' + h.day, {named['h']},"
        f" {figures} FROM (SELECT g.minute, {counted} AS counted, {named['r']},"
        f" ({counted} / 24)::int - {EPOCH_DAYS} AS day, ({counted} %% 24)::int AS hour, sum(r.tokens) AS tokens"
        f" FROM (SELECT {keys}, extract(epoch FROM slot)::bigint / 60 + {EPOCH_DAYS * DAY_HOURS * 60} AS at,"
        f" sum(tokens) AS tokens FROM ({rows}) s WHERE tokens <> 0 GROUP BY {keys}, slot) r"
        f" CROSS JOIN generate_series(0, 55, 5) AS g(minute) GROUP BY 1, 2, {order}) h"
        f" GROUP BY 1, 2, {order} ORDER BY 1, 2, {order}"
        f" ON CONFLICT ({keys}, minute, day) DO UPDATE SET {added}"
    )


HOUR_SUMS = {source.name: tuple(_sum(days, source.hour) for days in source.days) for source in SOURCES}
LATE_SUMS = {source.name: tuple(_sum(days, source.late) for days in source.days) for source in SOURCES}


def hour_of(at: datetime) -> datetime:
    """The start of the UTC hour of `at`."""
    return at.astimezone(UTC).replace(minute=0, second=0, microsecond=0)


def enter(connection: Connection, source: Source, now: datetime) -> bool:
    """Write the source's mark when it is missing: no hour is summed, the hour of now is where both directions begin,
    and the hour of the oldest stored slot is where the past ends. It waits for nobody: false when another hub process
    enters the mark right now, true when it is there."""
    if connection.execute(STATE, {"source": source.name}).fetchone() is not None:
        return True
    free = connection.execute(ENTERS, {"source": source.name}).fetchone()
    if free is None or not free[0]:
        return False
    start = hour_of(now)
    row = connection.execute(source.first).fetchone()
    first = None if row is None else row[0]
    goal = start if first is None else min(start, hour_of(first))
    connection.execute(NO_DISK_WAIT)
    connection.execute(ENTER, {"source": source.name, "start": start, "goal": goal})
    return True


def _held(connection: Connection, statement: str | None, params: Mapping[str, Any]) -> list[UUID] | None:
    """The subscriptions `statement` names, held until the step ends (`HOLD`); None when one of them is not free."""
    if statement is None:
        return []
    wanted = [row[0] for row in connection.execute(statement, params).fetchall()]
    held = [row[0] for row in connection.execute(HOLD, {"wanted": wanted}).fetchall()]
    return held if len(held) == len(wanted) else None


def _late(connection: Connection, source: Source) -> bool | None:
    """Move the oldest late rows into the day rows; false when there is none, None when a subscription of them is not
    free."""
    found = connection.execute(source.oldest).fetchall()
    if not found:
        return False
    params = {"ids": [row[0] for row in found]}
    if _held(connection, source.late_held, params) is None:
        return None
    for statement in LATE_SUMS[source.name]:
        connection.execute(statement, params)
    connection.execute(source.drop, params)
    return True


def _hours(connection: Connection, source: Source, hour: datetime, end: datetime, move: str) -> bool:
    """Sum the hours from `hour` to `end` from their five-minute rows and move the mark over them (`move`); false when a
    writer holds one of the hours or a request one of their subscriptions now."""
    params: dict[str, Any] = {"source": source.name, "hour": hour, "next": end}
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


def _older(connection: Connection, source: Source, goal: datetime) -> datetime:
    """Where the past ends once it is summed down to `goal`: further back when a slot older than that was written since,
    so no request reads it from the five-minute rows for good."""
    row = connection.execute(source.first).fetchone()
    if row is None or row[0] is None or row[0] >= goal:
        return goal
    goal = hour_of(row[0])
    connection.execute(OLDER, {"source": source.name, "goal": goal})
    return goal


def _back(connection: Connection, source: Source, folded_from: datetime, goal: datetime, back: int) -> datetime:
    """Where the next step of the past ends: `back` hours before `folded_from`, or `EMPTY` before it when no slot is
    stored there. The step sums what it finds under its locks all the same, so a slot written meanwhile counts."""
    if folded_from - goal > EMPTY:
        row = connection.execute(source.before, {"hour": folded_from}).fetchone()
        if row is None or row[0] is None or row[0] < folded_from - EMPTY:
            return folded_from - EMPTY
    return folded_from - min(back * HOUR, folded_from - goal)


def step(connection: Connection, source: Source, now: datetime, back: int = BACK_HOURS) -> bool | None:
    """One step of the job, in its own transaction: the late rows, else the next hour that ended, else the next `back`
    hours of the past; true when it moved one of them, false when nothing is left. It waits for nobody: None when
    something is left that is not free now, as a writer holds an hour, a request one of its subscriptions or another hub
    process the mark - the caller tries again, soon (`agent_hub.subscriptions.jobs`)."""
    connection.execute(NO_DISK_WAIT)
    connection.execute(NO_JIT)
    row = connection.execute(f"{STATE} FOR UPDATE SKIP LOCKED", {"source": source.name}).fetchone()
    if row is None:
        return None
    folded_from, folded_to, goal = row
    late = _late(connection, source)
    if late:
        return True
    held = late is None
    if folded_to + HOUR <= now:
        if _hours(connection, source, folded_to, folded_to + HOUR, FORWARD):
            return True
        held = True
    if folded_from <= goal:
        goal = _older(connection, source, goal)
    if folded_from > goal:
        if _hours(connection, source, _back(connection, source, folded_from, goal, back), folded_from, BACKWARD):
            return True
        held = True
    return None if held else False


RAW_HOURS = 3
"""The hours after the summed ones a statement takes from the five-minute rows at most (`BOUNDED`, `rest`). The job sums
each hour within seconds of its end, so there is one of them; the others are for a job that is late (ADR-2880)."""
LATE_READ = 1000
"""The late rows an answer's first statement takes at most (`BOUNDED`): two steps of the job (`LATE_ROWS`), which moves
them every second."""
LATE_PAGE = 10_000
"""The late rows each further statement takes at most (`rest`)."""
BOUNDED = (
    "f AS MATERIALIZED (SELECT coalesce(min(folded_from), 'infinity'::timestamptz) AS lo,"
    " coalesce(min(folded_to), 'infinity'::timestamptz) AS hi,"
    " coalesce(min(fill_to), 'infinity'::timestamptz) AS goal FROM hub.usage_day_fill WHERE source = '{source}'),"
    " r AS MATERIALIZED (SELECT v.begins, greatest(v.begins, v.newest - interval"
    f" '{RAW_HOURS} hours') AS lo, v.hi FROM f CROSS JOIN LATERAL (VALUES"
    " (greatest(f.hi, %(since)s::timestamptz), %(newest)s::timestamptz, %(cut)s::timestamptz),"
    " (%(cut)s::timestamptz, '-infinity'::timestamptz, %(until)s::timestamptz)) AS v(begins, newest, hi)"
    " WHERE v.begins < v.hi),"
    f" l AS MATERIALIZED (SELECT * FROM hub.{{source}}_late ORDER BY id LIMIT {LATE_READ})"
)
"""The stretches `r` of the span an answer's first statement reads from the five-minute rows of `source`, bounded in
every state: of the hours after the summed ones the newest `RAW_HOURS` up to `newest`, the hour the end of the span cuts
(from `cut`), and nothing of the past, which the job sums (without a mark nothing is summed, and all of the span is
past); `l`: the oldest late rows. What this leaves out names `WHOLE`."""
WHOLE = (
    "ARRAY[(SELECT greatest(f.goal, %(since)s::timestamptz) >= least(f.lo, %(cut)s::timestamptz)"
    " AND NOT coalesce({first} < least(f.goal, %(cut)s::timestamptz), false) FROM f)::int::bigint,"
    " (SELECT extract(epoch FROM r.begins)::bigint FROM r WHERE r.lo > r.begins),"
    f" (SELECT max(l.id) FROM l HAVING count(*) = {LATE_READ})]"
)
"""What the first statement leaves out, of the same moment as its figures (`Left`): 1 when no slot of the span lies in
the past that is not summed, else 0, which ends by itself; where the hours after the summed ones begin when it did not
read them all, else null; the last late row it read when there may be more, else null. `rest` reads the last two.
`first`: the asker's first slot of the span, by an index, which tells whether there is use older than the past the job
knows: most spans begin before the use does, and nothing is missing there."""
Left = tuple[int, int | None, int | None]
SNAPSHOT = "SET TRANSACTION ISOLATION LEVEL REPEATABLE READ"
"""The first statement of an answer's transaction: all of its statements read one moment, so a late row or an hour the
job sums between two of them counts once. The answer writes nothing, so nothing can fail for it."""
AFTER = "u.slot >= %(begins)s AND u.slot < %(ends)s"
"""The five-minute rows `u` of one step of the hours after the summed ones (`rest`)."""
PAGE = "l AS MATERIALIZED (SELECT * FROM hub.{source}_late WHERE id > %(after)s AND id <= %(last)s)"
"""The late rows `l` of one page (`rest`)."""
PAGE_END = "SELECT max(p.id) FROM (SELECT id FROM hub.{source}_late WHERE id > %(after)s ORDER BY id LIMIT %(count)s) p"
"""The last late row of the page after the one `after`; null when there is none."""


@dataclass(frozen=True)
class Rest:
    """The statements of an answer for what its first one leaves out (`rest`), which count by the same rule as that one:
    `after` the five-minute rows of a step (`AFTER`), `late` the late rows of a page (`PAGE`)."""

    source: str
    after: str
    late: str


def rest(connection: Connection, reads: Rest, params: Mapping[str, Any], left: Left) -> Iterator[Any]:
    """The rows of what an answer's first statement left out (`WHOLE`), in statements that are each bounded: `RAW_HOURS`
    of the hours after the summed ones, `LATE_PAGE` late rows. Nothing while the job keeps up."""
    _past, begins, last = left
    if begins is not None:
        at, end = EPOCH + timedelta(seconds=begins), params["newest"] - RAW_HOURS * HOUR
        while at < end:
            ends = min(at + RAW_HOURS * HOUR, end)
            yield from connection.execute(reads.after, {**params, "begins": at, "ends": ends}).fetchall()
            at = ends
    while last is not None:
        after = last
        page = {"after": after, "count": LATE_PAGE}
        row = connection.execute(PAGE_END.format(source=reads.source), page).fetchone()
        last = None if row is None else row[0]
        if last is not None:
            yield from connection.execute(reads.late, {**params, "after": after, "last": last}).fetchall()


IN_DAYS = "d.minute = %(minute)s AND d.day BETWEEN %(first_day)s AND %(last_day)s"
"""The day rows `d` that hold hours of the span."""
DAY_AT = "(d.day - %(first_day)s::date) * 24 - %(shift)s"
"""The place of a day row's `h0` among the hours of the span; negative when the span begins later that day."""
SLOT_AT = "floor(extract(epoch FROM u.slot - %(since)s) / 3600)::int"
"""The place of a slot's hour among the hours of the span."""
LATE_IN = "u.slot >= %(since)s AND u.slot < %(cut)s"
"""The late rows `u` the day rows of the span lack."""
DAY_SUMS = f"ARRAY[{', '.join(f'sum(d.{name})::bigint' for name in COLUMNS)}]"
DAY_TEXT = f"concat_ws(',', {', '.join(f'd.{name}' for name in COLUMNS)})"
"""The 24 figures of a day row as an answer's JSON holds them (`Line`)."""
DAY_TOTAL = f"({' + '.join(f'd.{name}' for name in COLUMNS)})"
DAYS = f"array_agg(({DAY_AT})::bigint), string_agg({DAY_TEXT}, ';'), sum({DAY_TOTAL})::bigint"
"""The day rows of one line: the place of each one's `h0`, their figures in the same order, their sum (`Line.put`)."""
NO_USE = ",".join(["0"] * DAY_HOURS)
"""The text of a day without use."""
NO_JIT = "SET LOCAL jit = off"
"""A chart's statement and a step's sum 24 columns, whose compilation would take longer than the rest (the planner's
estimate of the rows is a guess, so it may ask for one)."""


@dataclass(frozen=True)
class Span:
    """The hours of an answer: `count` of them from `since`, of which the first `whole` end by `until`; `now` the time
    of the request, where a bounded read begins (`BOUNDED`; None: the span does not end after it)."""

    since: datetime
    until: datetime
    minute: int
    count: int
    whole: int
    now: datetime | None = None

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
        # (before the earliest time there is no instant to name)
        end = cut.astimezone(UTC) - timedelta(minutes=self.minute, microseconds=1) if self.whole else start
        return {
            "since": self.since,
            "until": self.until,
            "cut": cut,
            # a span may end after now, where no slot is: the newest hours of the use are those before now
            "newest": cut if self.now is None else min(cut, self.now),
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
        self.days: dict[int, str] = {}
        self.total = 0
        self.hours: dict[int, int] = defaultdict(int)

    def put(self, places: Sequence[int], texts: str, total: int) -> None:
        """The day rows of the line (`DAYS`)."""
        self.days = {(at + self.shift) // DAY_HOURS: text for at, text in zip(places, texts.split(";"), strict=True)}
        self.total = total

    def add(self, at: int, tokens: int) -> None:
        """Tokens of the hour at the place `at`, of a five-minute or late read."""
        self.hours[at + self.shift] += tokens

    def written(self) -> tuple[str, int]:
        """The figure of every hour of the span, separated by commas, and their sum."""
        whole, count = self.span.whole + self.shift, self.span.count + self.shift
        days = -(-count // DAY_HOURS)
        texts, total = [self.days.get(place, NO_USE) for place in range(days)], self.total
        # the days that are no whole day row, without the hours their day row does not count for
        places = {*range(whole // DAY_HOURS, days), *(at // DAY_HOURS for at in self.hours)}
        if self.shift:
            places.add(0)
        for place in places:
            first = place * DAY_HOURS
            stored = [int(text) for text in texts[place].split(",")]
            figures = [
                (tokens if self.shift <= at < whole else 0) + self.hours.get(at, 0)
                for at, tokens in enumerate(stored, first)
            ][max(self.shift - first, 0) : count - first]
            texts[place] = ",".join(map(str, figures))
            total += sum(figures) - sum(stored)
        return ",".join(texts), total


def span_of(since: datetime, until: datetime, minute: int, now: datetime | None = None) -> Span:
    """The hours from `since`, the start of an hour that begins at `minute`, that begin before `until`."""
    length = until - since
    return Span(since, until, minute, -(-length // HOUR), length // HOUR, now)
