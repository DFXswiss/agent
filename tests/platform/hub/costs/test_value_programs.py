"""U-HUB-costs-value-programs (ADR-1164 as amended on 2026-12-27): the AI value overview counts, prices and assigns the
subscriptions of both agent programs alike.

- one answer with a record of each kind: the same price and active time give the same cost, in the tiers, in the rows
  and on the page of the subscriptions, and each row offers the plans of its own provider only;
- the settings take a plan of the record's provider and none of the other one, for either kind;
- an organization's own records count and are assignable, another organization's are not; found by an index;
- the tiers are the closed list of the contract, and the migration that widens the stored lists keeps every row.

What one kind does alone is tested with either kind in `test_value_read.py` and `test_value_settings.py`, the times with
both in `test_lists_timing.py` and `test_value_timing.py`."""

from __future__ import annotations

import json
import shutil
from datetime import timedelta
from pathlib import Path
from typing import Any
from uuid import UUID

import psycopg
import pytest

from agent_hub.costs import periods, value
from agent_hub.crypto.encoding import format_time
from agent_hub.db import migrate
from agent_hub.db.migrate import load_migrations, run_migrate
from tests.platform.contracts.harness import CONTRACTS
from tests.platform.hub.billing.support import Bill
from tests.platform.hub.conftest import HubDatabase
from tests.platform.hub.costs.support import Costs
from tests.platform.hub.costs.value_support import Value, month_cost
from tests.platform.hub.orgs.support import new_id
from tests.platform.hub.subscription_addresses import org_address

H = timedelta(hours=1)
PRICE = 200_000_000
FIRST, SECOND = value.PLANS
MIGRATIONS = Path(migrate.__file__).with_name("migrations")
STEM = "20261227164258_ai_value_second_program_tiers"


@pytest.fixture
def ai(bill: Bill) -> Value:
    return Value(Costs(bill))


def _span(ai: Value, hours: int) -> dict[str, str]:
    top = ai.hour()
    return {"period": "range", "from": format_time(top - hours * H), "to": format_time(top)}


def _assign(ai: Value, *entries: tuple[str, str | None]) -> tuple[int, Any]:
    body = {"assignments": [{"subscription_id": record, "tier": tier} for record, tier in entries]}
    response = ai.put(body, contract=False)
    return response.status_code, response.json()


def _refused(pointer: str) -> tuple[int, Any]:
    return 400, {"error": "request_invalid", "detail": {"pointers": [pointer]}}


@pytest.mark.parametrize("served", [False, True], ids=["owned by the organization", "a member's own record"])
def test_the_same_price_and_active_time_cost_the_same(ai: Value, served: bool) -> None:
    top = ai.hour()
    _task, session = ai.costs.session()
    ai.tokens(session, top - H, 1000, 500)
    records = {}
    for kind, plans in value.PLANS.items():
        records[kind] = ai.record(kind, top - 12 * H, ai.scene.writer if served else None)
        if served:
            ai.served(records[kind], session, top - 2 * H)
        ai.price(plans[2], PRICE, top - 30 * H)
    written = ai.settings(
        {"assignments": [{"subscription_id": records[kind], "tier": plans[2]} for kind, plans in value.PLANS.items()]}
    )
    assert written["written"] == {"prices": 0, "assignments": 2}
    # the organization itself holds the record, or a member does: the same in the settings and in the overview
    owner = ai.scene.writer.id if served else ai.org
    for settings in (written, ai.stored().json()):
        assert {row["subscription_id"]: row["owner_id"] for row in settings["assignments"]} == dict.fromkeys(
            records.values(), owner
        )
    body = ai.read(**_span(ai, 24))
    each = month_cost(PRICE, 12 * H)
    assert body["subscription"]["cost_micro_usd"] == 2 * each > 0
    assert (body["subscription"]["subscriptions"], body["subscription"]["priced_subscriptions"]) == (2, 2)
    # the tiers and the rows differ in nothing but the tier, the record, its provider and what is offered for it
    first, second = body["tiers"]
    assert (first.pop("tier"), second.pop("tier")) == (value.PLANS[FIRST][2], value.PLANS[SECOND][2])
    assert first == second
    assert (first["cost_micro_usd"], first["share"], first["subscriptions"]) == (each, 0.5, 1)
    rows = {row.pop("subscription_id"): row for row in body["subscriptions"]}
    paged = ai.read(part="subscriptions", limit="10", **_span(ai, 24))["subscriptions"]
    assert {row.pop("subscription_id"): row for row in paged} == rows
    for (kind, plans), provider in zip(value.PLANS.items(), ("claude", "openai"), strict=True):
        row = rows[records[kind]]
        assert row.pop("provider") == provider
        assert (row.pop("tier"), row.pop("offered_tiers")) == (plans[2], list(plans))
    assert rows[records[FIRST]] == rows[records[SECOND]]
    assert rows[records[FIRST]] == {
        "created_at": format_time(top - 12 * H),
        "active_days": 0.5,
        "cost_micro_usd": each,
        "counted_by": "served" if served else "use",
        "owner_id": owner,
        "pool": False,
        "address": {"sealed": org_address(ai.org)},
    }


