"""The charges of one push, read for and written together (ADR-1191, task 01a2cba7).

A runner's meter measures every holder of every running VM every 5 s. It sends one `runtime` item per holder and up to
120 s (`agent_runner.billing.meter`), one of an older version an item every 5 s: then most items of a device's outbox
are of this kind. On a platform device whose VMs are charged each of them used to run statements of its own: a
savepoint, the price list with its whole document parsed again, the exchange rate, the person of the item and four
writes. Such an item could not stand beside an event either, so a push that alternated between the two ended after a few
items.

- `read` gets what the charges of a push need in one pipeline before the first item runs (`agent_hub.outbox.runtime`):
  the price lists in force over the items' times, the exchange rate of each time and, for each session with the person
  an item names, the user the consumption belongs to. The price lists are append-only and never start in the past, so
  one added meanwhile starts after every one of these times.
- `write` stores the charges with the rows that follow from them - the pending charge, the day's sum, the person's sum -
  in one statement at the end of the push (`agent_hub.outbox.base.ItemContext.together`). A charge the key refuses
  (`device_id, origin_seq, part`) adds to none of them, as when each item wrote its own rows.

- The tokens of a `usage` item on a platform device are left for `write` as well. What they need - the price list, the
  exchange rate, the person - is the same for nearly all of them, so `TokenReads` asks for each of it once per part. So
  such an item writes no row of a charge before the end of the push and may stand beside events
  (`agent_hub.outbox.process`, rule 2a).

The rules of a charge - what is charged, by which price - are those of `agent_hub.billing.outbox`. The items of a
dedicated Mac and those of a session unknown when the push read are booked there one by one; what these add to a
person's sum is written here as well (`Share`).
"""

from __future__ import annotations

import json
from collections.abc import Collection, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import UTC, date, datetime
from typing import TYPE_CHECKING, Any
from uuid import UUID

import psycopg

from agent_hub.billing import fx, prices
from agent_hub.crypto.encoding import parse_time
from agent_hub.crypto.errors import CryptoError
from agent_hub.crypto.ids import uuid7

if TYPE_CHECKING:
    from agent_hub.outbox.base import PushContext
    from agent_hub.outbox.bodies import RuntimeBody

Connection = psycopg.Connection[Any]

PERSONS = (
    "SELECT q.session_id, q.person, u.id FROM unnest(%s::uuid[], %s::uuid[]) AS q (session_id, person)"
    " JOIN hub.session s ON s.id = q.session_id"
    " CROSS JOIN LATERAL (SELECT COALESCE((SELECT a.user_id FROM hub.agent a WHERE a.id = q.person), q.person) AS id) u"
    " CROSS JOIN LATERAL (SELECT 1 FROM hub.event e JOIN hub.task t ON t.id = e.task_id AND t.wg_id = e.scope_id"
    " WHERE e.task_id = s.task_id AND e.kind = 'prompt'"
    " AND (e.author_id = u.id OR e.author_id IN (SELECT id FROM hub.agent WHERE user_id = u.id)) LIMIT 1) wrote"
)
"""`agent_hub.billing.outbox.attributed` for many items: per session and person an item names the user that person acts
for, when that user or one of the user's agents wrote a prompt of the session's task. The `LIMIT` keeps the search one
probe of a task's prompts per pair, never a scan of all prompts."""

