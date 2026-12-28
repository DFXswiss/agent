"""The computed costs the hub keeps summed per UTC day (ADR-1010 section 4a; ADR-1191).

A session with a VM writes five rows of `hub.cost_hour` per hour: 25 sessions around the clock are 276,000 rows in the
longest span of 92 days, more than a request can sum within 100 ms. The hub keeps the sums of whole days (migration
`20261226115850_cost_day`):

- **Write.** Statement triggers on `hub.cost_hour` insert the difference each statement makes into `hub.cost_day_delta`,
  in the same transaction and for every writer. They only insert, so no writer waits for another one.
- **Fold** (`fold`). The job `costs.days` (`run`), the only writer of the sums, moves the differences into them: per
  type (`hub.cost_day`), per task (`hub.cost_day_task`, `hub.cost_day_task_hours`) and the tokens per session, per
  model and per task and model (`hub.cost_day_session`, `hub.cost_day_model`, `hub.cost_day_task_model`). One statement
  deletes the differences and adds them, so a snapshot sees either a difference or the sums that took it in.
- **Read** (`ROWS`, `per_task`, `per_bucket`, `tokens_per_task`, `tokens_per_model`, `token_buckets`, `params`). A
  request sums the kept rows of the whole UTC days of its span, the differences of these days not folded yet, and the
  hour rows of the hours before the first and after the last whole day (`ROWS`). Every amount is the sum of the hour
  rows' amounts, each rounded once as `prices.AMOUNT_SQL` does, so the answer is that of the hour rows. `source`
  chooses in the request's snapshot: the hour rows alone (`HOURS`) while the organization is `building`, for hour
  buckets (at most 7 days) and for a span without a whole UTC day, else the sums.
- **Backfill, check and repair** (`step`). One organization and day per transaction: while an organization is
  `building`, the day's sums are written anew from its hour rows (`_REBUILD`), after its last day it is `ready`; a
  `ready` one is compared with its hour rows once per `CHECK_INTERVAL`, and a difference is logged (`costs.day_drift`),
  counted (`hub.cost_day_org.drifts`) and repaired by the same rebuild.

A rebuild needs no lock of a writer's row. In one snapshot, the hour rows of the day minus the differences of the day
not folded yet are what the sums must hold: whatever is written beside it leaves its own difference, which a later fold
adds. Fold and rebuild exclude each other by the job's advisory lock.

An hour row that holds nothing (quantity and value 0; no writer adds one) is no row in the kept sums. A sum that falls
to zero stays a row with zero.
"""

from __future__ import annotations

import logging
import math
import time
from collections.abc import Callable, Mapping, Sequence
from datetime import UTC, date, datetime, timedelta
from typing import Any
from uuid import UUID

import psycopg

from agent_hub.consumption import prices
from agent_hub.costs.periods import HOUR, Span
from agent_hub.db.pool import transaction

LOG = logging.getLogger("agent_hub.costs.kept")
Connection = psycopg.Connection[Any]
DAY = timedelta(days=1)
DAY_HOURS = 24
COMPUTED = ("tokens", "vcpu", "memory", "disk", "mac", "egress")
"""The types of the computed costs, in the order of `hub.cost_day_task_hours.amount`; stored rows rely on it."""
SOURCES = (*COMPUTED, "held")
"""The types of the hour rows."""
INTERVAL_SECONDS = 10.0
"""The time between two passes of the job (as `monitoring.session_counts`)."""
FOLD_ROWS = 500
"""The differences one fold moves at most."""
PASS_STEPS = 200
"""The steps of the backfill or the check in one pass at most."""
PAUSE_SECONDS = 0.05
"""The pause after each step: the job runs in the hub's process beside its requests (as `subscriptions.fill_steps`)."""
CHECK_INTERVAL = timedelta(hours=24)
"""How often the sums of a `ready` organization are compared with its hour rows."""
BUILDING, READY = "building", "ready"

# --- the read ---

