"""U-HUB-billing (referral credit, rule E-85, ADR-1104, 12-billing.md section 11): 10 % of the purchased part of every
VM charge of a referred organization, earned once per source and booked by the referrer's own settle as one entry per
UTC day, rounding the running sum; a purchase that pays earning runtime deficit earns too; nothing for token charges or
token deficit, for charges covered by operator or referral credit (no loop, also along a chain), while the feature is
off, while billing is inactive or for charges before the relation; the settle of a referred organization never locks
the referrer's account; a replay changes nothing; every read is bounded by an index, whatever the history; the split
of every charge, the purchased and other credit of an organization, the operator's purchase and what the referrer
sees."""

from __future__ import annotations

import re
from argparse import Namespace
from dataclasses import replace
from datetime import date, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from typing import Any
from uuid import UUID

import pytest
from psycopg.types.json import Jsonb

from agent_hub.billing import binding, cli, credit, referral
from agent_hub.crypto.ids import uuid7
from agent_hub.features import REFERRAL, Switches
from tests.platform.hub import statement_budget
from tests.platform.hub.billing.support import FLASH, Bill
from tests.platform.hub.conftest import contracts_registry
from tests.platform.hub.orgs.support import new_id
from tests.platform.hub.tasks.support import audit_rows

INVITE = "A" * 21 + "Q"
OTHER_INVITE = "B" * 21 + "Q"
TOKENS = {"input_tokens": 1_000_000, "output_tokens": 100_000, "cache_read_tokens": 0, "cache_write_tokens": 0}
MIGRATION = (
    Path(__file__).resolve().parents[4] / "src/agent_hub/db/migrations/20261214090514_referral_credit.sql"
).read_text(encoding="utf-8")


def _relate(bill: Bill, org: str, referrer: str, *, since: datetime | None = None, invite: str = INVITE) -> None:
    now = bill.hub.clock()
    bill.execute(
        "INSERT INTO hub.referral (org_id, referrer_org_id, invite_id, since, created_at) VALUES (%s, %s, %s, %s, %s)",
        org,
        referrer,
        invite,
        since or now,
        now,
    )


def _charge(bill: Bill, org: str, amount: int, *, kind: str = "runtime", at: datetime | None = None) -> str:
    """A booked charge of `org` waiting for its settle (as `agent_hub.billing.outbox.book` leaves it)."""
    return _charges(bill, org, [amount], kind=kind, at=at)[0]


def _charges(
    bill: Bill, org: str, amounts: list[int], *, kind: str = "runtime", at: datetime | None = None
) -> list[str]:
    moment = at or bill.hub.clock()
    ids = [str(uuid7(int(moment.timestamp() * 1000))) for _amount in amounts]
    device = new_id()
    with bill.hub.pool.connection() as connection, connection.transaction(), connection.cursor() as cursor:
        cursor.executemany(
            "INSERT INTO hub.charge (id, org_id, wg_id, task_id, session_id, device_id, origin_seq, part, kind, at,"
            " amount_micro_usd, price_version, quantity) VALUES (%s, %s, %s, %s, %s, %s, %s, 0, %s, %s, %s, 1, %s)",
            [
                (charge, org, new_id(), new_id(), new_id(), device, seq, kind, moment, amount, Jsonb({}))
                for seq, (charge, amount) in enumerate(zip(ids, amounts, strict=True), start=1)
            ],
        )
        cursor.executemany(
            "INSERT INTO hub.charge_pending (charge_id, org_id, amount_micro_usd) VALUES (%s, %s, %s)",
            [(charge, org, amount) for charge, amount in zip(ids, amounts, strict=True)],
        )
    return ids


def _bind(bill: Bill, on: bool) -> None:
    binding.bind(replace(bill.hub.config, features=Switches("local", frozenset({REFERRAL}) if on else frozenset())))


def _settle(bill: Bill, *orgs: str, on: bool = True) -> None:
    _bind(bill, on)
    for org in orgs:
        with bill.hub.pool.connection() as connection, connection.transaction():
            credit.settle(connection, org, bill.hub.clock())


def _next_day(bill: Bill) -> None:
    """The next UTC day: the referrer's next settle books what it earned before (ADR-1104 section 5)."""
    bill.hub.clock.advance(24 * 3600)