@pytest.mark.parametrize("kind", value.PLANS)
def test_a_subscription_takes_the_plans_of_its_provider_only(ai: Value, kind: str) -> None:
    """Every plan of the record's provider and none are taken, every plan of the other provider is refused with the
    pointer of its tier, and a refused write stores nothing of its other entries."""
    top = ai.hour()
    record, beside = ai.record(kind, top - 12 * H), ai.record(kind, top - 12 * H)
    foreign = [tier for tier in value.TIERS if tier not in value.PLANS[kind]]
    assert len(foreign) + len(value.PLANS[kind]) == len(value.TIERS)
    for tier in foreign:
        assert _assign(ai, (beside, None), (record, tier)) == _refused("/assignments/1/tier")
        assert _assign(ai, (record, tier), (beside, value.PLANS[kind][0])) == _refused("/assignments/0/tier")
    assert ai.stored().json()["assignments"] == []
    taken: tuple[str | None, ...] = (*value.PLANS[kind], None)
    for choice in taken:
        status, body = _assign(ai, (record, choice))
        assert (status, body["written"]["assignments"]) == (200, 1)
        assert [(row["subscription_id"], row["tier"]) for row in body["assignments"]] == [(record, choice)]


@pytest.mark.parametrize("served", [False, True], ids=["owned only", "owned and served"])
@pytest.mark.parametrize("used", [False, True], ids=["no use", "a use names it"])
@pytest.mark.parametrize("kind", value.PLANS)
def test_an_organization_counts_the_records_it_owns_and_no_others(
    ai: Value, kind: str, used: bool, served: bool
) -> None:
    """The ownership counts with and without a use that names the organization, also beside served sessions, and the
    answer is the same; `owner_id` names it to a client."""
    top = ai.hour()
    own, foreign = ai.record(kind, top - 12 * H), ai.record(kind, top - 12 * H)
    # the database names the organization in the use of its new record of the second program (`credential_org_use`)
    ai.costs.execute("DELETE FROM hub.subscription_use WHERE credential_id = %s", own)
    if used:
        ai.use(own, ai.org)
    if served:
        _task, session = ai.costs.session()
        ai.served(own, session, top - 2 * H)
    ai.costs.execute("UPDATE hub.credential SET owner_id = %s WHERE id = %s", new_id(), foreign)
    # a member's own record that never served the organization is the member's alone
    private = ai.record(kind, top - 12 * H, ai.scene.writer)
    body = ai.read(**_span(ai, 24))
    named = ("subscription_id", "counted_by", "owner_id", "pool")
    assert [tuple(row[name] for name in named) for row in body["subscriptions"]] == [
        (own, "both" if served else "use", ai.org, False)
    ]
    assert body["unassigned"]["subscriptions"] == 1
    plan = value.PLANS[kind][0]
    for other in (foreign, private):
        assert _assign(ai, (own, plan), (other, plan)) == _refused("/assignments/1/subscription_id")
    assert _assign(ai, (own, plan))[0] == 200