_SAFE_MICRO_USD = 10**11
AMOUNT = (
    f"CASE WHEN r.quantity * p.rate < {_SAFE_MICRO_USD} AND p.resource = r.source"
    " AND abs(r.quantity * p.rate - floor(r.quantity * p.rate) - 0.5) > 0.001"
    f" THEN floor(r.quantity * p.rate + 0.5)::bigint ELSE {prices.AMOUNT_SQL} END"
)
"""`prices.AMOUNT_SQL` of the hour row `r`, computed in `double precision` where that rounds to the same micro-USD: the
product of the quantity and the price's `rate` (micro-USD per recorded unit) carries a relative error of a few 2^-53,
below 0.0001 for a product below `_SAFE_MICRO_USD`, so it rounds as the exact value when it lies further than 0.001 from
the half. Every other row takes the exact expression. No price: null, as there. `numeric` alone took 24 ms for 72 000
rows, this 9 ms."""
RATES_PER_UNIT = (
    "(SELECT m.id, m.resource, m.price_pico_usd, m.price_pico_usd::float8 / (1000000::float8 * (CASE m.resource "
    + " ".join(f"WHEN '{resource}' THEN {divisor}::float8" for resource, divisor in prices.DIVISORS.items())
    + " END)) AS rate FROM hub.market_price m)"
)
"""The market prices with their `rate` (`AMOUNT`)."""
SUM = "hub.sum_bigint"
"""The aggregate of the whole numbers these reads sum (migration `20261226115850_cost_day`): exact, 0 without a
value."""
HOURS, DAYS = "hours", "days"
"""Where the computed costs are read: from the hour rows alone, or from the kept sums with the span's edges."""
_BUCKET = "width_bucket(r.hour, %(edges)s::timestamptz[]) - 1 AS b"
_COLUMNS = "r.session_id, r.task_id, r.source, r.model_id, r.quantity, r.spread"


def _hour_rows(*spans: tuple[str, str]) -> str:
    """The hour rows between each pair of parameters, with their bucket and amount."""
    found = " UNION ALL ".join(
        "SELECT c.session_id, c.task_id, c.source, c.model_id, c.quantity, c.spread, c.hour, c.price_id,"
        " c.value_micro_usd, c.source AS resource FROM hub.cost_hour c{of} WHERE c.org_id = %(org)s"
        f" AND c.hour >= %({start})s AND c.hour < %({end})s{{also}}"
        for start, end in spans
    )
    return (
        f"SELECT {_COLUMNS}, {_BUCKET}, CASE WHEN r.source = 'tokens' THEN r.value_micro_usd WHEN r.source = 'held'"
        f" THEN 0 ELSE {AMOUNT} END AS amount, CASE WHEN p.id IS NULL AND r.source NOT IN ('tokens', 'held')"
        f" THEN r.quantity END AS unpriced FROM ({found}) r LEFT JOIN {RATES_PER_UNIT} p ON p.id = r.price_id"
    )


ROWS = {
    HOURS: _hour_rows(("start", "end")),
    DAYS: (
        _hour_rows(("start", "whole_from"), ("whole_to", "end"))
        + f" UNION ALL SELECT {_COLUMNS}, {_BUCKET}, r.amount, r.unpriced"
        " FROM (SELECT c.* FROM hub.cost_day_delta c{of} WHERE c.org_id = %(org)s AND c.hour >= %(whole_from)s"
        " AND c.hour < %(whole_to)s{also}) r"
    ),
}
"""The rows a request sums itself: `session_id`, `task_id`, `source`, `model_id`, `quantity`, `spread`, the bucket `b`,
the `amount` in micro-USD (`tokens` their stored value, `held` 0, null without a price) and the quantity without a
price (`unpriced`), `{of}` a join and `{also}` a further condition on the stored row `c`. `HOURS`: every hour row of the
span; `DAYS`: those of the span's edges and the differences of its whole days, beside the kept sums (`_WHOLE`)."""
_WHOLE = "c.org_id = %(org)s AND c.day >= %(day_from)s AND c.day < %(day_to)s"
"""The kept rows `c` of the span's whole days."""
_PIECES = (
    "unnest(%(p_day)s::date[], %(p_since)s::int[], %(p_until)s::int[], %(p_bucket)s::int[]) AS p(day, since, until, b)"
)
"""The whole days of the span cut at the starts of its buckets (`pieces`)."""
TASKS = {
    HOURS: (
        "SELECT c.task_id FROM hub.cost_hour c WHERE c.org_id = %(org)s AND c.hour >= %(start)s AND c.hour < %(end)s"
    ),
    DAYS: (
        f"SELECT c.task_id FROM hub.cost_day_task c WHERE {_WHOLE} UNION ALL SELECT r.task_id FROM"
        f" ({ROWS[DAYS].format(of='', also='')}) r"
    ),
}
"""The tasks with a computed cost in the span: what a person's tasks are looked up among."""
_TOKENS = " AND c.source = 'tokens'"
TOKEN_ROWS = {source: rows.format(of="", also=_TOKENS) for source, rows in ROWS.items()}
"""`ROWS` of the tokens alone (the AI value overview)."""
_WAITING = (
    "SELECT d.session_id FROM hub.cost_day_delta d WHERE d.org_id = %(org)s AND d.hour >= %(whole_from)s"
    " AND d.hour < %(whole_to)s AND d.source = 'tokens'"
)
_WITH_TOKENS = (
    "SELECT c.session_id FROM hub.cost_hour c WHERE c.org_id = %(org)s AND c.hour >= %({start})s AND c.hour < %({end})s"
    " AND c.source = 'tokens'"
)
TOKEN_SESSIONS = {
    HOURS: f"{_WITH_TOKENS.format(start='start', end='end')} GROUP BY c.session_id",
    DAYS: (
        f"{_WITH_TOKENS.format(start='start', end='whole_from')}"
        f" UNION ALL {_WITH_TOKENS.format(start='whole_to', end='end')}"
        f" UNION ALL SELECT c.session_id FROM hub.cost_day_session c WHERE {_WHOLE} AND (c.tokens > 0 OR c.value > 0)"
        f" AND c.session_id NOT IN ({_WAITING}) UNION ALL SELECT t.session_id FROM"
        f" (SELECT c.session_id, c.tokens, c.value FROM hub.cost_day_session c JOIN ({_WAITING} GROUP BY 1) w"
        f" ON w.session_id = c.session_id WHERE {_WHOLE}"
        " UNION ALL SELECT c.session_id, c.quantity, c.amount FROM hub.cost_day_delta c"
        f" WHERE c.org_id = %(org)s AND c.hour >= %(whole_from)s AND c.hour < %(whole_to)s{_TOKENS}) t"
        f" GROUP BY t.session_id HAVING {SUM}(t.tokens) > 0 OR {SUM}(t.value) > 0"
    ),
}
"""The sessions with tokens in the span, of `DAYS` possibly more than once: grouping them first cost more than looking
one up twice. Only the sums of a session with differences not folded yet are added up, because these may take the last
of its tokens away."""