def _purchase(bill: Bill, org: str, usd: str) -> None:
    with bill.hub.pool.connection() as connection, connection.transaction():
        credit.purchase(connection, org, Decimal(usd), "bank transfer", bill.hub.clock())


def _grant(bill: Bill, org: str, usd: str) -> None:
    with bill.hub.pool.connection() as connection, connection.transaction():
        credit.grant(connection, org, Decimal(usd), "operator", bill.hub.clock())


def _earnings(bill: Bill, org: str) -> list[tuple[Any, ...]]:
    """`(invite_id, day, earning, sources, booked entry or None)` of a referrer's day rows."""
    return bill.rows(
        "SELECT invite_id, day, earning_micro_usd, sources, booked_entry_n FROM hub.referral_earning"
        " WHERE org_id = %s ORDER BY day, invite_id",
        org,
    )


def _day(bill: Bill, days: int = 0) -> date:
    moment: datetime = bill.hub.clock() + timedelta(days=days)
    return referral.day_of(moment)


def _referrals(bill: Bill, org: str) -> list[tuple[Any, ...]]:
    return [entry for entry in bill.entries(org) if entry[0] == "referral"]


def _cover(bill: Bill, charge: str) -> tuple[int, int, int]:
    [row] = bill.rows(
        "SELECT purchased_micro_usd, other_micro_usd, uncovered_micro_usd FROM hub.charge_cover WHERE charge_id = %s",
        charge,
    )
    return int(row[0]), int(row[1]), int(row[2])


def _origin(bill: Bill, org: str) -> tuple[int, int, int, int, int]:
    [row] = bill.rows(
        "SELECT purchased_micro_usd, other_micro_usd, deficit_micro_usd, deficit_runtime_micro_usd, entry_n"
        " FROM hub.credit_origin WHERE org_id = %s",
        org,
    )
    return int(row[0]), int(row[1]), int(row[2]), int(row[3]), int(row[4])


def _org(bill: Bill) -> str:
    """An organization row of its own (the scene has one), for the commands that visit every organization."""
    org = new_id()
    bill.execute(
        "INSERT INTO hub.org (id, private, platform_access, default_wg, created_by, created_at, log_head_seq,"
        " log_head_hash, rotation_pending) VALUES (%s, true, true, %s, %s, %s, 0, 'h', '[]')",
        org,
        new_id(),
        new_id(),
        bill.hub.clock(),
    )
    return org


# ------------------------------------------------------------------------------------------------- the rule itself


def test_the_rate_is_ten_percent_rounded_half_to_even() -> None:
    """Owner decision of 2026-12-14: „wir zahlen 10% Refferal“ - one constant, named in ADR-1104."""
    assert referral.RATE_PERCENT == 10
    assert "runtime" in referral.EARNING_KINDS
    assert len(referral.EARNING_KINDS) == 1
    assert [referral.share(value) for value in (0, 4, 5, 6, 15, 25, 3000, 1_000_000)] == [
        0,
        0,
        0,
        1,
        2,
        2,
        300,
        100_000,
    ]


def test_the_origin_of_credit_is_kept_in_a_fixed_order() -> None:
    """A positive entry pays the deficit first, its earning runtime part first; a purchase adds to `purchased`, every
    other kind to `other`; a negative entry takes `other` first, then `purchased`, then becomes deficit; a charge is
    split into `purchased` first, then `other`, then uncovered, and only `take` applies it (ADR-1104 section 2)."""
    origin = referral.Origin(purchased=0, other=0, deficit=0, deficit_runtime=0, entry_n=0)
    parts = origin.split(100)
    assert parts == (0, 0, 100)
    assert (origin.purchased, origin.other, origin.deficit) == (0, 0, 0)  # split alone changes nothing
    origin.take(parts, earning=True)
    origin.take(origin.split(40), earning=False)
    assert (origin.deficit, origin.deficit_runtime) == (140, 100)
    assert origin.add("grant", 30) == 0  # pays 30 of the runtime deficit without earning
    assert (origin.deficit, origin.deficit_runtime) == (110, 70)
    assert origin.add("purchase", 150) == 70  # pays the earning runtime deficit first, then the rest
    assert (origin.purchased, origin.other, origin.deficit, origin.deficit_runtime) == (40, 0, 0, 0)
    origin.add("grant", 30)
    origin.add("referral", 20)
    assert origin.add("set", 0) == 0
    assert (origin.purchased, origin.other) == (40, 50)
    assert origin.split(60) == (40, 20, 0)
    origin.take(origin.split(60), earning=True)
    origin.add("grant", -20)
    assert (origin.purchased, origin.other, origin.deficit) == (0, 10, 0)
    origin.add("purchase", 40)
    origin.add("manual", -45)  # other 10, then purchased 35
    assert (origin.purchased, origin.other, origin.deficit) == (5, 0, 0)
    origin.add("set", -8)  # purchased 5, then 3 deficit that is no runtime deficit
    assert (origin.purchased, origin.other, origin.deficit, origin.deficit_runtime) == (0, 0, 3, 0)
    assert origin.add("purchase", 2) == 0
    assert (origin.purchased, origin.deficit) == (0, 1)


