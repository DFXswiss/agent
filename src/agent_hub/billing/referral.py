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
  the deficit first and adds the rest to `purchased` (kind `purchase`) or to `other` (every other kind: start,
  operator, hand-set and referral credit); a negative amount takes from `other` first, then from `purchased`, and
  the rest becomes deficit. Then it takes the charges it settled, oldest first (`at`, then ID): each is covered from
  `purchased` first, then from `other`, the rest becomes deficit. The split of every charge is one row of
  `hub.charge_cover`. This bookkeeping runs whatever the switch (like `hub.token_usage`, a period switched on later
  must already know what was purchased); `purchased + other - deficit` is the settled balance.
- **The credit** (`settled` names it, `agent_hub.billing.credit.settle` books it, `booked` records it): while the
  feature `referral` is on and billing is active, a runtime charge of a referred organization at or after its `since`
  whose purchased part is above 0 gives the referrer `round_half_even(purchased part x RATE_PERCENT / 100)` micro-USD
  (none when that rounds to 0): one credit entry of kind `referral` in the referrer's history (with its CHF equivalent
  and the audit row `credit.changed` naming the source charge) and one row of `hub.referral_credit`, whose key is the
  source charge, so a charge credits at most once. Token charges earn
  nothing: they are passed on without margin (ADR-1104 section 1). Referral credit is never purchased credit, so it
  earns nothing again, and neither does credit of the operator.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime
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


@dataclass
class Origin:
    """The purchased and other credit and the deficit of an organization (`hub.credit_origin`)."""

    purchased: int
    other: int
    deficit: int
    entry_n: int

    def add(self, kind: str, amount: int) -> None:
        """A credit entry (module docstring)."""
        if amount >= 0:
            paid = min(self.deficit, amount)
            self.deficit -= paid
            if kind == "purchase":
                self.purchased += amount - paid
            else:
                self.other += amount - paid
            return
        rest = -amount
        taken = min(self.other, rest)
        self.other -= taken
        rest -= taken
        taken = min(self.purchased, rest)
        self.purchased -= taken
        self.deficit += rest - taken

    def cover(self, amount: int) -> tuple[int, int, int]:
        """Take a charge; `(purchased, other, uncovered)` parts of it (module docstring)."""
        purchased = min(self.purchased, amount)
        self.purchased -= purchased
        other = min(self.other, amount - purchased)
        self.other -= other
        uncovered = amount - purchased - other
        self.deficit += uncovered
        return purchased, other, uncovered


def share(purchased: int) -> int:
    """The referral credit of a purchased part: `RATE_PERCENT` % of it, rounded half to even, in micro-USD."""
    return int((Decimal(purchased) * RATE_PERCENT / 100).quantize(Decimal(1), rounding=ROUND_HALF_EVEN))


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
        "INSERT INTO hub.credit_origin (org_id, purchased_micro_usd, other_micro_usd, deficit_micro_usd, entry_n,"
        " updated_at) VALUES (%s, 0, 0, 0, 0, %s) ON CONFLICT (org_id) DO NOTHING",
        (org_id, now),
    )
    row = cast(
        tuple[int, int, int, int],
        connection.execute(
            "SELECT purchased_micro_usd, other_micro_usd, deficit_micro_usd, entry_n FROM hub.credit_origin"
            " WHERE org_id = %s FOR UPDATE",
            (org_id,),
        ).fetchone(),
    )
    return Origin(*(int(value) for value in row))


@dataclass(frozen=True)
class Due:
    """A referral credit the settle books (`agent_hub.billing.credit.settle`)."""

    referrer: UUID
    invite_id: str
    charge_id: UUID
    purchased: int
    amount: int


def settled(
    connection: Connection, org_id: UUID | str, charge_ids: Sequence[UUID], now: datetime, *, earning: bool
) -> list[Due]:
    """Keep the organization's purchased and other credit after its settle took `charge_ids` and name the referral
    credits they earn (module docstring; `earning`: the feature is on and billing is active). Runs inside the settle,
    while the organization's account row is locked."""
    origin = _origin(connection, org_id, now)
    for n, kind, amount in connection.execute(
        "SELECT n, kind, amount_micro_usd FROM hub.credit_entry WHERE org_id = %s AND n > %s ORDER BY n",
        (org_id, origin.entry_n),
    ).fetchall():
        origin.add(kind, int(amount))
        origin.entry_n = int(n)
    relation = connection.execute(
        "SELECT referrer_org_id, invite_id, since FROM hub.referral WHERE org_id = %s", (org_id,)
    ).fetchone()
    charges = connection.execute(
        "SELECT id, kind, at, amount_micro_usd FROM hub.charge WHERE id = ANY(%s::uuid[]) ORDER BY at, id",
        ([str(charge) for charge in charge_ids],),
    ).fetchall()
    due: list[Due] = []
    for charge_id, kind, at, amount in charges:
        purchased, other, uncovered = origin.cover(int(amount))
        stored = connection.execute(
            "INSERT INTO hub.charge_cover (charge_id, org_id, at, amount_micro_usd, purchased_micro_usd,"
            " other_micro_usd, uncovered_micro_usd) VALUES (%s, %s, %s, %s, %s, %s, %s)"
            " ON CONFLICT (charge_id) DO NOTHING RETURNING charge_id",
            (charge_id, org_id, now, amount, purchased, other, uncovered),
        ).fetchone()
        if stored is None or relation is None or not earning or kind not in EARNING_KINDS or at < relation[2]:
            continue
        amount_due = share(purchased)
        if amount_due > 0:
            due.append(Due(UUID(str(relation[0])), str(relation[1]), UUID(str(charge_id)), purchased, amount_due))
    connection.execute(
        "UPDATE hub.credit_origin SET purchased_micro_usd = %s, other_micro_usd = %s, deficit_micro_usd = %s,"
        " entry_n = %s, updated_at = %s WHERE org_id = %s",
        (origin.purchased, origin.other, origin.deficit, origin.entry_n, now, org_id),
    )
    return due


def booked(connection: Connection, due: Due, entry_n: int, now: datetime) -> None:
    """The row of a booked referral credit: its key is the source charge, so a charge credits at most once."""
    connection.execute(
        "INSERT INTO hub.referral_credit (charge_id, org_id, invite_id, purchased_micro_usd, rate_percent,"
        " amount_micro_usd, entry_n, at) VALUES (%s, %s, %s, %s, %s, %s, %s, %s)",
        (due.charge_id, due.referrer, due.invite_id, due.purchased, RATE_PERCENT, due.amount, entry_n, now),
    )