def _cut(array: str) -> str:
    """SQL: the sum of the piece `p` of a day of the running sums `array`."""
    return f"({array}[p.until] - CASE WHEN p.since = 0 THEN 0 ELSE {array}[p.since] END)"


_PER_TASK = (
    f"task_id, {SUM}(amount) AS amount, "
    + ", ".join(f"{SUM}(c_{source}) AS c_{source}" for source in COMPUTED)
    + f", {SUM}(held) AS held, {SUM}(tokens) AS tokens"
)


def per_task(of: str = "") -> str:
    """SQL: the kept sums and the rows of `cost` (`ROWS[DAYS]`) per task, split by type."""
    split = ", ".join(f"c.amount_{source} AS c_{source}" for source in COMPUTED)
    own = ", ".join(f"CASE WHEN r.source = '{source}' THEN r.amount END" for source in COMPUTED)
    return (
        f"SELECT {_PER_TASK} FROM (SELECT c.task_id, {' + '.join(f'c.amount_{one}' for one in COMPUTED)} AS amount,"
        f" {split}, c.quantity_held AS held, c.quantity_tokens AS tokens FROM hub.cost_day_task c{of} WHERE {_WHOLE}"
        f" UNION ALL SELECT r.task_id, r.amount, {own}, CASE WHEN r.source = 'held' THEN r.quantity END,"
        " CASE WHEN r.source = 'tokens' THEN r.quantity END FROM cost r) s GROUP BY task_id"
    )


_OWN_BUCKETS = (
    "SELECT r.b, r.source, r.amount, r.quantity, r.unpriced, CASE WHEN r.spread THEN r.amount END AS spread FROM cost r"
)
_ORG_BUCKETS = (
    f"SELECT p.b, c.source, {_cut('c.amount')} AS amount, {_cut('c.quantity')} AS quantity,"
    f" CASE WHEN p.since = 0 THEN c.unpriced END AS unpriced, CASE WHEN c.spread THEN {_cut('c.amount')} END AS spread"
    f" FROM hub.cost_day c JOIN {_PIECES} ON p.day = c.day WHERE {_WHOLE}"
)