# ------------------------------------------------------------------------------------------------- end to end


def test_a_vm_charge_paid_by_purchased_credit_credits_the_referrer_once(bill: Bill) -> None:
    """A real `runtime` push of a referred organization that bought credit: its settle records the earning, the
    referrer's own settle books it as one entry of kind `referral` with its CHF equivalent and audit row; further
    passes and a replay of the referred organization's bookkeeping book and change nothing."""
    referrer = new_id()
    bill.platform()
    bill.add_prices()
    bill.set_rate("2026-11-01", 90_000_000)
    _relate(bill, bill.org, referrer)
    _purchase(bill, bill.org, "10")
    _task, session = bill.meter.session("platform")
    assert bill.runtime(session, 30_000) == ("ok", None)  # 0.36 USD per hour: 3000 micro-USD
    [(charge,)] = bill.rows("SELECT id::text FROM hub.charge WHERE org_id = %s", bill.org)
    bill.settle()  # the referred organization records the earning, never the referrer's account
    assert bill.account(referrer) is None
    earned = _day(bill)
    assert _earnings(bill, referrer) == [(INVITE, earned, 3000, 1, None)]
    bill.settle()  # the same day: the referrer is not due yet
    assert bill.account(referrer) is None
    _next_day(bill)
    bill.settle()  # the referrer is due and books it
    bill.settle()
    assert _cover(bill, charge) == (3000, 0, 0)
    assert _earnings(bill, referrer) == [(INVITE, earned, 3000, 1, 2)]
    assert bill.entries(referrer) == [
        ("start", 5_000_000, 5_000_000, None, "hub"),
        ("referral", 300, 5_000_300, None, "hub"),
    ]
    assert bill.account(referrer) == (5_000_300, 5_000_300)
    [chf] = bill.rows("SELECT amount_micro_chf FROM hub.credit_entry WHERE org_id = %s AND kind = 'referral'", referrer)
    assert chf == (270,)
    details = [row[3] for row in audit_rows(bill.meter.desk, "credit.changed") if row[2] == referrer]
    assert details[-1] == {
        "kind": "referral",
        "amount_micro_usd": 300,
        "balance_micro_usd": 5_000_300,
        "actor": "hub",
        "sources": 1,
    }
    assert [entry[0] for entry in bill.entries()] == ["start", "purchase"]
    before = _origin(bill, bill.org)
    assert before == (10_000_000 - 3000, 5_000_000, 0, 0, 2)
    # a replay of the bookkeeping for the same charge changes nothing: neither the credit nor the earnings
    with bill.hub.pool.connection() as connection, connection.transaction():
        referral.settled(connection, bill.org, [UUID(charge)], bill.hub.clock(), earning=True)
    assert _origin(bill, bill.org) == before
    assert _earnings(bill, referrer) == [(INVITE, earned, 3000, 1, 2)]


def test_a_thousand_small_charges_are_one_entry_rounded_once(bill: Bill) -> None:
    """1000 charges of 15 micro-USD: one day row of 1000 sources, one credit entry of share(15 000) = 1500 (rounding
    each charge would book 2000); the history grows by one entry per day of the referrer, not per charge."""
    referrer = new_id()
    bill.add_prices()
    _relate(bill, bill.org, referrer)
    _purchase(bill, bill.org, "1")
    _charges(bill, bill.org, [15] * 1000)
    _settle(bill, bill.org)
    earned = _day(bill)
    _next_day(bill)
    _settle(bill, referrer)
    assert _earnings(bill, referrer) == [(INVITE, earned, 15_000, 1000, 2)]
    assert bill.entries(referrer) == [
        ("start", 5_000_000, 5_000_000, None, "hub"),
        ("referral", 1500, 5_001_500, None, "hub"),
    ]
    details = [row[3] for row in audit_rows(bill.meter.desk, "credit.changed") if row[2] == referrer]
    assert details[-1]["sources"] == 1000
    # the next day rounds the running sum: 3 more charges of 15 add share(15 045) - 1500 = 4 (not 3 x 2)
    _charges(bill, bill.org, [15] * 3)
    _settle(bill, bill.org)
    _next_day(bill)
    _settle(bill, referrer)
    assert [entry[1] for entry in _referrals(bill, referrer)] == [1500, 4]


