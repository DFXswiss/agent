"""Referral credit (rule E-84, ADR-1104, 12-billing.md section 11).

Whoever brought a customer to the platform receives `RATE_PERCENT` % of every VM charge of that customer that
purchased credit paid, as platform credit (rule E-14), without a time limit; never as money.

- **Who refers whom** (`record`): a platform user invitation lets a new user register and create a private
  organization (`agent_hub.orgs.genesis`): that organization is the referred customer (`hub.referral.org_id`). The
  organization that receives the credit is the private organization of the user who created the invitation
  (`referrer_org_id`); an invitation of the operator (no creator) or of a user without a private organization refers
  nobody. An organization invitation brings a person into an organization that is a customer already and refers
  nobody. The relation is recorded whatever the switch: it is a fact of the invitation.
- **Purchased and other credit** (`settled`, `hub.credit_origin`): the settle of an organization
  (`agent_hub.billing.credit.settle`) first takes its new credit entries in their order (`n`): a positive amount pays
  the deficit first - its earning runtime part first - and adds the rest to `purchased` (kind `purchase`) or to
  `other` (every other kind: start, operator, hand-set and referral credit); a negative amount takes from `other`
  first, then from `purchased`, and the rest becomes deficit. Then it takes the charges it settled, oldest first
  (`at`, then ID): each is split into the part `purchased` covers, the part `other` covers and the uncovered rest; the
  split is one row of `hub.charge_cover`, and only a split that was stored now changes the credit, so a replay changes
  nothing. The uncovered rest is deficit; the uncovered rest of an earning charge (below) is also earning runtime
  deficit (`deficit_runtime_micro_usd`). This bookkeeping runs whatever the switch (like `hub.token_usage`, a period
  switched on later must already know what was purchased); `purchased + other - deficit` is the settled balance.
- **Earning** (`settled`, `_earn`): while the feature `referral` is on and billing is active, a runtime charge of a
  referred organization at or after its `since` earns on its purchased part, and a purchase earns on the earning
  runtime deficit it pays (ADR-1104 section 2). Each source earns exactly once: a charge only when its
  `hub.charge_cover` row is stored, a purchase only when its `hub.referral_paid` row is stored. Earnings are summed into
  one row of `hub.referral_earning` per referrer, invitation and UTC day of the settle (an upsert that adds); a row
  that was booked meanwhile takes nothing more, the earning goes to the next day's row. Token charges and token deficit
  earn nothing: tokens are passed on without margin (ADR-1104 section 1). Referral credit is never purchased credit,
  so it earns nothing again, and neither does credit of the operator.
- **Booking** (`pending`, `booked`): at most once per UTC day (`credit_origin.referral_day` of the referrer), the
  first settle of the referrer after 00:00 UTC books its day rows not yet booked from before that day as one credit
  entry of kind `referral`: `share(earned so far + these) - credited so far` (`credit_origin.referral_earned_micro_usd`
  and `referral_credited_micro_usd`), so the rounding is that of the running sum, never of a single charge. Rows of the
  current day wait for the next day; rows whose sum adds nothing yet wait as well. Every read is bounded: the rows not
  yet booked of one referrer through a partial index, the counters in one row, never the history. The settle of a
  referred organization never touches the referrer's account.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from decimal import ROUND_HALF_EVEN, Decimal
from typing import Any, cast
from uuid import UUID

import psycopg

Connection = psycopg.Connection[Any]
RATE_PERCENT = 10
"""The share of the purchased part of a VM charge the referrer receives, in percent (owner decision of 2026-12-14,
rule E-84; pinned by `tests/platform/hub/billing/test_referral.py`)."""
EARNING_KINDS = frozenset({"runtime"})
"""The charge kinds that earn referral credit: VM runtime (session, work, test, browser and CI VMs and the dedicated
Mac); tokens do not (module docstring)."""
_EARN = (
    "INSERT INTO hub.referral_earning (org_id, invite_id, day, earning_micro_usd, sources, updated_at)"
    " VALUES (%s, %s, %s, %s, 1, %s) ON CONFLICT (org_id, invite_id, day) DO UPDATE"
    " SET earning_micro_usd = hub.referral_earning.earning_micro_usd + EXCLUDED.earning_micro_usd,"
    " sources = hub.referral_earning.sources + 1, updated_at = EXCLUDED.updated_at"
    " WHERE hub.referral_earning.booked_entry_n IS NULL RETURNING day"
)
_UNBOOKED = "FROM hub.referral_earning WHERE org_id = %s AND booked_entry_n IS NULL AND day < %s"


def day_of(now: datetime) -> date:
    """The UTC day of `now`: earnings of days before it are booked by the referrer's first settle in it."""
    return now.astimezone(UTC).date()