_OF_PART = " AND (SELECT EXISTS (SELECT 1 FROM part)) AND (c.task_id IN (SELECT m.task_id FROM part m)) IS TRUE"
"""A condition with `IS TRUE` and no join: the planner cannot know how few tasks `part` holds and hashed the wide kept
rows instead (25 MB for 20 475 rows of `hub.cost_day_task_hours`, new memory from the system on every request). This way
it always hashes the task IDs of `part` once and tests each kept row where it lies; with an empty `part` (one person has
every task) it reads none of them."""
_SIGN = "(CASE WHEN side.most THEN -1 ELSE 1 END)"


def _person_buckets() -> str:
    """The buckets of a person's tasks, of whichever tasks are fewer (`read._MINE`: `part` holds them, `side.most` says
    that they are the others'): the sums of the person's tasks, or those of the organization minus those of the others'
    tasks, which is the same number because every sum is one of whole numbers. A person with every task of the
    organization costs no more than one with a few.

    The sums of the tasks: the day's sums in the bucket the UTC day ends in, and of a day with the start of a bucket
    inside it the amounts before that hour moved to the bucket before (`hub.cost_day_task_hours`). Of the quantities and
    of the amount of back-filled hours only the sum over all buckets is right, which is all a reader takes of them; the
    latter is one number for all types and stands with the first one."""
    sums = ", ".join(f"{_SIGN} * {SUM}(c.{name}) AS {name}" for name in _SUMS["cost_day_task"][1])
    days = ", ".join(
        f"('{source}', {f'w.amount_{source}' if source in COMPUTED else '0'}, w.quantity_{source},"
        f" {f'w.unpriced_{source}' if source in prices.PRICED else '0'},"
        f" {'w.amount_spread' if source == COMPUTED[0] else 'NULL'})"
        for source in SOURCES
    )
    before = ", ".join(
        f"{_SIGN} * {SUM}(c.amount[{place * DAY_HOURS} + p.until]) AS a{place}" for place in range(len(COMPUTED))
    )
    moved = ", ".join(
        f"(w.b, '{source}', w.a{place}), (w.b + 1, '{source}', -w.a{place})" for place, source in enumerate(COMPUTED)
    )
    return (
        f"{_ORG_BUCKETS} AND (SELECT side.most FROM side)"
        " UNION ALL SELECT w.b, v.source, v.amount, v.quantity, v.unpriced, v.spread"
        f" FROM (SELECT p.b, {sums} FROM hub.cost_day_task c JOIN {_PIECES}"
        f" ON p.day = c.day AND p.until = {DAY_HOURS} CROSS JOIN side WHERE {_WHOLE}{_OF_PART}"
        f" GROUP BY p.b, side.most) w CROSS JOIN LATERAL (VALUES {days})"
        " AS v(source, amount, quantity, unpriced, spread)"
        f" UNION ALL SELECT v.b, v.source, v.amount, 0, NULL, NULL FROM (SELECT p.b, {before}"
        f" FROM hub.cost_day_task_hours c JOIN {_PIECES} ON p.day = c.day AND p.until < {DAY_HOURS}"
        f" CROSS JOIN side WHERE {_WHOLE}{_OF_PART} GROUP BY p.b, side.most) w"
        f" CROSS JOIN LATERAL (VALUES {moved}) AS v(b, source, amount)"
    )


def per_bucket(*, person: bool = False) -> str:
    """SQL: the kept sums and the rows of `cost` per bucket and type: `b`, `source`, `amount`, `quantity`, `unpriced`,
    `spread` (the amount of back-filled hours); with `person` those of a person's tasks (`_person_buckets`)."""
    kept = _person_buckets() if person else _ORG_BUCKETS
    return (
        f"SELECT b, source, {SUM}(amount) AS amount, {SUM}(quantity) AS quantity, {SUM}(unpriced) AS unpriced,"
        f" {SUM}(spread) AS spread FROM ({kept} UNION ALL {_OWN_BUCKETS}) s GROUP BY b, source"
    )


_TOKENS_OF_ROWS = "r.quantity, r.amount FROM {relation} r WHERE r.source = 'tokens'"
_TOKENS_SUMMED = f"{SUM}(tokens) AS tokens, {SUM}(value) AS value"
_WITH_CONSUMPTION = f"HAVING {SUM}(tokens) > 0 OR {SUM}(value) > 0"


def tokens_per_task(relation: str) -> str:
    """SQL: the kept tokens and their value and those of the rows of `relation` per task with a consumption."""
    return (
        f"SELECT task_id, {_TOKENS_SUMMED} FROM (SELECT c.task_id, c.quantity_tokens AS tokens,"
        f" c.amount_tokens AS value FROM hub.cost_day_task c WHERE {_WHOLE} UNION ALL"
        f" SELECT r.task_id, {_TOKENS_OF_ROWS.format(relation=relation)}) s GROUP BY task_id {_WITH_CONSUMPTION}"
    )