def test_many_passes_of_one_day_book_one_entry_and_the_next_day_one_more(bill: Bill) -> None:
    """At most one `referral` entry per referrer and UTC day: the first settle after 00:00 UTC books what was earned
    before; settles every few seconds the same day book nothing, and what they earn waits for the next day."""
    referrer = new_id()
    bill.add_prices()
    _relate(bill, bill.org, referrer)
    _purchase(bill, bill.org, "1")
    _charge(bill, bill.org, 10_000)
    _settle(bill, bill.org)
    _next_day(bill)
    for _pass in range(12):
        _charge(bill, bill.org, 1005)
        _settle(bill, bill.org, referrer)
        bill.hub.clock.advance(5)
    assert [entry[1] for entry in _referrals(bill, referrer)] == [1000]
    with bill.hub.pool.connection() as connection:
        assert referrer not in credit.due(connection, bill.hub.clock())
    _next_day(bill)
    with bill.hub.pool.connection() as connection:
        assert referrer in credit.due(connection, bill.hub.clock())
    _settle(bill, referrer)
    _settle(bill, referrer)
    # the running sum: share(10 000 + 12 x 1005) - 1000 = share(22 060) - 1000 = 1206
    assert [entry[1] for entry in _referrals(bill, referrer)] == [1000, 1206]
    assert [row[2:] for row in _earnings(bill, referrer)] == [(10_000, 1, 2), (12_060, 12, 3)]


def test_a_referral_entry_fills_used_up_credit_up_again(bill: Bill) -> None:
    """Review 2 of #3290: a session of the referrer that was paused for its credit waits for it no more from then on."""
    referrer = new_id()
    bill.add_prices()
    _relate(bill, bill.org, referrer)
    _purchase(bill, bill.org, "1")
    _charge(bill, bill.org, 10_000)
    _grant(bill, referrer, "-5")
    _settle(bill, bill.org, referrer)
    refilled = "SELECT refilled_at FROM hub.credit_account WHERE org_id = %s"
    assert (bill.account(referrer), bill.rows(refilled, referrer)) == ((0, 0), [(None,)])
    _next_day(bill)
    _settle(bill, referrer)
    assert (bill.account(referrer), bill.rows(refilled, referrer)) == ((1000, 1000), [(bill.hub.clock(),)])


def test_earnings_that_round_to_nothing_more_stay_pending(bill: Bill) -> None:
    referrer = new_id()
    bill.add_prices()
    _relate(bill, bill.org, referrer)
    _purchase(bill, bill.org, "1")
    _charge(bill, bill.org, 4)  # 0.4 micro-USD
    _settle(bill, bill.org)
    _next_day(bill)
    _settle(bill, referrer)
    assert _referrals(bill, referrer) == []
    assert [row[4] for row in _earnings(bill, referrer)] == [None]
    with bill.hub.pool.connection() as connection:  # tried today: not again before tomorrow
        assert referrer not in credit.due(connection, bill.hub.clock())
    _charge(bill, bill.org, 2)  # 0.6 micro-USD together: 1
    _settle(bill, bill.org)
    _next_day(bill)
    with bill.hub.pool.connection() as connection:
        assert referrer in credit.due(connection, bill.hub.clock())
    _settle(bill, referrer)
    assert [entry[1] for entry in _referrals(bill, referrer)] == [1]
    assert [row[4] for row in _earnings(bill, referrer)] == [2, 2]