@dataclass
class Origin:
    """The purchased and other credit, the deficit and its earning runtime part of an organization
    (`hub.credit_origin`)."""

    purchased: int
    other: int
    deficit: int
    deficit_runtime: int
    entry_n: int

    def add(self, kind: str, amount: int) -> int:
        """A credit entry (module docstring); the earning runtime deficit a purchase paid (0 for any other kind)."""
        if amount >= 0:
            paid = min(self.deficit, amount)
            paid_runtime = min(self.deficit_runtime, paid)
            self.deficit -= paid
            self.deficit_runtime -= paid_runtime
            if kind == "purchase":
                self.purchased += amount - paid
                return paid_runtime
            self.other += amount - paid
            return 0
        rest = -amount
        taken = min(self.other, rest)
        self.other -= taken
        rest -= taken
        taken = min(self.purchased, rest)
        self.purchased -= taken
        self.deficit += rest - taken
        return 0

    def split(self, amount: int) -> tuple[int, int, int]:
        """The `(purchased, other, uncovered)` parts of a charge, without taking it."""
        purchased = min(self.purchased, amount)
        other = min(self.other, amount - purchased)
        return purchased, other, amount - purchased - other

    def take(self, parts: tuple[int, int, int], *, earning: bool) -> None:
        """Take a charge's split; its uncovered rest is earning runtime deficit when the charge earns."""
        purchased, other, uncovered = parts
        self.purchased -= purchased
        self.other -= other
        self.deficit += uncovered
        if earning:
            self.deficit_runtime += uncovered


def share(earning: int) -> int:
    """The referral credit of an earning: `RATE_PERCENT` % of it, rounded half to even, in micro-USD."""
    return int((Decimal(earning) * RATE_PERCENT / 100).quantize(Decimal(1), rounding=ROUND_HALF_EVEN))


def record(connection: Connection, org_id: UUID, invite_id: str, now: datetime) -> bool:
    """Record that the private organization `org_id`, created through the platform user invitation `invite_id`, was
    referred by the private organization of the invitation's creator (module docstring); True when recorded."""
    row = connection.execute(
        "SELECT r.id FROM hub.invite i JOIN hub.org r ON r.private AND r.created_by = i.created_by AND r.id <> %s"
        " WHERE i.id = %s ORDER BY r.created_at, r.id LIMIT 1",
        (org_id, invite_id),
    ).fetchone()
    if row is None:
        return False
    inserted = connection.execute(
        "INSERT INTO hub.referral (org_id, referrer_org_id, invite_id, since, created_at) VALUES (%s, %s, %s, %s, %s)"
        " ON CONFLICT DO NOTHING RETURNING org_id",
        (org_id, row[0], invite_id, now, now),
    ).fetchone()
    return inserted is not None


def _origin(connection: Connection, org_id: UUID | str, now: datetime) -> Origin:
    connection.execute(
        "INSERT INTO hub.credit_origin (org_id, purchased_micro_usd, other_micro_usd, deficit_micro_usd,"
        " deficit_runtime_micro_usd, entry_n, referral_earned_micro_usd, referral_credited_micro_usd, updated_at)"
        " VALUES (%s, 0, 0, 0, 0, 0, 0, 0, %s) ON CONFLICT (org_id) DO NOTHING",
        (org_id, now),
    )
    row = cast(
        tuple[int, int, int, int, int],
        connection.execute(
            "SELECT purchased_micro_usd, other_micro_usd, deficit_micro_usd, deficit_runtime_micro_usd, entry_n"
            " FROM hub.credit_origin WHERE org_id = %s FOR UPDATE",
            (org_id,),
        ).fetchone(),
    )
    return Origin(*(int(value) for value in row))


def _earn(connection: Connection, relation: tuple[Any, str, datetime], earning: int, now: datetime) -> None:
    """Add an earning to the referrer's row of the invitation and UTC day of `now`; a row booked meanwhile (a settle
    whose clock is behind the referrer's) takes nothing more, the earning goes to the next day's row."""
    referrer, invite_id, _since = relation
    day = day_of(now)
    while connection.execute(_EARN, (referrer, invite_id, day, earning, now)).fetchone() is None:
        day += timedelta(days=1)


