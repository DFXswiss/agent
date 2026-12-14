"""U-HUB-billing (referral credit, rule E-83, ADR-1104, 12-billing.md section 11): 10 % of the purchased part of every
VM charge of a referred organization, credited once per source charge to the referrer; nothing for token charges,
for charges covered by operator or referral credit (no loop, also along a chain), while the feature is off, while
billing is inactive or for charges before the relation; the split of every charge, the purchased and other credit of
an organization, the operator's purchase and what the referrer sees."""

from __future__ import annotations

import re
from dataclasses import replace
from datetime import datetime, timedelta
from decimal import Decimal
from pathlib import Path
from typing import Any
from uuid import UUID

import pytest
from psycopg.types.json import Jsonb

from agent_hub.billing import binding, credit, referral
from agent_hub.crypto.ids import uuid7
from agent_hub.features import REFERRAL, Switches
from tests.platform.hub.billing.support import FLASH, Bill
from tests.platform.hub.conftest import contracts_registry
from tests.platform.hub.orgs.support import new_id
from tests.platform.hub.tasks.support import audit_rows

INVITE = "A" * 21 + "Q"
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
    moment = at or bill.hub.clock()
    charge = str(uuid7(int(moment.timestamp() * 1000)))
    bill.execute(
        "INSERT INTO hub.charge (id, org_id, wg_id, task_id, session_id, device_id, origin_seq, part, kind, at,"
        " amount_micro_usd, price_version, quantity) VALUES (%s, %s, %s, %s, %s, %s, %s, 0, %s, %s, %s, 1, %s)",
        charge,
        org,
        new_id(),
        new_id(),
        new_id(),
        new_id(),
        1,
        kind,
        moment,
        amount,
        Jsonb({}),
    )
    bill.execute(
        "INSERT INTO hub.charge_pending (charge_id, org_id, amount_micro_usd) VALUES (%s, %s, %s)", charge, org, amount
    )
    return charge


def _bind(bill: Bill, on: bool) -> None:
    binding.bind(replace(bill.hub.config, features=Switches("local", frozenset({REFERRAL}) if on else frozenset())))


def _settle(bill: Bill, org: str, *, on: bool = True) -> None:
    _bind(bill, on)
    with bill.hub.pool.connection() as connection, connection.transaction():
        credit.settle(connection, org, bill.hub.clock())


def _purchase(bill: Bill, org: str, usd: str) -> None:
    with bill.hub.pool.connection() as connection, connection.transaction():
        credit.purchase(connection, org, Decimal(usd), "bank transfer", bill.hub.clock())


def _grant(bill: Bill, org: str, usd: str) -> None:
    with bill.hub.pool.connection() as connection, connection.transaction():
        credit.grant(connection, org, Decimal(usd), "operator", bill.hub.clock())


def _credits(bill: Bill, org: str) -> list[tuple[Any, ...]]:
    return bill.rows(
        "SELECT charge_id::text, invite_id, purchased_micro_usd, rate_percent, amount_micro_usd, entry_n"
        " FROM hub.referral_credit WHERE org_id = %s ORDER BY entry_n",
        org,
    )


def _cover(bill: Bill, charge: str) -> tuple[int, int, int]:
    [row] = bill.rows(
        "SELECT purchased_micro_usd, other_micro_usd, uncovered_micro_usd FROM hub.charge_cover WHERE charge_id = %s",
        charge,
    )
    return int(row[0]), int(row[1]), int(row[2])


def _origin(bill: Bill, org: str) -> tuple[int, int, int, int]:
    [row] = bill.rows(
        "SELECT purchased_micro_usd, other_micro_usd, deficit_micro_usd, entry_n FROM hub.credit_origin"
        " WHERE org_id = %s",
        org,
    )
    return int(row[0]), int(row[1]), int(row[2]), int(row[3])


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
    """A positive entry pays the deficit first; a purchase adds to `purchased`, every other kind to `other`; a negative
    entry takes `other` first, then `purchased`, then becomes deficit; a charge takes `purchased` first, then `other`,
    then becomes deficit (ADR-1104 section 2)."""
    origin = referral.Origin(purchased=0, other=0, deficit=0, entry_n=0)
    assert origin.cover(100) == (0, 0, 100)
    origin.add("purchase", 150)  # 100 pay the deficit
    assert (origin.purchased, origin.other, origin.deficit) == (50, 0, 0)
    origin.add("grant", 30)
    origin.add("referral", 20)
    origin.add("set", 0)
    assert (origin.purchased, origin.other, origin.deficit) == (50, 50, 0)
    assert origin.cover(60) == (50, 10, 0)
    origin.add("grant", -30)
    assert (origin.purchased, origin.other, origin.deficit) == (0, 10, 0)
    origin.add("purchase", 40)
    origin.add("manual", -45)  # other 10, then purchased 35
    assert (origin.purchased, origin.other, origin.deficit) == (5, 0, 0)
    origin.add("set", -8)  # purchased 5, then 3 deficit
    assert (origin.purchased, origin.other, origin.deficit) == (0, 0, 3)
    origin.add("start", 2)
    assert (origin.purchased, origin.other, origin.deficit) == (0, 0, 1)