def test_the_settle_of_a_referred_organization_never_waits_for_the_referrer(bill: Bill) -> None:
    """Deadlock-free by construction: while another transaction holds the referrer's account row, the referred
    organization's settle finishes (it locks only its own account); the referrer books later in its own settle."""
    referrer = new_id()
    bill.add_prices()
    _relate(bill, bill.org, referrer)
    _purchase(bill, bill.org, "1")
    _settle(bill, referrer)  # the referrer's account exists
    _charge(bill, bill.org, 10_000)
    with bill.hub.pool.connection() as holder, holder.transaction():
        holder.execute("SELECT 1 FROM hub.credit_account WHERE org_id = %s FOR UPDATE", (referrer,))
        with bill.hub.pool.connection() as connection, connection.transaction():
            connection.execute("SET LOCAL lock_timeout = '2s'")
            credit.settle(connection, bill.org, bill.hub.clock())
    assert _referrals(bill, referrer) == []
    _next_day(bill)
    _settle(bill, referrer)
    assert [entry[1] for entry in _referrals(bill, referrer)] == [1000]


def test_the_all_orgs_command_books_through_the_referrers_own_settle(bill: Bill) -> None:
    """`agent-hub billing credit --all-orgs`: every organization is settled in turn, none touches another's account;
    an earning recorded during the run is booked by the referrer's next settle, once."""
    referrer = _org(bill)
    bill.add_prices()
    bill.set_rate("2026-11-01", 90_000_000)
    _bind(bill, True)
    _relate(bill, bill.org, referrer)
    _purchase(bill, bill.org, "1")
    _charge(bill, bill.org, 20_000)
    args = Namespace(all_orgs=True, org=None, add=Decimal("0.000001"), set=None, purchase=None, reason="all")
    for _run in range(2):
        with bill.hub.pool.connection() as connection, connection.transaction():
            cli.credit_change(connection, args, bill.hub.clock())
        _next_day(bill)
    assert [entry[1] for entry in _referrals(bill, referrer)] == [2000]
    assert len(_earnings(bill, referrer)) == 1


def test_token_charges_and_token_deficit_earn_nothing(bill: Bill) -> None:
    """Tokens are passed on without margin (ADR-1104 section 1): their purchased part and a purchase that pays their
    deficit earn nothing."""
    referrer = new_id()
    bill.platform()
    bill.add_prices()
    _relate(bill, bill.org, referrer)
    _purchase(bill, bill.org, "10")
    _task, session = bill.meter.session("platform")
    assert bill.usage(session, model=FLASH, access_origin="platform", tokens=TOKENS) == ("ok", None)
    [(charge,)] = bill.rows("SELECT id::text FROM hub.charge WHERE org_id = %s", bill.org)
    bill.settle()
    assert _cover(bill, charge) == (445_200, 0, 0)
    tokens = _charge(bill, bill.org, 20_000_000, kind="tokens")
    _settle(bill, bill.org)
    assert _cover(bill, tokens)[2] > 0
    _purchase(bill, bill.org, "20")
    _settle(bill, bill.org, referrer)
    assert _earnings(bill, referrer) == []
    assert _referrals(bill, referrer) == []


@pytest.mark.parametrize("start_credit", ["0"])
def test_a_purchase_that_pays_runtime_deficit_earns_on_that_part(bill: Bill) -> None:
    """Decision of the coordinator on „10% auf jeden umsatz“ (ADR-1104 section 2): the runtime part of a deficit that
    purchased money pays earns 10 %; the token deficit and what operator credit pays earn nothing."""
    referrer = new_id()
    bill.add_prices()
    _relate(bill, bill.org, referrer)
    _purchase(bill, bill.org, "0.001")  # 1000
    runtime = _charge(bill, bill.org, 3000)
    _settle(bill, bill.org)
    assert _cover(bill, runtime) == (1000, 0, 2000)
    tokens = _charge(bill, bill.org, 500, kind="tokens")
    _settle(bill, bill.org)
    assert _cover(bill, tokens) == (0, 0, 500)
    assert _origin(bill, bill.org)[:4] == (0, 0, 2500, 2000)
    _grant(bill, bill.org, "0.0001")  # 100 of the runtime deficit, no earning
    _purchase(bill, bill.org, "0.003")  # pays 2400 of deficit: 1900 runtime earns, 500 tokens does not
    _settle(bill, bill.org)
    earned = _day(bill)
    _next_day(bill)
    _settle(bill, referrer)
    [purchase_n] = [n for (n,) in bill.rows("SELECT max(n) FROM hub.credit_entry WHERE org_id = %s", bill.org)]
    assert bill.rows("SELECT entry_n, earning_micro_usd FROM hub.referral_paid WHERE org_id = %s", bill.org) == [
        (purchase_n, 1900)
    ]
    assert _earnings(bill, referrer) == [(INVITE, earned, 2900, 2, 2)]  # the charge's 1000 and the purchase's 1900
    assert [entry[1] for entry in _referrals(bill, referrer)] == [290]
    assert _origin(bill, bill.org)[:4] == (600, 0, 0, 0)
    assert bill.account() == (600, 600)
    # a replay of the purchase entry earns nothing twice
    bill.execute("UPDATE hub.credit_origin SET entry_n = entry_n - 1 WHERE org_id = %s", bill.org)
    bill.execute(
        "UPDATE hub.credit_origin SET deficit_micro_usd = 2400, deficit_runtime_micro_usd = 1900,"
        " purchased_micro_usd = 0 WHERE org_id = %s",
        bill.org,
    )
    _settle(bill, bill.org, referrer)
    assert _earnings(bill, referrer) == [(INVITE, earned, 2900, 2, 2)]
    assert [entry[1] for entry in _referrals(bill, referrer)] == [290]