def settled(
    connection: Connection, org_id: UUID | str, charge_ids: Sequence[UUID], now: datetime, *, earning: bool
) -> None:
    """Keep the organization's purchased and other credit after its settle took `charge_ids` and record what they
    earn for its referrer (module docstring; `earning`: the feature is on and billing is active). Runs inside the
    settle, while the organization's own account row is locked; it writes nothing of the referrer but the earnings."""
    origin = _origin(connection, org_id, now)
    relation = connection.execute(
        "SELECT referrer_org_id, invite_id, since FROM hub.referral WHERE org_id = %s", (org_id,)
    ).fetchone()
    earns = relation is not None and earning
    for n, kind, amount in connection.execute(
        "SELECT n, kind, amount_micro_usd FROM hub.credit_entry WHERE org_id = %s AND n > %s ORDER BY n",
        (org_id, origin.entry_n),
    ).fetchall():
        paid_runtime = origin.add(kind, int(amount))
        origin.entry_n = int(n)
        if not earns or paid_runtime <= 0:
            continue
        stored = connection.execute(
            "INSERT INTO hub.referral_paid (org_id, entry_n, earning_micro_usd, at) VALUES (%s, %s, %s, %s)"
            " ON CONFLICT (org_id, entry_n) DO NOTHING RETURNING entry_n",
            (org_id, n, paid_runtime, now),
        ).fetchone()
        if stored is not None:
            _earn(connection, cast(Any, relation), paid_runtime, now)
    charges = connection.execute(
        "SELECT id, kind, at, amount_micro_usd FROM hub.charge WHERE id = ANY(%s::uuid[]) ORDER BY at, id",
        ([str(charge) for charge in charge_ids],),
    ).fetchall()
    for charge_id, kind, at, amount in charges:
        parts = origin.split(int(amount))
        stored = connection.execute(
            "INSERT INTO hub.charge_cover (charge_id, org_id, at, amount_micro_usd, purchased_micro_usd,"
            " other_micro_usd, uncovered_micro_usd) VALUES (%s, %s, %s, %s, %s, %s, %s)"
            " ON CONFLICT (charge_id) DO NOTHING RETURNING charge_id",
            (charge_id, org_id, now, amount, *parts),
        ).fetchone()
        if stored is None:
            continue
        earning_charge = earns and kind in EARNING_KINDS and at >= cast(Any, relation)[2]
        origin.take(parts, earning=earning_charge)
        if earning_charge and parts[0] > 0:
            _earn(connection, cast(Any, relation), parts[0], now)
    connection.execute(
        "UPDATE hub.credit_origin SET purchased_micro_usd = %s, other_micro_usd = %s, deficit_micro_usd = %s,"
        " deficit_runtime_micro_usd = %s, entry_n = %s, updated_at = %s WHERE org_id = %s",
        (origin.purchased, origin.other, origin.deficit, origin.deficit_runtime, origin.entry_n, now, org_id),
    )


@dataclass(frozen=True)
class Pending:
    """The referrer's day rows not yet booked from before the current UTC day and the credit they add (`pending`)."""

    keys: tuple[tuple[str, date], ...]
    earning: int
    sources: int
    amount: int


def pending(connection: Connection, org_id: UUID | str, now: datetime) -> Pending | None:
    """The referrer's daily booking (module docstring), after `settled` locked its `credit_origin` row: None when it
    booked today already or has nothing before today. Else its day is marked as booked (also when the sum adds nothing
    yet: the rows then wait for the next day) and the rows are locked, so a concurrent earning waits for the booking
    and then goes to a row not yet booked; `amount` 0 books no entry."""
    today = day_of(now)
    marked = connection.execute(
        "UPDATE hub.credit_origin SET referral_day = %s WHERE org_id = %s"
        " AND (referral_day IS NULL OR referral_day < %s)"
        " AND EXISTS (SELECT 1 FROM hub.referral_earning WHERE org_id = %s AND booked_entry_n IS NULL AND day < %s)"
        " RETURNING referral_earned_micro_usd, referral_credited_micro_usd",
        (today, org_id, today, org_id, today),
    ).fetchone()
    if marked is None:
        return None
    rows = connection.execute(
        f"SELECT invite_id, day, earning_micro_usd, sources {_UNBOOKED} FOR UPDATE", (org_id, today)
    ).fetchall()
    earning = sum(int(row[2]) for row in rows)
    amount = share(int(marked[0]) + earning) - int(marked[1])
    keys = tuple((str(row[0]), cast(date, row[1])) for row in rows)
    return Pending(keys, earning, sum(int(row[3]) for row in rows), amount)


def booked(connection: Connection, org_id: UUID | str, found: Pending, entry_n: int, now: datetime) -> None:
    """Mark the referrer's day rows of `found` (exactly those `pending` locked) as booked into its credit entry
    `entry_n` and move its counters."""
    connection.execute(
        "UPDATE hub.referral_earning e SET booked_entry_n = %s, booked_at = %s"
        " FROM unnest(%s::text[], %s::date[]) AS k(invite_id, day)"
        " WHERE e.org_id = %s AND e.invite_id = k.invite_id AND e.day = k.day",
        (entry_n, now, [key[0] for key in found.keys], [key[1] for key in found.keys], org_id),
    )
    connection.execute(
        "UPDATE hub.credit_origin SET referral_earned_micro_usd = referral_earned_micro_usd + %s,"
        " referral_credited_micro_usd = referral_credited_micro_usd + %s WHERE org_id = %s",
        (found.earning, found.amount, org_id),
    )


def due(connection: Connection, now: datetime) -> set[str]:
    """The referrers with day rows not yet booked from before the UTC day of `now` and no booking of this day (the
    settle job visits them); it reads only rows not yet booked, through a partial index."""
    today = day_of(now)
    return {
        str(row[0])
        for row in connection.execute(
            "SELECT DISTINCT e.org_id FROM hub.referral_earning e WHERE e.booked_entry_n IS NULL AND e.day < %s"
            " AND NOT EXISTS (SELECT 1 FROM hub.credit_origin o WHERE o.org_id = e.org_id AND o.referral_day >= %s)",
            (today, today),
        ).fetchall()
    }