# ------------------------------------------------------------------------------------------------- end to end


def test_a_vm_charge_paid_by_purchased_credit_credits_the_referrer_once(bill: Bill) -> None:
    """A real `runtime` push of a referred organization that bought credit: 10 % of the charge to the referrer, one
    credit entry of kind `referral` with its CHF equivalent and audit row, one `referral_credit` row keyed by the
    charge; a second settle and a replay of the settle's bookkeeping book nothing again."""
    referrer = new_id()
    bill.platform()
    bill.add_prices()
    bill.set_rate("2026-11-01", 90_000_000)
    _relate(bill, bill.org, referrer)
    _purchase(bill, bill.org, "10")
    _task, session = bill.meter.session("platform")
    assert bill.runtime(session, 30_000) == ("ok", None)  # 0.36 USD per hour: 3000 micro-USD
    [(charge,)] = bill.rows("SELECT id::text FROM hub.charge WHERE org_id = %s", bill.org)
    bill.settle()
    bill.settle()
    assert _cover(bill, charge) == (3000, 0, 0)
    assert _credits(bill, referrer) == [(charge, INVITE, 3000, 10, 300, 2)]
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
        "charge_id": charge,
    }
    # the referred organization: its start credit, its purchase, its charge from the purchased part
    assert [entry[0] for entry in bill.entries()] == ["start", "purchase"]
    assert _origin(bill, bill.org) == (10_000_000 - 3000, 5_000_000, 0, 2)
    # a replay of the bookkeeping for the same charge names nothing (the cover row exists)
    with bill.hub.pool.connection() as connection, connection.transaction():
        assert referral.settled(connection, bill.org, [UUID(charge)], bill.hub.clock(), earning=True) == []
    assert len(_credits(bill, referrer)) == 1


def test_token_charges_earn_nothing(bill: Bill) -> None:
    """Tokens are passed on without margin (ADR-1104 section 1): their purchased part is recorded, nothing credited."""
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
    assert _credits(bill, referrer) == []
    assert bill.account(referrer) is None


@pytest.mark.parametrize("start_credit", ["0"])
def test_operator_and_referral_credit_earn_nothing_along_a_chain(bill: Bill) -> None:
    """A refers B refers C. C's VM charge paid by C's purchase credits B; B's VM charges paid by that referral credit
    or by operator credit credit A nothing - no loop, at any depth."""
    a, b, c = new_id(), bill.org, new_id()
    bill.add_prices()
    _relate(bill, b, a)
    _relate(bill, c, b, invite="B" * 21 + "Q")
    _purchase(bill, c, "1")
    from_c = _charge(bill, c, 50_000)
    _settle(bill, c)
    assert _credits(bill, b) == [(from_c, "B" * 21 + "Q", 50_000, 10, 5000, 2)]
    # B spends exactly its referral credit, then operator credit
    from_b = _charge(bill, b, 5000)
    _settle(bill, b)
    assert _cover(bill, from_b) == (0, 5000, 0)
    _grant(bill, b, "1")
    second = _charge(bill, b, 7000)
    _settle(bill, b)
    assert _cover(bill, second) == (0, 7000, 0)
    assert _credits(bill, a) == []
    assert bill.account(a) is None
    assert _origin(bill, b) == (0, 1_000_000 - 7000, 0, 3)