@pytest.mark.parametrize("start_credit", ["0"])
def test_operator_and_referral_credit_earn_nothing_along_a_chain(bill: Bill) -> None:
    """A refers B refers C. C's VM charge paid by C's purchase credits B; B's VM charges paid by that referral credit
    or by operator credit credit A nothing - no loop, at any depth."""
    a, b, c = new_id(), bill.org, new_id()
    bill.add_prices()
    _relate(bill, b, a)
    _relate(bill, c, b, invite=OTHER_INVITE)
    _purchase(bill, c, "1")
    from_c = _charge(bill, c, 50_000)
    _settle(bill, c)
    assert _cover(bill, from_c) == (50_000, 0, 0)
    earned = _day(bill)
    _next_day(bill)
    _settle(bill, b)
    assert _earnings(bill, b) == [(OTHER_INVITE, earned, 50_000, 1, 2)]
    assert [entry[1] for entry in _referrals(bill, b)] == [5000]
    # B spends exactly its referral credit, then operator credit
    from_b = _charge(bill, b, 5000)
    _settle(bill, b)
    assert _cover(bill, from_b) == (0, 5000, 0)
    _grant(bill, b, "1")
    second = _charge(bill, b, 7000)
    _settle(bill, b, a)
    assert _cover(bill, second) == (0, 7000, 0)
    assert _earnings(bill, a) == []
    assert bill.entries(a) == [("start", 0, 0, None, "hub")]


def test_nothing_while_the_feature_is_off_and_nothing_afterwards_for_those_charges(bill: Bill) -> None:
    """Off: the split is recorded, nothing is earned; switched on later, only charges settled from then on earn, never
    the earlier ones."""
    referrer = new_id()
    bill.add_prices()
    _relate(bill, bill.org, referrer)
    _purchase(bill, bill.org, "1")
    before = _charge(bill, bill.org, 4000)
    _settle(bill, bill.org, referrer, on=False)
    assert _cover(bill, before) == (4000, 0, 0)
    assert _earnings(bill, referrer) == []
    after = _charge(bill, bill.org, 6000)
    _settle(bill, bill.org, referrer, on=True)
    assert _cover(bill, after) == (6000, 0, 0)
    assert [row[2:4] for row in _earnings(bill, referrer)] == [(6000, 1)]  # only the later charge
    binding.unbind()
    assert binding.referral_on() is False


def test_nothing_while_billing_is_inactive(bill: Bill) -> None:
    """Without a price list in force nothing is earned or booked (charges then exist only in a restored copy)."""
    referrer = new_id()
    _relate(bill, bill.org, referrer)
    _purchase(bill, bill.org, "1")
    charge = _charge(bill, bill.org, 4000)
    _settle(bill, bill.org, referrer)
    assert _cover(bill, charge) == (4000, 0, 0)
    assert _earnings(bill, referrer) == []
    with bill.hub.pool.connection() as connection:
        assert referrer not in credit.due(connection, bill.hub.clock())