WRITE = (
    "WITH added AS (INSERT INTO hub.charge (id, org_id, wg_id, task_id, session_id, device_id, origin_seq, part, kind,"
    " at, amount_micro_usd, price_version, quantity, fx_n, fx_day, chf_per_usd_e8, amount_micro_chf, triggered_by)"
    " SELECT r.id, r.org_id, r.wg_id, r.task_id, r.session_id, %s::uuid, r.origin_seq, r.part, r.kind, r.at,"
    " r.amount, r.price_version, r.quantity::jsonb, r.fx_n, r.fx_day, r.rate, r.chf, r.person"
    " FROM unnest(%s::uuid[], %s::uuid[], %s::uuid[], %s::uuid[], %s::uuid[], %s::bigint[], %s::integer[],"
    " %s::text[], %s::timestamptz[], %s::bigint[], %s::integer[], %s::text[], %s::integer[], %s::date[], %s::bigint[],"
    " %s::bigint[], %s::uuid[]) AS r (id, org_id, wg_id, task_id, session_id, origin_seq, part, kind, at, amount,"
    " price_version, quantity, fx_n, fx_day, rate, chf, person) ORDER BY r.origin_seq, r.part"
    " ON CONFLICT (device_id, origin_seq, part) DO NOTHING"
    " RETURNING id, org_id, wg_id, device_id, (at AT TIME ZONE 'UTC')::date AS day, kind, amount_micro_usd,"
    " CASE kind WHEN 'tokens' THEN (quantity->>'input_tokens')::bigint + (quantity->>'output_tokens')::bigint"
    " + (quantity->>'cache_read_tokens')::bigint + (quantity->>'cache_write_tokens')::bigint"
    " ELSE (quantity->>'runtime_ms')::bigint END AS held, triggered_by),"
    " pending AS (INSERT INTO hub.charge_pending (charge_id, org_id, amount_micro_usd)"
    " SELECT id, org_id, amount_micro_usd FROM added),"
    " daily AS (INSERT INTO hub.charge_daily (org_id, day, wg_id, device_id, kind, amount_micro_usd, quantity)"
    " SELECT org_id, day, wg_id, device_id, kind, sum(amount_micro_usd), sum(held) FROM added"
    " GROUP BY org_id, day, wg_id, device_id, kind ORDER BY org_id, day, wg_id, kind"
    " ON CONFLICT (org_id, day, wg_id, device_id, kind) DO UPDATE"
    " SET amount_micro_usd = hub.charge_daily.amount_micro_usd + EXCLUDED.amount_micro_usd,"
    " quantity = hub.charge_daily.quantity + EXCLUDED.quantity)"
    " INSERT INTO hub.charge_person_daily (org_id, day, user_id, kind, amount_micro_usd, quantity)"
    " SELECT org_id, day, person, kind, sum(amount), sum(held) FROM"
    " (SELECT org_id, day, COALESCE(triggered_by, %s::uuid) AS person, kind,"
    " amount_micro_usd AS amount, held FROM added UNION ALL"
    " SELECT * FROM unnest(%s::uuid[], %s::date[], %s::uuid[], %s::text[], %s::bigint[], %s::bigint[])) AS p"
    " GROUP BY 1, 2, 3, 4 ORDER BY 1, 2, 3, 4 ON CONFLICT (org_id, day, user_id, kind) DO UPDATE"
    " SET amount_micro_usd = hub.charge_person_daily.amount_micro_usd + EXCLUDED.amount_micro_usd,"
    " quantity = hub.charge_person_daily.quantity + EXCLUDED.quantity"
)
"""The charges and what follows from them (module docstring), with the shares of the charges booked by their items
(`Share`). Pushes of other devices write the rows of `charge_person_daily` as well: one statement of the push locks them
all, in the order of their key."""
CHARGE_COLUMNS = 17
"""The arrays of `WRITE` that hold the charges."""
SHARE_COLUMNS = 6
"""The arrays of `WRITE` that hold the shares."""


@dataclass(frozen=True)
class Known:
    """What the charges of a push's `runtime` items need (`read`)."""

    versions: Sequence[prices.Version] = ()
    """The price lists in force at any of the items' times, in the order they begin; of two that begin at once the
    higher version last."""
    rates: Mapping[datetime, fx.Rate] | None = None
    persons: Mapping[tuple[str, str], UUID] | None = None

    def rate(self, at: datetime) -> fx.Rate | None:
        """`agent_hub.billing.fx.rate_for` at the end of an item or where a price list begins within one."""
        return (self.rates or {}).get(at)

    def person(self, session: str, named: str | None) -> UUID | None:
        """`agent_hub.billing.outbox.attributed` for the session's task and the person an item names."""
        return None if named is None else (self.persons or {}).get((session, named))


@dataclass(frozen=True)
class Charge:
    """The charge of one `usage` or `runtime` item, or of one part of the latter, left for the end of its push
    (`write`)."""

    ids: tuple[UUID, UUID, UUID, UUID]
    """The organization, the workgroup, the task and the session."""
    origin_seq: int
    part: int
    """0, or a later even number for the parts of an item within which a price list begins."""
    at: datetime
    amount: int
    version: int
    quantity: Mapping[str, Any]
    rate: fx.Rate | None
    person: UUID | None
    kind: str = "runtime"
    """`runtime`, or `tokens`, whose `quantity` holds the four counters of `agent_hub.billing.outbox.COUNTS`."""