def tokens_per_model(relation: str, *, person: bool = False) -> str:
    """SQL: the kept tokens and their value and those of the rows of `relation` per model with a consumption; with
    `person` those of a person's tasks, of whichever tasks are fewer (`_person_buckets`)."""
    all_of_org = f"SELECT c.model_id, c.tokens, c.value FROM hub.cost_day_model c WHERE {_WHOLE}"
    kept = all_of_org
    if person:
        kept = (
            f"{all_of_org} AND (SELECT side.most FROM side) UNION ALL SELECT c.model_id, {_SIGN} * c.tokens,"
            f" {_SIGN} * c.value FROM hub.cost_day_task_model c CROSS JOIN side WHERE {_WHOLE}{_OF_PART}"
        )
    return (
        f"SELECT model_id, {_TOKENS_SUMMED} FROM ({kept} UNION ALL"
        f" SELECT r.model_id, {_TOKENS_OF_ROWS.format(relation=relation)}) s GROUP BY model_id {_WITH_CONSUMPTION}"
    )


def token_buckets(relation: str) -> str:
    """SQL: the kept tokens and their value and those of the rows of `relation` per bucket, the back-filled ones also
    apart (`spread_tokens`, `spread_api`)."""
    return (
        f"SELECT b, {SUM}(tokens) AS tokens, {SUM}(api) AS api, {SUM}(tokens) FILTER (WHERE spread) AS spread_tokens,"
        f" {SUM}(api) FILTER (WHERE spread) AS spread_api FROM (SELECT p.b, c.spread, {_cut('c.quantity')} AS tokens,"
        f" {_cut('c.amount')} AS api FROM hub.cost_day c JOIN {_PIECES} ON p.day = c.day WHERE {_WHOLE}{_TOKENS}"
        f" UNION ALL SELECT r.b, r.spread, r.quantity, r.amount FROM {relation} r) s GROUP BY b"
    )


_ASKED: set[UUID] = set()
"""The organizations whose costs were read in this process while they were `building`: the backfill takes them first
(`_TAKE`). The job runs in the hub's process beside the requests, so a read writes nothing for it; a restart forgets
them until the next read, which only changes the order."""


def source(connection: Connection, org: UUID, span: Span) -> str:
    """Where a request reads the organization's computed costs of the span in its snapshot (module docstring); one that
    is `building` is remembered for the backfill (`_ASKED`)."""
    first, last = whole_days(span)
    if span.bucket == "hour" or first == last:
        return HOURS
    found = connection.execute("SELECT state FROM hub.cost_day_org WHERE org_id = %s", (org,)).fetchone()
    if found is None or found[0] == READY:
        return DAYS
    _ASKED.add(org)
    return HOURS


def whole_days(span: Span) -> tuple[datetime, datetime]:
    """The first and the last UTC midnight of the span, between which its whole days lie; its end twice without one."""
    first = datetime.fromtimestamp(math.ceil(span.start.timestamp() / 86_400) * 86_400, UTC)
    last = datetime.fromtimestamp(math.floor(span.end.timestamp() / 86_400) * 86_400, UTC)
    return (first, last) if first < last else (span.end, span.end)


def pieces(span: Span, *, buckets: bool = True) -> list[tuple[date, int, int, int]]:
    """The whole days of the span cut at the starts of its buckets, `(day, since, until, bucket)`: the hours of `day`
    whose start lies in the bucket; with `buckets` False uncut, in bucket 0."""

    def hour(moment: datetime) -> int:
        """The first whole hour at or after `moment`, counted from the epoch."""
        return math.ceil(moment.timestamp() / HOUR.total_seconds())

    first, end = (hour(moment) for moment in whole_days(span))
    starts = [max(first, hour(edge)) for edge in span.edges] if buckets else [first]
    found = []
    for bucket, first_hour in enumerate(starts):
        start = first_hour
        until = min(end, starts[bucket + 1]) if bucket + 1 < len(starts) else end
        while start < until:
            day, since = divmod(start, DAY_HOURS)
            stop = min(until, (day + 1) * DAY_HOURS)
            found.append((date(1970, 1, 1) + day * DAY, since, since + stop - start, bucket))
            start = stop
    return found