def test_charges_before_the_relation_earn_nothing(bill: Bill) -> None:
    """A charge measured before `since` (an existing customer before the release) earns nothing; one at `since` does."""
    referrer = new_id()
    now = bill.hub.clock()
    bill.add_prices()
    _relate(bill, bill.org, referrer, since=now)
    _purchase(bill, bill.org, "1")
    old = _charge(bill, bill.org, 4000, at=now - timedelta(minutes=1))
    new = _charge(bill, bill.org, 5000, at=now)
    _settle(bill, bill.org)
    assert _cover(bill, old) == (4000, 0, 0)
    assert _cover(bill, new) == (5000, 0, 0)
    assert [row[2:4] for row in _earnings(bill, referrer)] == [(5000, 1)]  # only the charge at `since`


def test_an_unrelated_organization_earns_nothing(bill: Bill) -> None:
    bill.add_prices()
    _purchase(bill, bill.org, "1")
    unrelated = _charge(bill, bill.org, 4000)
    _settle(bill, bill.org)
    assert _cover(bill, unrelated) == (4000, 0, 0)
    assert bill.rows("SELECT count(*) FROM hub.referral_earning") == [(0,)]


def test_an_earning_for_a_day_booked_meanwhile_goes_to_the_next_day(bill: Bill) -> None:
    """A settle whose clock is behind the referrer's: its day row is booked already and takes nothing more; the
    earning goes to the next day's row, which a later booking takes."""
    referrer = new_id()
    bill.add_prices(valid_from=bill.hub.clock() - timedelta(days=2))
    _relate(bill, bill.org, referrer, since=bill.hub.clock() - timedelta(days=2))
    _purchase(bill, bill.org, "1")
    _bind(bill, True)
    yesterday = bill.hub.clock() - timedelta(days=1)
    _charge(bill, bill.org, 10_000, at=yesterday)
    with bill.hub.pool.connection() as connection, connection.transaction():
        credit.settle(connection, bill.org, yesterday)
    _settle(bill, referrer)  # books yesterday's row today
    _charge(bill, bill.org, 20_000, at=yesterday)
    with bill.hub.pool.connection() as connection, connection.transaction():
        credit.settle(connection, bill.org, yesterday)  # late: yesterday's row is booked
    assert _earnings(bill, referrer) == [(INVITE, _day(bill, -1), 10_000, 1, 2), (INVITE, _day(bill), 20_000, 1, None)]
    _next_day(bill)
    _settle(bill, referrer)
    assert [entry[1] for entry in _referrals(bill, referrer)] == [1000, 2000]


@pytest.fixture
def long_history(bill: Bill) -> str:
    """A long booked history of 50 000 day rows of 500 referrers and one referrer's day row not yet booked (its org,
    returned), written straight into the table outside any request and job of the hub and before the test's call: its
    bulk statements are fixture setup, reported with the test and never hidden
    (`tests/platform/hub/statement_budget.py`)."""
    referrer = new_id()
    with statement_budget.fixture_setup("long_history"):
        bill.execute(
            "INSERT INTO hub.referral_earning (org_id, invite_id, day, earning_micro_usd, sources, booked_entry_n,"
            " booked_at, updated_at) SELECT md5('r' || (g %% 500))::uuid, 'I' || g, DATE '2020-01-01' + (g / 500), 10,"
            " 1, 1 + g / 500, %s, %s FROM generate_series(1, 50000) AS g",
            bill.hub.clock(),
            bill.hub.clock(),
        )
        bill.execute(
            "INSERT INTO hub.referral_earning (org_id, invite_id, day, earning_micro_usd, sources, updated_at)"
            " VALUES (%s, %s, %s, 10, 1, %s)",
            referrer,
            INVITE,
            _day(bill, -1),
            bill.hub.clock(),
        )
        bill.execute("ANALYZE hub.referral_earning")
    return referrer


def test_every_read_is_bounded_by_an_index_whatever_the_history(bill: Bill, long_history: str) -> None:
    """Review 2, finding 1: with a long booked history (50 000 day rows of 500 referrers) the settle job's `due`,
    a referrer's daily booking and the credit history of one entry read through their partial indexes, never the
    whole table; one referrer's day row not yet booked is found among them."""
    referrer = long_history
    bill.add_prices()
    today = _day(bill)

    def plan(query: str, *params: object) -> str:
        return "\n".join(str(row[0]) for row in bill.rows(f"EXPLAIN {query}", *params))

    due = plan(
        "SELECT DISTINCT e.org_id FROM hub.referral_earning e WHERE e.booked_entry_n IS NULL AND e.day < %s",
        today,
    )
    assert "referral_earning_due" in due or "referral_earning_unbooked" in due, due
    booking = plan(
        "SELECT invite_id, day, earning_micro_usd, sources FROM hub.referral_earning"
        " WHERE org_id = %s AND booked_entry_n IS NULL AND day < %s",
        referrer,
        today,
    )
    assert "referral_earning_unbooked" in booking, booking
    entry = plan(
        "SELECT invite_id FROM hub.referral_earning WHERE org_id = %s AND booked_entry_n = %s",
        "00000000-0000-0000-0000-000000000001",
        7,
    )
    assert "referral_earning_entry" in entry or "referral_earning_pkey" in entry, entry
    assert "Seq Scan" not in due + booking + entry
    with bill.hub.pool.connection() as connection:
        assert referrer in credit.due(connection, bill.hub.clock())