@pytest.mark.parametrize("kind", value.PLANS)
def test_a_members_further_record_counts_while_its_use_names_the_organization(ai: Value, kind: str) -> None:
    """The one rule of the shared subscriptions releases the records of both kinds: a member's record that does
    not serve the member's own sessions counts and is assignable by its use, one that names another organization not."""
    top = ai.hour()
    shared, elsewhere = (ai.record(kind, top - 12 * H, ai.scene.writer, own=False) for _ in range(2))
    ai.use(shared, ai.org)
    ai.use(elsewhere, new_id())
    [row] = ai.read(**_span(ai, 24))["subscriptions"]
    assert (row["subscription_id"], row["counted_by"], row["owner_id"]) == (shared, "use", ai.scene.writer.id)
    plan = value.PLANS[kind][0]
    assert _assign(ai, (shared, plan), (elsewhere, plan)) == _refused("/assignments/1/subscription_id")
    assert _assign(ai, (shared, plan))[0] == 200


def test_the_shared_example_of_a_settings_write_is_one_exchange(ai: Value) -> None:
    """The request `both-programs.json` with records of this database gets the answers of that name: the same rows
    written, prices, tiers and owners, a first price of none among them, in the write's answer and in the read after
    it. The first record belongs to the admin and counts by a served session, the second to the organization."""
    fixtures = CONTRACTS / "fixtures" / "api"
    sent, written, stored = (
        json.loads((fixtures / f"org-costs-value-{name}" / "valid" / "both-programs.json").read_text())
        for name in ("settings-put.request", "settings-put.response", "settings.response")
    )
    top = ai.hour()
    _task, session = ai.costs.session()
    private, own = ai.record(FIRST, top - 12 * H, ai.scene.admin), ai.record(SECOND, top - 12 * H)
    ai.served(private, session, top - 2 * H)
    first, second = (row["subscription_id"] for row in sent["assignments"])
    # the IDs of the example and those of this database
    ids = {first: private, second: own, written["org_id"]: ai.org, written["prices"][0]["set_by"]: ai.scene.admin.id}
    entries = [{**row, "subscription_id": ids[row["subscription_id"]]} for row in sent["assignments"]]
    answer = ai.settings({"prices": sent["prices"], "assignments": entries})
    assert answer["written"] == written["written"] == {"prices": 3, "assignments": 2}

    def prices(settings: dict[str, Any]) -> list[Any]:
        return [(row["tier"], row["monthly_price_micro_usd"]) for row in settings["prices"]]

    for got, example in ((answer, written), (ai.stored().json(), stored)):
        assert prices(got) == prices(example) == prices(sent)
        assert {
            row["subscription_id"]: (row["provider"], row["tier"], row["owner_id"]) for row in got["assignments"]
        } == {
            ids[row["subscription_id"]]: (row["provider"], row["tier"], ids[row["owner_id"]])
            for row in example["assignments"]
        }
        assert {row["owner_id"] for row in got["assignments"]} == {ai.scene.admin.id, ai.org}


def test_the_records_of_an_organization_are_found_by_an_index(ai: Value) -> None:
    ai.record(SECOND, ai.hour() - 12 * H)
    span = periods.span(period="7d", start=None, end=None, bucket=None, tz=None, now=ai.costs.now())
    params = value._params(UUID(ai.org), span, ai.costs.now(), {"released": [], "pooled": []})
    with ai.costs.hub.pool.connection() as connection, connection.transaction():
        connection.execute("SET LOCAL enable_seqscan = off")
        plan = "\n".join(str(row[0]) for row in connection.execute("EXPLAIN " + value._SUBSCRIPTIONS, params))
    assert "credential_owner_kinds" in plan, plan
    assert "Seq Scan on credential" not in plan, plan