@dataclass
class TokenReads:
    """What the charges of tokens in one part of a push need, each asked for once (module docstring). Price lists are
    append-only and never start in the past, and a charge keeps the exchange rate it was booked at."""

    versions: Sequence[prices.Version] = ()
    """The price lists in force at any time of `span`, in the order they begin (`prices.between_sent`)."""
    span: tuple[datetime, datetime] | None = None
    rates: dict[datetime, fx.Rate | None] = field(default_factory=dict)
    """By the full hour: the day of a rate (`fx.ZONE`) begins with one."""
    persons: dict[tuple[UUID, str | None], UUID | None] = field(default_factory=dict)
    """`agent_hub.billing.outbox.attributed` by the task and the person an item names."""

    def version(self, connection: Connection, at: datetime, now: datetime) -> prices.Version | None:
        """`agent_hub.billing.prices.in_force` at `at`."""
        if self.span is None or not self.span[0] <= at <= self.span[1]:
            first, last = self.span or (at, now)
            self.span = min(at, first), max(at, last)
            self.versions = prices.between_sent(connection, *self.span)()
        return next((found for found in reversed(self.versions) if found.valid_from <= at), None)

    def rate(self, connection: Connection, at: datetime) -> fx.Rate | None:
        """`agent_hub.billing.fx.rate_for` at `at`."""
        hour = at.astimezone(UTC).replace(minute=0, second=0, microsecond=0)
        if hour not in self.rates:
            self.rates[hour] = fx.rate_for(connection, at)
        return self.rates[hour]


@dataclass(frozen=True)
class Share:
    """What a charge its item booked itself (`agent_hub.billing.outbox.book`) adds to the day's sum of a person, left
    for the end of the push: an item behind it may wait for the audit lock, and a push that holds that lock may write
    the same person's row."""

    org: UUID
    day: date
    person: UUID
    kind: str
    amount: int
    count: int


def read(connection: Connection, bodies: Collection[RuntimeBody], now: datetime) -> Known:
    """What the charges of the `runtime` items `bodies` need, in one pipeline (module docstring). An item with a time
    that is no real date is refused before it is charged (`agent_hub.billing.outbox.book_runtime`). Only when a price
    list begins within one of the items a further read gets the exchange rate of that moment, once for all of them."""
    spans = [span for body in bodies if (span := _span(body, now)) is not None]
    if not spans:
        return Known()
    times = sorted({end for _start, end in spans})
    named = sorted({(body.bearer_id, body.triggered_by) for body in bodies if body.triggered_by is not None})
    with connection.pipeline():
        versions = prices.between_sent(connection, min(start for start, _end in spans), times[-1])
        rates = fx.rates_sent(connection, times)
        asked = connection.execute(PERSONS, ([s for s, _p in named], [p for _s, p in named])) if named else None
    persons = {} if asked is None else {(str(session), str(person)): user for session, person, user in asked.fetchall()}
    found, known = versions(), rates()
    begun = {version.valid_from for version in found}
    within = sorted(at for at in begun if any(start < at < end for start, end in spans))
    if within:
        known |= fx.rates_sent(connection, within)()
    return Known(found, known, persons)


def _span(body: RuntimeBody, now: datetime) -> tuple[datetime, datetime] | None:
    """The item's interval up to `now`."""
    try:
        end = min(parse_time(body.to), now)
        return min(parse_time(body.from_), end), end
    except CryptoError:
        return None


def _columns(rows: Sequence[tuple[Any, ...]], count: int) -> list[list[Any]]:
    """The `count` columns of `rows`, each empty without a row."""
    return [list(column) for column in zip(*rows, strict=True)] if rows else [[] for _ in range(count)]


def write(push: PushContext, rows: list[Charge | Share]) -> None:
    """The writer of the charges and the shares the push's items left (`WRITE`), one statement whatever their
    number."""
    values = [
        (
            uuid7(int(row.at.timestamp() * 1000)),
            *row.ids,
            row.origin_seq,
            row.part,
            row.kind,
            row.at,
            row.amount,
            row.version,
            json.dumps(dict(row.quantity)),
            *fx.converted(row.rate, row.amount),
            row.person,
        )
        for row in rows
        if isinstance(row, Charge)
    ]
    shares = [(row.org, row.day, row.person, row.kind, row.amount, row.count) for row in rows if isinstance(row, Share)]
    unattributed = UUID(int=0)  # `agent_hub.billing.outbox.UNATTRIBUTED`: a primary key holds no NULL
    charged, shared = _columns(values, CHARGE_COLUMNS), _columns(shares, SHARE_COLUMNS)
    push.connection.execute(WRITE, [push.device, *charged, unattributed, *shared])
