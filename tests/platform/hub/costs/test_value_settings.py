"""U-HUB-costs-value-settings (ADR-1164 section 4; 03-api.md section 4.11b): the monthly prices per subscription tier
and the tiers of subscriptions an organization admin writes.

- every entry that changes the newest stored value adds a row, nothing is updated or deleted, a repeat adds nothing;
- two writes at the same clock keep their order (the second one a microsecond later);
- the audit row names the rows written and the tiers whose price changed;
- the refusals: the form (unknown fields, tiers, negative prices, empty lists, a tier or subscription twice), a
  subscription the organization does not count, a caller who is no admin of a known organization (`403`), an unknown
  organization (`404`);
- the read of the settings: a member who is no admin `403`, a non-member `404` (the read rule of 03-api.md section 1).
"""

from __future__ import annotations

from datetime import timedelta
from typing import Any

import psycopg
import pytest

from agent_hub.costs import routes, value
from agent_hub.crypto.encoding import format_time
from tests.platform.hub.billing.support import Bill
from tests.platform.hub.costs.support import Costs
from tests.platform.hub.costs.value_support import Value
from tests.platform.hub.orgs.support import new_id
from tests.platform.hub.subscription_addresses import SEALED

H = timedelta(hours=1)


@pytest.fixture
def ai(bill: Bill) -> Value:
    return Value(Costs(bill))


@pytest.fixture
def records(ai: Value) -> tuple[str, str, str]:
    """A subscription named by the use mirror, one that served a session of the organization, and one of another
    organization."""
    top = ai.hour()
    named = ai.subscription(top - 10 * H)
    ai.use(named, ai.org)
    serving = ai.subscription(top - 10 * H)
    _task, session = ai.costs.session()
    ai.served(serving, session, top - 2 * H)
    foreign = ai.subscription(top - 10 * H)
    ai.use(foreign, new_id())
    ai.served(foreign, session, top - 2 * H, org=new_id())
    return named, serving, foreign


def _audit(ai: Value) -> list[Any]:
    return [
        row[0]
        for row in ai.costs.rows("SELECT detail FROM hub.audit WHERE action = 'org.ai_value_settings' ORDER BY seq")
    ]


def test_the_settings_keep_their_history(ai: Value, records: tuple[str, str, str]) -> None:
    named, serving, _foreign = records
    now = ai.costs.now()
    sealed = ai.address(named)
    first = ai.settings(
        {
            "prices": [{"tier": "max_20x", "monthly_price_micro_usd": 200_000_000}],
            "assignments": [{"subscription_id": named, "tier": "max_20x"}, {"subscription_id": serving, "tier": None}],
        }
    )
    # no assignment before and none asked for: nothing to write for `serving`
    assert first["written"] == {"prices": 1, "assignments": 1}
    assert first["prices"] == [
        {
            "tier": "max_20x",
            "monthly_price_micro_usd": 200_000_000,
            "valid_from": format_time(now),
            "set_by": ai.scene.admin.id,
        }
    ]
    assert first["assignments"] == [
        {
            "subscription_id": named,
            "provider": "claude",
            "tier": "max_20x",
            "set_at": format_time(now),
            "set_by": ai.scene.admin.id,
            "owner_id": ai.scene.writer.id,
            "address": {"sealed": {"org_id": ai.org, "epoch": 1, "sealed": sealed}},
        }
    ]
    assert _audit(ai) == [{"prices": 1, "assignments": 1, "tiers": "max_20x"}]
    # the same again: nothing written, no audit row
    again = ai.settings({"prices": [{"tier": "max_20x", "monthly_price_micro_usd": 200_000_000}]})
    assert again["written"] == {"prices": 0, "assignments": 0}
    assert len(_audit(ai)) == 1
    # a change at the same clock: one microsecond after the newest row; the tier list's order in the answer
    changed = ai.settings(
        {
            "prices": [
                {"tier": "max_20x", "monthly_price_micro_usd": None},
                {"tier": "pro", "monthly_price_micro_usd": 20_000_000},
            ],
            "assignments": [{"subscription_id": named, "tier": None}, {"subscription_id": serving, "tier": "pro"}],
        }
    )
    assert changed["written"] == {"prices": 2, "assignments": 2}
    assert [(row["tier"], row["monthly_price_micro_usd"]) for row in changed["prices"]] == [
        ("pro", 20_000_000),
        ("max_20x", None),
    ]
    later = format_time(now + timedelta(microseconds=1))
    assert changed["prices"][1]["valid_from"] == later
    tiers = {row["subscription_id"]: (row["tier"], row["set_at"]) for row in changed["assignments"]}
    assert tiers == {named: (None, later), serving: ("pro", format_time(now))}
    assert _audit(ai)[-1] == {"prices": 2, "assignments": 2, "tiers": "pro,max_20x"}
    assignments_only = ai.settings({"assignments": [{"subscription_id": named, "tier": "enterprise"}]})
    assert assignments_only["written"] == {"prices": 0, "assignments": 1}
    assert _audit(ai)[-1] == {"prices": 0, "assignments": 1}
    rows = ai.costs.rows("SELECT count(*) FROM hub.subscription_tier_price WHERE org_id = %s", ai.org)
    assert rows[0][0] == 3
    with pytest.raises(psycopg.Error):
        ai.costs.execute("DELETE FROM hub.subscription_tier_price WHERE org_id = %s", ai.org)