def params(span: Span, *, buckets: bool = True) -> dict[str, Any]:
    """The parameters of the relations of `DAYS`."""
    first, last = whole_days(span)
    parts = pieces(span, buckets=buckets)
    return {
        "whole_from": first,
        "whole_to": last,
        "day_from": first.astimezone(UTC).date(),
        "day_to": last.astimezone(UTC).date(),
        "p_day": [part[0] for part in parts],
        "p_since": [part[1] for part in parts],
        "p_until": [part[2] for part in parts],
        "p_bucket": [part[3] for part in parts],
    }


# --- the job ---

JOB_LOCK_SQL = "SELECT pg_catalog.pg_try_advisory_xact_lock(pg_catalog.hashtextextended('hub.costs.days', 0))"
"""The job's advisory lock: one transaction at a time writes the sums, over every hub process."""


def _array(values: Sequence[str]) -> str:
    return f"ARRAY[{', '.join(values)}]"


def _sum(value: str, condition: str) -> str:
    return f"coalesce(sum({value}) FILTER (WHERE {condition}), 0)::bigint"


def _running(value: str, also: str = "") -> list[str]:
    """SQL: the 24 running sums of `value` over the hours of a group."""
    return [_sum(value, f"{also}r.h < {hour}") for hour in range(1, DAY_HOURS + 1)]


_SUMS: dict[str, tuple[tuple[str, ...], dict[str, str], str]] = {
    "cost_day": (
        ("org_id", "day", "source", "spread"),
        {
            "quantity": _array(_running("r.quantity")),
            "amount": _array(_running("r.amount")),
            "unpriced": "sum(r.unpriced)::bigint",
        },
        "",
    ),
    "cost_day_task": (
        ("org_id", "day", "task_id"),
        {
            **{f"amount_{source}": _sum("r.amount", f"r.source = '{source}'") for source in COMPUTED},
            **{f"quantity_{source}": _sum("r.quantity", f"r.source = '{source}'") for source in SOURCES},
            **{f"unpriced_{source}": _sum("r.unpriced", f"r.source = '{source}'") for source in prices.PRICED},
            "amount_spread": _sum("r.amount", "r.spread"),
        },
        "",
    ),
    "cost_day_task_hours": (
        ("org_id", "day", "task_id"),
        {"amount": _array([one for source in COMPUTED for one in _running("r.amount", f"r.source = '{source}' AND ")])},
        "",
    ),
    **{
        table: (
            ("org_id", "day", *key),
            {"tokens": "sum(r.quantity)::bigint", "value": "sum(r.amount)::bigint"},
            " WHERE r.source = 'tokens'",
        )
        for table, key in (
            ("cost_day_session", ("session_id",)),
            ("cost_day_model", ("model_id",)),
            ("cost_day_task_model", ("task_id", "model_id")),
        )
    },
}
"""The kept tables: their key, what each column sums over the rows `r` of the key, and the rows they take."""
_LENGTHS = {
    ("cost_day", "quantity"): DAY_HOURS,
    ("cost_day", "amount"): DAY_HOURS,
    ("cost_day_task_hours", "amount"): len(COMPUTED) * DAY_HOURS,
}
"""The elements of the columns that are arrays."""


def _zero(table: str, column: str) -> str:
    length = _LENGTHS.get((table, column))
    return "0::bigint" if length is None else f"array_fill(0::bigint, ARRAY[{length}])"


def _summed(table: str) -> str:
    """SQL: the rows `r` summed as `table` keeps them."""
    key, columns, where = _SUMS[table]
    names = ", ".join(f"r.{name}" for name in key)
    sums = ", ".join(f"{value} AS {name}" for name, value in columns.items())
    return f"SELECT {names}, {sums} FROM r{where} GROUP BY {names}"


def _added(table: str) -> str:
    """SQL: add the rows `r` to the kept rows of `table`."""
    key, columns, _where = _SUMS[table]
    names = ", ".join((*key, *columns))
    changes = ", ".join(
        f"{name} = ARRAY(SELECT u.kept + u.more FROM unnest(k.{name}, EXCLUDED.{name}) WITH ORDINALITY"
        " AS u(kept, more, place) ORDER BY u.place)"
        if (table, name) in _LENGTHS
        else f"{name} = k.{name} + EXCLUDED.{name}"
        for name in columns
    )
    return (
        f"INSERT INTO hub.{table} AS k ({names}) SELECT {names} FROM ({_summed(table)}) s"
        f" ON CONFLICT ({', '.join(key)}) DO UPDATE SET {changes} RETURNING 1"
    )