@pytest.mark.parametrize("start_credit", ["0"])
def test_a_charge_is_split_into_purchased_other_and_uncovered(bill: Bill) -> None:
    """The split of every charge is recorded once; only the purchased part earns; a later purchase pays the deficit
    first; purchased + other - deficit is the settled balance."""
    referrer = new_id()
    bill.add_prices()
    _relate(bill, bill.org, referrer)
    _purchase(bill, bill.org, "0.001")
    _grant(bill, bill.org, "0.0005")
    first = _charge(bill, bill.org, 2000)
    _settle(bill, bill.org)
    assert _cover(bill, first) == (1000, 500, 500)
    assert _credits(bill, referrer)[0][2:5] == (1000, 10, 100)
    assert _origin(bill, bill.org)[:3] == (0, 0, 500)
    _purchase(bill, bill.org, "0.001")  # 500 pay the deficit
    _grant(bill, bill.org, "-0.0002")  # takes from the purchased credit: no other credit is left
    second = _charge(bill, bill.org, 300)
    _settle(bill, bill.org)
    assert _cover(bill, second) == (300, 0, 0)
    assert [row[2:5] for row in _credits(bill, referrer)] == [(1000, 10, 100), (300, 10, 30)]
    purchased, other, deficit, _n = _origin(bill, bill.org)
    assert (purchased, other, deficit) == (0, 0, 0)
    assert bill.account() == (purchased + other - deficit, purchased + other - deficit)


def test_nothing_while_the_feature_is_off_and_nothing_afterwards_for_those_charges(bill: Bill) -> None:
    """Off (staging and production): the split is recorded, nothing is credited; switched on later, only charges
    settled from then on earn, never the earlier ones."""
    referrer = new_id()
    bill.add_prices()
    _relate(bill, bill.org, referrer)
    _purchase(bill, bill.org, "1")
    before = _charge(bill, bill.org, 4000)
    _settle(bill, bill.org, on=False)
    assert _cover(bill, before) == (4000, 0, 0)
    assert _credits(bill, referrer) == []
    after = _charge(bill, bill.org, 6000)
    _settle(bill, bill.org, on=True)
    assert [row[0] for row in _credits(bill, referrer)] == [after]
    binding.unbind()
    assert binding.referral_on() is False


def test_nothing_while_billing_is_inactive(bill: Bill) -> None:
    """Without a price list in force nothing is credited (charges then exist only in a restored copy)."""
    referrer = new_id()
    _relate(bill, bill.org, referrer)
    _purchase(bill, bill.org, "1")
    charge = _charge(bill, bill.org, 4000)
    _settle(bill, bill.org)
    assert _cover(bill, charge) == (4000, 0, 0)
    assert _credits(bill, referrer) == []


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
    assert [row[0] for row in _credits(bill, referrer)] == [new]


def test_an_unrelated_organization_and_a_tiny_charge_earn_nothing(bill: Bill) -> None:
    bill.add_prices()
    _purchase(bill, bill.org, "1")
    unrelated = _charge(bill, bill.org, 4000)
    _settle(bill, bill.org)
    assert _cover(bill, unrelated) == (4000, 0, 0)
    assert bill.rows("SELECT count(*) FROM hub.referral_credit") == [(0,)]
    referrer = new_id()
    _relate(bill, bill.org, referrer)
    tiny = _charge(bill, bill.org, 4)  # 0.4 micro-USD rounds to nothing
    _settle(bill, bill.org)
    assert _cover(bill, tiny) == (4, 0, 0)
    assert _credits(bill, referrer) == []


def test_the_referrer_sees_the_invitation_and_nothing_of_the_referred_organization(bill: Bill) -> None:
    """Visibility (ADR-1104 section 5): the receiving organization's credit history names the invitation its user
    created, never the referred organization; the answer keeps its contract."""
    referred = new_id()
    bill.add_prices()
    _relate(bill, referred, bill.org)
    _purchase(bill, referred, "1")
    charge = _charge(bill, referred, 10_000)
    _settle(bill, referred)
    body = bill.scene.reader.browser.get(f"/v1/orgs/{bill.org}/billing").json()
    contracts_registry().validate("api/org-billing.response.json", body)
    assert body["credits"][0] == {
        "at": body["credits"][0]["at"],
        "kind": "referral",
        "amount_micro_usd": 1000,
        "balance_micro_usd": 5_001_000,
        "reason": None,
        "actor": "hub",
        "referral": {"invite_id": INVITE},
    }
    assert "referral" not in body["credits"][1]
    text = str(body)
    assert referred not in text
    assert charge not in text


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
    entry included; a negative balance is a deficit."""
    other = new_id()
    bill.add_prices()
    bill.settle()  # the account with the start credit
    bill.execute(
        "INSERT INTO hub.credit_account (org_id, balance_micro_usd, booked_micro_usd) VALUES (%s, -7, -7)", other
    )
    rows = {str(row[0]): row[1:5] for row in bill.rows(_statement("credit_origin"))}
    assert rows[bill.org] == (0, 5_000_000, 0, 1)
    assert rows[other] == (0, 0, 7, 0)