def _records(ai: Value, count: int, created: Any) -> list[str]:
    """`count` further records of `writer` whose use mirror names the organization, written in one statement each."""
    ids = [new_id() for _ in range(count)]
    ai.costs.execute(
        "INSERT INTO hub.credential (id, owner_id, kind, version, epoch, header_text, ct, sig, updated_at, created_at,"
        " is_primary) SELECT id, %s, 'claude_subscription', 1, 1, 'h', decode(repeat('00', 32), 'hex'),"
        " decode(repeat('00', 64), 'hex'), %s, %s, false FROM unnest(%s::uuid[]) AS id",
        ai.scene.writer.id,
        created,
        created,
        ids,
    )
    ai.costs.execute(
        "INSERT INTO hub.subscription_use (credential_id, owner_id, pool, orgs, set_at)"
        " SELECT id, owner_id, false, %s::jsonb, updated_at FROM hub.credential WHERE id = ANY(%s::uuid[])",
        f'["{ai.org}"]',
        ids,
    )
    return ids


def test_a_write_at_the_cap_writes_only_what_changes(ai: Value) -> None:
    """The largest body the contract allows (every tier, `ASSIGNMENTS_MAX` assignments), mixed changed and unchanged
    entries: one row per change, nothing for the rest; one entry more is refused by the form."""
    now = ai.costs.now()
    before = now - H
    subs = _records(ai, routes.ASSIGNMENTS_MAX, now - 10 * H)
    ai.price("pro", 20_000_000, before)
    for index, sub in enumerate(subs):
        if index % 4 == 0:
            ai.assign(sub, "pro", before)
        elif index % 4 == 1:
            ai.assign(sub, None, before)
    # a newest row ahead of the hub's clock: the new row goes one microsecond past it
    ai.assign(subs[3], "max_20x", now + H)
    wanted = {
        # unchanged: the same tier, no tier again, no row and no tier asked for; changed: a tier where another or none
        sub: ("enterprise" if index % 8 == 4 else "pro")
        if index % 4 == 0
        else (None if index % 4 in (1, 2) else "max_5x")
        for index, sub in enumerate(subs)
    }
    prices: list[dict[str, Any]] = [
        {"tier": "pro", "monthly_price_micro_usd": 20_000_000},  # unchanged
        {"tier": "max_5x", "monthly_price_micro_usd": None},  # a first price of none is a row
        {"tier": "max_20x", "monthly_price_micro_usd": 200_000_000},
        {"tier": "team_standard", "monthly_price_micro_usd": 30_000_000},
        {"tier": "team_premium", "monthly_price_micro_usd": 150_000_000},
        {"tier": "enterprise", "monthly_price_micro_usd": routes.PRICE_MAX},
    ]
    assert len(prices) == len(value.TIERS)
    changed = [sub for index, sub in enumerate(subs) if index % 4 == 3 or index % 8 == 4]
    body = ai.settings(
        {"prices": prices, "assignments": [{"subscription_id": sub, "tier": tier} for sub, tier in wanted.items()]}
    )
    assert body["written"] == {"prices": 5, "assignments": len(changed)}
    assert _audit(ai) == [
        {"prices": 5, "assignments": len(changed), "tiers": "max_5x,max_20x,team_standard,team_premium,enterprise"}
    ]
    stored = {row["subscription_id"]: row for row in body["assignments"]}
    assert len(stored) == routes.ASSIGNMENTS_MAX - routes.ASSIGNMENTS_MAX // 4  # the subscriptions with a row
    for sub, tier in wanted.items():
        assert stored.get(sub, {"tier": None})["tier"] == tier
    assert stored[subs[3]]["set_at"] == format_time(now + H + timedelta(microseconds=1))
    assert {stored[sub]["set_at"] for sub in changed if sub != subs[3]} == {format_time(now)}
    assert {stored[sub]["set_at"] for sub in subs[:2]} == {format_time(before)}
    written = ai.costs.rows(
        "SELECT count(*) FILTER (WHERE set_at >= %s), count(*) FROM hub.subscription_tier_assignment WHERE org_id = %s",
        now,
        ai.org,
    )
    assert written == [(len(changed) + 1, routes.ASSIGNMENTS_MAX // 2 + len(changed) + 1)]
    assert [(row["tier"], row["monthly_price_micro_usd"]) for row in body["prices"]] == [
        (entry["tier"], entry["monthly_price_micro_usd"]) for entry in prices
    ]
    # the same body again changes nothing
    assert ai.settings(
        {"prices": prices, "assignments": [{"subscription_id": s, "tier": t} for s, t in wanted.items()]}
    )["written"] == {"prices": 0, "assignments": 0}
    assert len(_audit(ai)) == 1
    # one entry above the cap is refused by the form of the body
    over = [{"subscription_id": new_id(), "tier": "pro"} for _ in range(routes.ASSIGNMENTS_MAX + 1)]
    response = ai.put({"assignments": over}, contract=False)
    assert (response.status_code, response.json()["error"]) == (400, "request_invalid")


def test_each_assignment_names_the_provider_of_its_record(ai: Value, records: tuple[str, str, str]) -> None:
    """The provider family of the record's program; null for a record that is gone (SUB-PROVIDER), also while a record
    of another kind has its ID."""
    now, gone = ai.costs.now(), new_id()
    second = ai.subscription(now, kind="openai_subscription")
    other = ai.subscription(now, kind="github")
    for record in (records[0], second, gone, other):
        ai.assign(record, "pro", now)
    found = {row["subscription_id"]: row for row in ai.stored().json()["assignments"]}
    named = {record: row["provider"] for record, row in found.items()}
    assert named == {records[0]: "claude", second: "openai", gone: None, other: None}
    assert found[other]["owner_id"] is None


def test_the_stored_settings_are_read_by_an_admin(ai: Value, records: tuple[str, str, str]) -> None:
    """`GET /v1/orgs/{org}/costs/value/settings`: the newest price of every tier with a price row and the newest tier of
    every subscription with an assignment row, each with its owner while the owner is an active member; the refusals
    of the write; read-logged."""
    named, serving, _foreign = records
    empty = ai.stored()
    assert (empty.status_code, empty.json()["prices"], empty.json()["assignments"]) == (200, [], [])
    written = ai.settings(
        {
            "prices": [
                {"tier": "pro", "monthly_price_micro_usd": 20_000_000},
                {"tier": "max_5x", "monthly_price_micro_usd": None},
            ],
            "assignments": [{"subscription_id": named, "tier": "pro"}, {"subscription_id": serving, "tier": "max_5x"}],
        }
    )
    ai.settings({"prices": [{"tier": "pro", "monthly_price_micro_usd": 25_000_000}]})
    # the owner of `serving` leaves the organization's member view: the record of a stranger keeps no owner
    ai.costs.execute("UPDATE hub.credential SET owner_id = %s WHERE id = %s", ai.scene.stranger.id, serving)
    body = ai.stored().json()
    assert body["org_id"] == ai.org
    assert body["at"] == format_time(ai.costs.now())
    assert [(row["tier"], row["monthly_price_micro_usd"]) for row in body["prices"]] == [
        ("pro", 25_000_000),
        ("max_5x", None),
    ]
    owners = {row["subscription_id"]: (row["tier"], row["owner_id"]) for row in body["assignments"]}
    assert owners == {named: ("pro", ai.scene.writer.id), serving: ("max_5x", None)}
    assert [row["subscription_id"] for row in body["assignments"]] == sorted(owners)
    # each row names its address, also the one whose owner is no member (any more); without one there is no row
    told = {row["subscription_id"]: row["address"]["sealed"]["sealed"] for row in body["assignments"]}
    assert told == {named: SEALED, serving: SEALED}
    ai.hidden(serving)
    assert [row["subscription_id"] for row in ai.stored().json()["assignments"]] == [named]
    assert written["assignments"][0]["owner_id"] is not None
    # a read (03-api.md section 1): a member who is no admin is refused, anyone else learns nothing of the organization
    response = ai.stored(ai.scene.writer, contract=False)
    assert (response.status_code, response.json()) == (403, {"error": "forbidden"})
    response = ai.stored(ai.scene.stranger, contract=False)
    assert (response.status_code, response.json()) == (404, {"error": "not_found"})
    response = ai.scene.admin.browser.get(f"/v1/orgs/{new_id()}/costs/value/settings", extensions={"contract": False})
    assert response.status_code == 404
    response = ai.scene.admin.browser.get("/v1/orgs/not-an-id/costs/value/settings", extensions={"contract": False})
    assert (response.status_code, response.json()) == (404, {"error": "not_found"})
    # the read log (agent_hub.http.readlog, ADR-063 section 3): the admin's first successful read is a row of its own;
    # the two after it have the same read key (actor, result, organization, target, no query) inside the window, so they
    # only count, and ending the window writes one `audit.repeat` with that count
    admin = ai.scene.admin.id
    logged = ai.costs.rows(
        "SELECT seq, actor_id::text, org_id::text FROM hub.audit"
        " WHERE action = 'read.org.costs.value.settings' AND result = 'ok' ORDER BY seq"
    )
    assert [(actor, org) for _seq, actor, org in logged] == [(admin, ai.org)]
    assert ai.costs.hub.flush_read_log() >= 1
    repeats = ai.costs.rows(
        "SELECT actor_id::text, org_id::text, detail FROM hub.audit WHERE action = 'audit.repeat'"
        " AND detail->>'action' = 'read.org.costs.value.settings' ORDER BY seq"
    )
    assert repeats == [
        (
            admin,
            ai.org,
            {"action": "read.org.costs.value.settings", "repeats": 2, "first_seq": logged[0][0], "window_s": 300},
        )
    ]
    # the refusals are rows of their own (another result, actor or organization: other keys)
    denied = ai.costs.rows(
        "SELECT actor_id::text FROM hub.audit WHERE action = 'read.org.costs.value.settings' AND result = 'denied'"
        " ORDER BY seq"
    )
    assert [actor for (actor,) in denied] == [ai.scene.writer.id, ai.scene.stranger.id, admin, admin]


@pytest.mark.parametrize(
    ("body", "pointer"),
    [
        ({}, "/prices"),
        ({"prices": [{"tier": "pro", "monthly_price_micro_usd": 1}, {"tier": "pro", "monthly_price_micro_usd": 2}]},
         "/prices/1/tier"),
    ],
)  # fmt: skip
def test_the_rules_a_schema_cannot_state(ai: Value, body: dict[str, Any], pointer: str) -> None:
    response = ai.put(body, contract=False)
    assert (response.status_code, response.json()) == (
        400,
        {"error": "request_invalid", "detail": {"pointers": [pointer]}},
    )


def test_refusals(ai: Value, records: tuple[str, str, str]) -> None:
    named, _serving, foreign = records
    refused: tuple[dict[str, Any], ...] = (
        {"prices": []},
        {"prices": [{"tier": "basic", "monthly_price_micro_usd": 1}]},
        {"prices": [{"tier": "pro", "monthly_price_micro_usd": -1}]},
        {"prices": [{"tier": "pro", "monthly_price_micro_usd": 1.5}]},
        {"prices": [{"tier": "pro", "monthly_price_micro_usd": 1}], "valid_from": "x"},
        {"assignments": [{"subscription_id": "not-an-id", "tier": "pro"}]},
    )
    for body in refused:
        response = ai.put(body, contract=False)
        assert (response.status_code, response.json()["error"]) == (400, "request_invalid"), body
    twice = ai.put(
        {"assignments": [{"subscription_id": named, "tier": "pro"}, {"subscription_id": named, "tier": None}]},
        contract=False,
    )
    assert twice.json() == {"error": "request_invalid", "detail": {"pointers": ["/assignments/1/subscription_id"]}}
    # a use mirror naming the organization counts only while its owner is an active member (ADR-788 section 1): a
    # non-member's mirror, and the mirror of a member who left, name records the organization does not count
    stranger = ai.subscription(ai.hour(), ai.scene.stranger)
    ai.use(stranger, ai.org)
    left = ai.subscription(ai.hour(), ai.scene.reader)
    ai.use(left, ai.org)
    assert ai.put({"assignments": [{"subscription_id": left, "tier": "pro"}]}).status_code == 200
    ai.costs.execute(
        "UPDATE hub.org_member SET removed_seq = joined_seq + 100 WHERE org_id = %s AND principal_id = %s",
        ai.org,
        ai.scene.reader.id,
    )
    for record in (foreign, new_id(), stranger, left):
        response = ai.put(
            {"assignments": [{"subscription_id": named, "tier": "pro"}, {"subscription_id": record, "tier": "pro"}]},
            contract=False,
        )
        assert response.json() == {
            "error": "request_invalid",
            "detail": {"pointers": ["/assignments/1/subscription_id"]},
        }
    body = {"prices": [{"tier": "pro", "monthly_price_micro_usd": 1}]}
    # the write rule of 03-api.md section 1: no admin of a known organization, a member or not, 403
    for caller in (ai.scene.writer, ai.scene.stranger):
        response = ai.put(body, caller, contract=False)
        assert (response.status_code, response.json()) == (403, {"error": "forbidden"})
    response = ai.scene.admin.browser.put(
        f"/v1/orgs/{new_id()}/costs/value/settings", json=body, extensions={"contract": False}
    )
    assert response.status_code == 404
    assert ai.costs.rows("SELECT count(*) FROM hub.subscription_tier_price")[0][0] == 0
    # only the assignment of the member's record before the member left was written
    assert _audit(ai) == [{"prices": 0, "assignments": 1}]