def test_the_referrer_sees_the_invitations_and_nothing_of_the_referred_organizations(bill: Bill) -> None:
    """Visibility (ADR-1104 section 5): the receiving organization's credit history names the invitations its user
    created, sorted and once each, never the referred organizations; the answer keeps its contract."""
    first, second = new_id(), new_id()
    bill.add_prices(valid_from=bill.hub.clock() - timedelta(days=2))  # billing was active yesterday as well
    _relate(bill, first, bill.org, invite=OTHER_INVITE)
    _relate(bill, second, bill.org, invite=INVITE)
    charges = []
    for referred in (first, second):
        _purchase(bill, referred, "1")
        charges += [_charge(bill, referred, 10_000), _charge(bill, referred, 10_000)]
    # earned yesterday (a settle at that time), booked by the referrer today; the reader's session stays valid
    _bind(bill, True)
    for referred in (first, second):
        with bill.hub.pool.connection() as connection, connection.transaction():
            credit.settle(connection, referred, bill.hub.clock() - timedelta(days=1))
    _settle(bill, bill.org)
    body = bill.scene.reader.browser.get(f"/v1/orgs/{bill.org}/billing").json()
    contracts_registry().validate("api/org-billing.response.json", body)
    assert body["credits"][0] == {
        "at": body["credits"][0]["at"],
        "kind": "referral",
        "amount_micro_usd": 4000,
        "balance_micro_usd": 5_004_000,
        "reason": None,
        "actor": "hub",
        "referral": {"invite_ids": [INVITE, OTHER_INVITE]},
    }
    assert "referral" not in body["credits"][1]
    text = str(body)
    assert first not in text
    assert second not in text
    assert not [charge for charge in charges if charge in text]


def test_the_operator_records_a_purchase(bill: Bill) -> None:
    now = bill.hub.clock()
    with bill.hub.pool.connection() as connection, connection.transaction():
        assert credit.purchase(connection, bill.org, Decimal("2.5"), "  invoice 7 ", now).balance_micro_usd == 7_500_000
        for wrong in (Decimal(0), Decimal(-1)):
            with pytest.raises(credit.CreditInvalid, match="a purchase must be a positive amount"):
                credit.purchase(connection, bill.org, wrong, "x", now)
    assert bill.entries()[-1] == ("purchase", 2_500_000, 7_500_000, "invoice 7", "operator")


# ------------------------------------------------------------------------------------------------- existing customers


def _statement(table: str) -> str:
    """The SELECT of the migration's backfill of `table`."""
    found = re.search(rf"INSERT INTO hub\.{table} \([^)]*\)\n(SELECT .*?);", MIGRATION, re.DOTALL)
    assert found is not None
    return found.group(1)


def test_the_migration_takes_existing_accounts_as_credit_that_was_not_purchased(bill: Bill) -> None:
    """Existing customers: their booked balance counts as other credit (no purchase existed, E-14), with the newest
    entry included; a negative balance is a deficit that earns nothing."""
    other = new_id()
    bill.add_prices()
    bill.settle()  # the account with the start credit
    bill.execute(
        "INSERT INTO hub.credit_account (org_id, balance_micro_usd, booked_micro_usd) VALUES (%s, -7, -7)", other
    )
    rows = {str(row[0]): row[1:6] for row in bill.rows(_statement("credit_origin"))}
    assert rows[bill.org] == (0, 5_000_000, 0, 0, 1)
    assert rows[other] == (0, 0, 7, 0, 0)


def test_the_migration_names_what_it_requires() -> None:
    assert MIGRATION.splitlines()[1:3] == ["-- requires: 0001_hub", "-- requires: 0014_billing"]