_ADDED = ", ".join(f"to_{table} AS ({_added(table)})" for table in _SUMS)
_UTC = "(c.hour AT TIME ZONE 'UTC')"
_PLACE = (
    f"c.org_id, {_UTC}::date AS day, extract(hour FROM {_UTC})::int AS h, c.session_id, c.task_id, c.source, c.model_id"
)
_FOLD = (
    "WITH moved AS (DELETE FROM hub.cost_day_delta WHERE id IN (SELECT d.id FROM hub.cost_day_delta d ORDER BY d.id"
    " LIMIT %s) RETURNING org_id, hour, session_id, task_id, source, model_id, spread, quantity, amount, unpriced),"
    f" r AS (SELECT {_PLACE}, c.spread, c.quantity, c.amount, c.unpriced FROM moved c),"
    f" {_ADDED} SELECT count(*) FROM moved"
)
_UNIT = "c.org_id = %(org)s AND c.hour >= %(from)s AND c.hour < %(to)s"
_STORED = (
    f"r AS MATERIALIZED (SELECT {_PLACE}, c.spread, c.quantity, coalesce(c.amount, 0) AS amount,"
    " CASE WHEN c.amount IS NULL THEN c.quantity ELSE 0 END AS unpriced FROM (SELECT r.*, CASE WHEN r.source = 'tokens'"
    f" THEN r.value_micro_usd WHEN r.source = 'held' THEN 0 ELSE {prices.AMOUNT_SQL} END AS amount"
    f" FROM (SELECT c.*, c.source AS resource FROM hub.cost_hour c WHERE {_UNIT}) r"
    f" LEFT JOIN hub.market_price p ON p.id = r.price_id) c UNION ALL SELECT {_PLACE}, c.spread, -c.quantity,"
    f" -c.amount, -c.unpriced FROM hub.cost_day_delta c WHERE {_UNIT})"
)
"""What the sums of one day must hold (module docstring): its hour rows, priced by the exact expression, minus the
differences not folded yet."""
_REBUILD = f"WITH {_STORED}, {_ADDED} SELECT count(*) FROM r"


def _different(table: str) -> str:
    """SQL: how many kept rows of one day differ from what they must hold."""
    key, columns, _where = _SUMS[table]
    names = ", ".join(key)
    unequal = " OR ".join(
        f"coalesce(k.{name}, {_zero(table, name)}) <> coalesce(s.{name}, {_zero(table, name)})" for name in columns
    )
    return (
        f"(SELECT count(*) FROM (SELECT * FROM hub.{table} WHERE org_id = %(org)s AND day = %(day)s) k"
        f" FULL JOIN ({_summed(table)}) s USING ({names}) WHERE {unequal})"
    )


_COMPARE = f"WITH {_STORED} SELECT {' + '.join(_different(table) for table in _SUMS)}"
_CLEAR = tuple(
    f"UPDATE hub.{table} SET {', '.join(f'{name} = {_zero(table, name)}' for name in columns)}"
    " WHERE org_id = %(org)s AND day = %(day)s"
    for table, (_key, columns, _where) in _SUMS.items()
)
_NEXT_KEPT = ", ".join(
    f"(SELECT min(k.day) FROM hub.{table} k WHERE k.org_id = %(org)s AND k.day >= %(day)s)" for table in _SUMS
)
_NEXT_DAY = (
    "SELECT least((SELECT min(c.hour) FROM hub.cost_hour c WHERE c.org_id = %(org)s AND c.hour >= %(from)s),"
    " (SELECT min(d.hour) FROM hub.cost_day_delta d WHERE d.org_id = %(org)s AND d.hour >= %(from)s),"
    f" least({_NEXT_KEPT})::timestamp AT TIME ZONE 'UTC')"
)
"""The next day with an hour row, a difference not folded yet or a row of any kept table: a wrong row that stands in one
of them alone is found too. A day whose hour rows were deleted before the backfill came to it has the negative
difference alone; passed over, its sums would be negative once that is folded. One probe of an index that starts with
the organization and the time per table, however many rows they hold."""
_TAKE = (
    "SELECT org_id, state, cursor_day FROM hub.cost_day_org"
    " WHERE state = 'building' OR cursor_day IS NOT NULL OR checked_at IS NULL OR checked_at < %s"
    " ORDER BY state, org_id = ANY(%s::uuid[]) DESC, cursor_day IS NULL, checked_at NULLS FIRST, org_id"
    " LIMIT 1 FOR UPDATE"
)
"""The organization of the next step: one that is `building` first, of these one whose costs were read (`_ASKED`), then
the check that runs, then the oldest due."""