def test_the_tiers_are_the_contracts() -> None:
    schema = json.loads((CONTRACTS / "api" / "org-costs-value.response.json").read_text())
    assert schema["$defs"]["tier"]["enum"] == list(value.TIERS)
    assert [tier for plans in value.PLANS.values() for tier in plans] == list(value.TIERS)
    offered = schema["properties"]["subscriptions"]["items"]["properties"]["offered_tiers"]
    assert offered["maxItems"] == schema["properties"]["tiers"]["maxItems"] == len(value.TIERS)
    for name in ("settings.response", "settings-put.response", "settings-put.request"):
        listed = json.loads((CONTRACTS / "api" / f"org-costs-value-{name}.json").read_text())
        assert listed["properties"]["prices"]["maxItems"] == len(value.TIERS)


ORG = "0190f0f0-0000-7000-8000-0000000000a1"
ADMIN = "0190f0f0-0000-7000-8000-0000000000b1"
STORED = (
    "SELECT 'price', xmin::text, p::text FROM hub.subscription_tier_price p"
    " UNION ALL SELECT 'assignment', xmin::text, a::text FROM hub.subscription_tier_assignment a ORDER BY 1, 3"
)


def _setting(writer: psycopg.Connection[Any], tier: str | None) -> None:
    """A price of the tier (none without a tier) and an assignment to it."""
    if tier is not None:
        writer.execute(
            "INSERT INTO hub.subscription_tier_price (org_id, tier, valid_from, monthly_price_micro_usd, set_by)"
            " VALUES (%s, %s, now(), 20000000, %s)",
            (ORG, tier, ADMIN),
        )
    writer.execute(
        "INSERT INTO hub.subscription_tier_assignment (org_id, credential_id, set_at, tier, set_by)"
        " VALUES (%s, %s, now(), %s, %s)",
        (ORG, new_id(), tier, ADMIN),
    )


def test_the_migration_keeps_every_setting_and_admits_the_second_providers_plans(
    hub_db: HubDatabase, tmp_path: Path
) -> None:
    """On the schema before it with data: every stored price and assignment stays the row it was (`xmin`), and both
    tables take the new plans afterwards and still no other text."""
    previous = tmp_path / "previous"
    previous.mkdir()
    before = [path for path in sorted(MIGRATIONS.glob("*.sql")) if path.stem < STEM]
    for path in before:
        shutil.copy(path, previous / path.name)
    assert run_migrate(hub_db.migrate_env(), directory=previous) == (f"applied {len(before)}", 0)
    with hub_db.connect(hub_db.writer_role, autocommit=True) as writer:
        for tier in (*value.PLANS[FIRST], None):
            _setting(writer, tier)
        with pytest.raises(psycopg.errors.CheckViolation):
            _setting(writer, value.PLANS[SECOND][0])
        stored = writer.execute(STORED).fetchall()
    assert len(stored) == 2 * len(value.PLANS[FIRST]) + 1
    assert run_migrate(hub_db.migrate_env()) == (f"applied {len(load_migrations())}", 0)
    with hub_db.connect(hub_db.writer_role, autocommit=True) as writer:
        assert writer.execute(STORED).fetchall() == stored
        for tier in value.PLANS[SECOND]:
            _setting(writer, tier)
        for table, column in (("price", "org_id, tier, valid_from"), ("assignment", "org_id, tier, set_at")):
            extra = "" if table == "price" else ", credential_id"
            values = "%s, 'openai_free', now(), %s" + ("" if table == "price" else ", gen_random_uuid()")
            with pytest.raises(psycopg.errors.CheckViolation, match=f"subscription_tier_{table}_tier_check"):
                writer.execute(
                    f"INSERT INTO hub.subscription_tier_{table} ({column}, set_by{extra}) VALUES ({values})",
                    (ORG, ADMIN),
                )