def _locked(connection: Connection) -> bool:
    found = connection.execute(JOB_LOCK_SQL).fetchone()
    return found is not None and bool(found[0])


def fold(connection: Connection) -> int:
    """Move at most `FOLD_ROWS` differences into the sums, the oldest first; how many."""
    if not _locked(connection):
        return 0
    found = connection.execute(_FOLD, (FOLD_ROWS,)).fetchone()
    return 0 if found is None else int(found[0])


def _day_from(connection: Connection, org: UUID, start: datetime) -> date | None:
    """The first UTC day from `start` on with an hour row, a difference or a row of any kept table of the organization,
    None without one (`_NEXT_DAY`)."""
    found = connection.execute(_NEXT_DAY, {"org": org, "from": start, "day": start.date()}).fetchone()
    return None if found is None or found[0] is None else found[0].astimezone(UTC).date()


def rebuild(connection: Connection, unit: Mapping[str, Any]) -> None:
    """Write the sums of one organization and day anew from its hour rows (module docstring)."""
    for statement in _CLEAR:
        connection.execute(statement, unit)
    connection.execute(_REBUILD, unit)


def step(connection: Connection, now: datetime) -> bool:
    """One step of the backfill or the check in the caller's transaction (READ COMMITTED); False when nothing is due."""
    if not _locked(connection):
        return False
    taken = connection.execute(_TAKE, (now - CHECK_INTERVAL, list(_ASKED))).fetchone()
    if taken is None:
        return False
    org, state, day = taken
    if day is None:
        day = _day_from(connection, org, datetime(1970, 1, 1, tzinfo=UTC))
    if day is not None:
        start = datetime(day.year, day.month, day.day, tzinfo=UTC)
        unit = {"org": org, "day": day, "from": start, "to": start + DAY}
        if state == BUILDING:
            rebuild(connection, unit)
        else:
            _check(connection, unit, now)
        day = _day_from(connection, org, start + DAY)
    if day is None:
        connection.execute(
            "UPDATE hub.cost_day_org SET state = 'ready', ready_at = CASE WHEN state = 'ready' THEN ready_at ELSE %s"
            " END, checked_at = %s, cursor_day = NULL WHERE org_id = %s",
            (now, now, org),
        )
        _ASKED.discard(org)
        LOG.info("costs.days_%s", "built" if state == BUILDING else "checked")
    else:
        connection.execute("UPDATE hub.cost_day_org SET cursor_day = %s WHERE org_id = %s", (day, org))
    return True


def _check(connection: Connection, unit: Mapping[str, Any], now: datetime) -> None:
    """Compare the sums of one day with its hour rows; a difference is logged, counted and repaired."""
    found = connection.execute(_COMPARE, unit).fetchone()
    different = 0 if found is None else int(found[0])
    if different:
        LOG.warning("costs.day_drift day=%s rows=%d", unit["day"], different)
        rebuild(connection, unit)
        connection.execute(
            "UPDATE hub.cost_day_org SET drifts = drifts + 1, drift_at = %s WHERE org_id = %s", (now, unit["org"])
        )


def register(connection: Connection) -> int:
    """Enter every organization without a row as `ready`, so its sums are checked: it had no hour row when the triggers
    were created, so each one it has left its difference; how many."""
    return connection.execute(
        "INSERT INTO hub.cost_day_org (org_id, state) SELECT o.id, 'ready' FROM hub.org o WHERE NOT EXISTS"
        " (SELECT 1 FROM hub.cost_day_org g WHERE g.org_id = o.id) ORDER BY o.id ON CONFLICT (org_id) DO NOTHING"
    ).rowcount


def run(context: Any, *, sleep: Callable[[float], None] = time.sleep) -> int:
    """One pass of the job `costs.days`: the differences folded, then at most `PASS_STEPS` steps of the backfill or the
    check, each its own transaction followed by a pause; the number of differences and steps."""
    done = 0
    with transaction(context.pool) as connection:
        register(connection)
    while True:
        with transaction(context.pool) as connection:
            moved = fold(connection)
        done += moved
        if moved < FOLD_ROWS:
            break
        sleep(PAUSE_SECONDS)
    for _ in range(PASS_STEPS):
        with transaction(context.pool) as connection:
            if not step(connection, context.clock()):
                break
        done += 1
        sleep(PAUSE_SECONDS)
    return done
