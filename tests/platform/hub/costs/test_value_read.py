"""U-HUB-costs-value (ADR-1164 sections 2, 3 and 5; 03-api.md section 4.11b): the AI value overview.

- both views at once: the API value (the token rows' value) and the subscription value (the subscription cost of the
  span spread over its tokens), their prices per million tokens and the factor, per task, person, model and bucket;
- the subscriptions an organization counts (use mirror or served sessions), their active time, tiers and prices,
  price changes inside the span, a tier without a price, a subscription without a tier, a removed or later record;
- the span: half open, widened to its hour, day buckets of a half-hour zone, `today`;
- the rules of the lists: tasks without consumption, more than the caps, the orders per view;
- who reads: an admin with `subscriptions`, a member without, anyone else `404`, off the route does not exist.
"""

from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import UUID

import psycopg
import pytest

from agent_hub.costs import kept, periods, value
from agent_hub.crypto.encoding import b64u_encode, format_time
from tests.platform.contracts.harness import CONTRACTS
from tests.platform.hub import subscription_addresses as scenes
from tests.platform.hub.billing.support import Bill
from tests.platform.hub.conftest import switched_off
from tests.platform.hub.costs.support import OPUS, SONNET, Costs
from tests.platform.hub.costs.value_support import Value, even, month_cost
from tests.platform.hub.orgs.support import PlatformLog, insert_platform_entries, new_id
from tests.platform.hub.seeding import seeding
from tests.platform.hub.subscription_addresses import SEALED

H = timedelta(hours=1)


@pytest.fixture
def costs(bill: Bill) -> Costs:
    return Costs(bill)


@pytest.fixture
def ai(costs: Costs) -> Value:
    return Value(costs)


def _expected_assumptions(ai: Value, start: datetime, *extra: str) -> list[str]:
    since = ai.recorded_since()
    spread = ["spread_before_recorded_since"] if since is None or start < since else []
    return sorted([*value.ALWAYS, *extra, *spread])


@pytest.fixture
def valued(ai: Value) -> dict[str, Any]:
    """Two tasks with tokens over two days, a task with an empty row, and five subscription records: S1 named by the
    use mirror and serving (max_20x), S2 created inside the span and serving (pro), S3 named without a tier, S4 of
    another organization, S5 created after the span."""
    costs = ai.costs
    top = ai.hour()
    start, end = top - 48 * H, top
    task_a, a1 = costs.session(model=OPUS)
    task_b, b1 = costs.session(model=SONNET)
    task_c, c1 = costs.session()
    costs.execute("UPDATE hub.task SET assignee_id = %s WHERE id = %s", ai.scene.reader.id, task_a)
    ai.tokens(a1, top - 10 * H, 3_000_000, 9_000_000, OPUS)
    ai.tokens(a1, top - 5 * H, 1_000_000, 3_000_000, SONNET)
    ai.tokens(b1, top - 3 * H, 2_000_000, 5_000_000)
    ai.tokens(c1, top - 3 * H, 0, 0)
    s1 = ai.subscription(top - 100 * H)
    ai.use(s1, ai.org)
    ai.served(s1, a1, top - 10 * H)
    s2 = ai.subscription(top - 24 * H)
    ai.served(s2, b1, top - 3 * H)
    s3 = ai.subscription(top - 200 * H)
    ai.use(s3, ai.org, new_id())
    s4 = ai.subscription(top - 200 * H)
    ai.use(s4, new_id())
    s5 = ai.subscription(top + 2 * H)
    ai.use(s5, ai.org)
    answer = ai.settings(
        {
            "prices": [
                {"tier": "max_20x", "monthly_price_micro_usd": 200_000_000},
                {"tier": "pro", "monthly_price_micro_usd": 20_000_000},
            ],
            "assignments": [{"subscription_id": s1, "tier": "max_20x"}, {"subscription_id": s2, "tier": "pro"}],
        }
    )
    assert answer["written"] == {"prices": 2, "assignments": 2}
    params = {"period": "range", "from": format_time(start), "to": format_time(end), "tz": "UTC"}
    return {"a": task_a, "b": task_b, "c": task_c, "s": (s1, s2, s3, s4, s5), "params": params, "start": start}


def test_both_views_of_a_span(ai: Value, valued: dict[str, Any]) -> None:
    body = ai.read(**valued["params"])
    s1, s2, s3, _s4, _s5 = valued["s"]
    cost = month_cost(200_000_000, 48 * H) + month_cost(20_000_000, 24 * H)
    assert cost == 13_333_333 + 666_667
    assert body["totals"] == {"tokens": 6_000_000, "spread_tokens": 0, "tasks": 2, "people": 2}
    assert body["api"] == {
        "value_micro_usd": 17_000_000,
        "per_million_micro_usd": even(17_000_000 * 1_000_000, 6_000_000),
        "spread_micro_usd": 0,
        "bases": [],
    }
    assert body["subscription"] == {
        "value_micro_usd": cost,
        "per_million_micro_usd": even(cost * 1_000_000, 6_000_000),
        "cost_micro_usd": cost,
        "subscriptions": 3,
        "priced_subscriptions": 2,
    }
    assert (body["factor"], body["factor_reason"]) == (pytest.approx(17_000_000 / cost), None)
    # the tiers in their order, the price in force at the end of the span (set later: the first price reaches back)
    assert [(row["tier"], row["subscriptions"], row["cost_micro_usd"]) for row in body["tiers"]] == [
        ("pro", 1, 666_667),
        ("max_20x", 1, 13_333_333),
    ]
    pro, top = body["tiers"]
    assert (pro["active_days"], top["active_days"]) == (pytest.approx(1.0), pytest.approx(2.0))
    assert (top["monthly_price_micro_usd"], top["price_changes"]) == (200_000_000, 0)
    assert top["price_valid_from"] == format_time(ai.costs.now())
    assert top["share"] == pytest.approx(13_333_333 / cost)
    assert body["unassigned"] == {"subscriptions": 1, "active_days": pytest.approx(2.0)}
    # the subscriptions, only for the admin, most cost first
    assert [(row["subscription_id"], row["counted_by"], row["tier"]) for row in body["subscriptions"]] == [
        (s1, "both", "max_20x"),
        (s2, "served", "pro"),
        (s3, "use", None),
    ]
    assert [row["provider"] for row in body["subscriptions"]] == ["claude"] * 3
    assert "subscriptions_truncated" not in body
    # the tasks: the empty one is none
    rows = {row["task_id"]: row for row in body["tasks"]}
    assert set(rows) == {valued["a"], valued["b"]}
    assert (rows[valued["a"]]["tokens"], rows[valued["a"]]["api_micro_usd"]) == (4_000_000, 12_000_000)
    assert rows[valued["a"]]["subscription_micro_usd"] == even(4_000_000 * cost, 6_000_000)
    assert rows[valued["b"]]["subscription_micro_usd"] == even(2_000_000 * cost, 6_000_000)
    assert rows[valued["a"]]["responsible_id"] == ai.scene.reader.id
    assert [row["task_id"] for row in body["tasks"]] == [valued["a"], valued["b"]]
    assert body["tasks_more"] == 0
    people = {row["user_id"]: row for row in body["people"]}
    assert people[ai.scene.reader.id]["tokens_share"] == pytest.approx(4 / 6)
    assert people[ai.scene.reader.id]["api_share"] == pytest.approx(12 / 17)
    assert sum(row["tasks"] for row in body["people"]) == 2
    models = {row["model_id"]: row for row in body["models"]}
    assert set(models) == {OPUS, SONNET, None}
    assert body["models"][-1]["model_id"] is None
    assert (models[OPUS]["tokens"], models[OPUS]["api_micro_usd"]) == (3_000_000, 9_000_000)
    assert body["models_count"] == 3
    # the course: two day buckets plus the one that holds the start, adding up to the totals
    series = body["series"]
    assert len(series["buckets"]) == len(series["tokens"]) == len(series["api"]) == len(series["subscription"])
    assert (sum(series["tokens"]), sum(series["api"])) == (6_000_000, 17_000_000)
    assert sum(series["subscription"]) == pytest.approx(cost, abs=len(series["buckets"]))
    assert body["limits"] == {"tasks": 10, "people": 10, "models": 1000, "subscriptions": 1000}
    assert body["assumptions"] == _expected_assumptions(
        ai, valued["start"], "price_before_first_set", "subscriptions_without_tier"
    )
    # a member sees every figure but not the subscriptions; the read is logged
    member = ai.read(ai.scene.reader, **valued["params"])
    assert "subscriptions" not in member
    assert member["subscription"] == body["subscription"]
    logged = ai.costs.rows("SELECT count(*) FROM hub.audit WHERE action = 'read.org.costs.value'")
    assert logged[0][0] == 2


def test_a_price_change_a_tier_without_a_price_and_a_record_created_inside(ai: Value) -> None:
    costs = ai.costs
    top = ai.hour()
    _task, session = costs.session()
    ai.tokens(session, top - 2 * H, 1000, 50)
    changing = ai.subscription(top - 40 * H)
    ai.use(changing, ai.org)
    ai.assign(changing, "team_standard", top - 50 * H)
    ai.price("team_standard", 30_000_000, top - 30 * H)
    ai.price("team_standard", 60_000_000, top - 6 * H)
    unpriced = ai.subscription(top - 10 * H)
    ai.use(unpriced, ai.org)
    ai.assign(unpriced, "enterprise", top - 50 * H)
    ai.price("enterprise", None, top - 60 * H)
    later = ai.subscription(top - 20 * H)
    ai.use(later, ai.org)
    ai.assign(later, "pro", top - 50 * H)
    ai.assign(later, None, top - 49 * H)  # the newest assignment wins: no tier
    ai.price("max_5x", 100_000_000, top - 100 * H)  # a price, no subscription: listed
    start = top - 48 * H
    body = ai.read(period="range", **{"from": format_time(start), "to": format_time(top)})
    expected = even(30_000_000 * 34 * 3_600_000_000 + 60_000_000 * 6 * 3_600_000_000, value.MONTH_US)
    assert body["subscription"]["cost_micro_usd"] == expected == 1_916_667
    assert (body["subscription"]["subscriptions"], body["subscription"]["priced_subscriptions"]) == (3, 1)
    tiers = {row["tier"]: row for row in body["tiers"]}
    assert list(tiers) == ["max_5x", "team_standard", "enterprise"]
    assert (tiers["team_standard"]["monthly_price_micro_usd"], tiers["team_standard"]["price_changes"]) == (
        60_000_000,
        1,
    )
    assert tiers["team_standard"]["price_valid_from"] == format_time(top - 6 * H)
    assert (tiers["enterprise"]["subscriptions"], tiers["enterprise"]["monthly_price_micro_usd"]) == (1, None)
    assert tiers["enterprise"]["price_valid_from"] is None
    assert (tiers["max_5x"]["subscriptions"], tiers["max_5x"]["cost_micro_usd"]) == (0, 0)
    assert body["unassigned"] == {"subscriptions": 1, "active_days": pytest.approx(20 / 24)}
    assert body["subscription"]["value_micro_usd"] == expected
    assert body["tasks"][0]["subscription_micro_usd"] == expected
    assert body["assumptions"] == _expected_assumptions(
        ai, start, "price_before_first_set", "subscriptions_without_tier", "tiers_without_price"
    )


def test_the_admin_tells_the_subscriptions_apart(ai: Value) -> None:
    """Each counted subscription names its owner while the owner is an active member (the operator's pool and a
    stranger's record: null) and whether the operator's pool reaches the organization through it (a pool flag the rule
    does not honour - here no platform log grants the organization the pool - is false); a subscription only to look
    at (no use, never served) is not counted (`view_only_not_counted`)."""
    top = ai.hour()
    _task, session = ai.costs.session()
    ai.tokens(session, top - H, 10, 10)
    own = ai.subscription(top - 30 * H)
    ai.use(own, ai.org)
    pooled = ai.subscription(top - 30 * H, ai.scene.stranger)
    ai.use(pooled, pool=True)
    ai.served(pooled, session, top - H)
    ai.subscription(top - 30 * H, ai.scene.reader)  # view only: never named, never serving
    ai.use(ai.subscription(top - 30 * H, measured=False), ai.org)  # no outcome of its measurement yet: in no figure
    body = ai.read(period="range", **{"from": format_time(top - 2 * H), "to": format_time(top)})
    rows = {row["subscription_id"]: (row["owner_id"], row["pool"], row["counted_by"]) for row in body["subscriptions"]}
    assert rows == {own: (ai.scene.writer.id, False, "use"), pooled: (None, False, "served")}
    told = {row["subscription_id"]: row["address"]["sealed"]["sealed"] for row in body["subscriptions"]}
    assert told == {own: SEALED, pooled: SEALED}  # also the one whose owner is no member of the organization
    sealed = ai.address(pooled)
    page = ai.read(part="subscriptions", period="range", **{"from": format_time(top - 2 * H), "to": format_time(top)})
    told = {row["subscription_id"]: row["address"] for row in page["subscriptions"]}
    assert told[pooled] == {"sealed": {"org_id": ai.org, "epoch": 1, "sealed": sealed}}
    assert "view_only_not_counted" in body["assumptions"]
    # a record without an address in the organization is no row; its use and its price stay in the sums
    ai.hidden(pooled)
    span = {"from": format_time(top - 2 * H), "to": format_time(top)}
    left = ai.read(period="range", **span)
    assert [row["subscription_id"] for row in left["subscriptions"]] == [own]
    assert left["subscription"] == body["subscription"]
    page = ai.read(part="subscriptions", period="range", **span)
    assert ([row["subscription_id"] for row in page["subscriptions"]], page["total"]) == ([own], 1)


def test_a_record_from_before_that_needs_a_person_is_no_row_and_keeps_its_cost(
    ai: Value, owner: psycopg.Connection[Any]
) -> None:
    """Its use stays in the sums, so its cost stays beside it."""
    top = ai.hour()
    _task, session = ai.costs.session()
    ai.tokens(session, top - H, 10, 10)
    record = ai.subscription(top - 30 * H)
    ai.use(record, ai.org)
    ai.served(record, session, top - H)
    span = {"from": format_time(top - 2 * H), "to": format_time(top)}
    before = ai.read(period="range", **span)
    assert [row["subscription_id"] for row in before["subscriptions"]] == [record]
    scenes.legacy(owner, record)
    ai.costs.execute(
        "INSERT INTO hub.subscription_need (credential_id, owner_id, cause, blocker, since, fetched_at,"
        " device_id) SELECT id, owner_id, 'token_expired', 'manual', updated_at, updated_at, id"
        " FROM hub.credential WHERE id = %s",
        record,
    )
    left = ai.read(period="range", **span)
    assert (left["subscriptions"], left["subscription"]) == ([], before["subscription"])
    page = ai.read(part="subscriptions", period="range", **span)
    assert (page["subscriptions"], page["total"]) == ([], 0)


def _counted(ai: Value, params: dict[str, str]) -> dict[str, tuple[str, str | None, bool]]:
    body = ai.read(**params)
    assert body["subscription"]["subscriptions"] == len(body["subscriptions"])
    return {row["subscription_id"]: (row["counted_by"], row["owner_id"], row["pool"]) for row in body["subscriptions"]}


def _assignable(ai: Value, record: str) -> bool:
    response = ai.put({"assignments": [{"subscription_id": record, "tier": "pro"}]}, contract=False)
    assert response.status_code in (200, 400), response.text
    return response.status_code == 200


def test_a_use_mirror_counts_only_while_its_owner_is_an_active_member(ai: Value) -> None:
    """The use mirror is written by the owner's client and may name any organization: it counts only under the one
    rule of the shared subscriptions (`agent_hub.subscriptions.shared.released_in`, ADR-788 section 1), so only while
    its owner is an active member; a record that served a session in the span counts for that span all the same."""
    top = ai.hour()
    _task, session = ai.costs.session()
    ai.tokens(session, top - H, 1000, 500)
    params = _span(ai, 24)
    # a non-member's mirror names the organization: not counted, not assignable, nothing in the assumptions
    foreign = ai.subscription(top - 30 * H, ai.scene.stranger)
    ai.use(foreign, ai.org)
    assert _counted(ai, params) == {}
    body = ai.read(**params)
    assert (body["factor_reason"], body["unassigned"]["subscriptions"]) == ("no_subscriptions", 0)
    assert "subscriptions_without_tier" not in body["assumptions"]
    assert not _assignable(ai, foreign)
    # an active member's mirror: counted by its use, with its owner
    member = ai.subscription(top - 30 * H)
    ai.use(member, ai.org)
    # a member's primary record is no further record of the rule: its mirror adds nothing either
    primary = ai.subscription(top - 30 * H)
    ai.use(primary, ai.org)
    ai.costs.execute("UPDATE hub.credential SET is_primary = true WHERE id = %s", primary)
    # two records of a member who leaves: one served a session in the span, one never did
    serving = ai.subscription(top - 30 * H, ai.scene.reader)
    ai.use(serving, ai.org)
    ai.served(serving, session, top - 2 * H)
    quiet = ai.subscription(top - 30 * H, ai.scene.reader)
    ai.use(quiet, ai.org)
    reader = ai.scene.reader.id
    assert _counted(ai, params) == {
        member: ("use", ai.scene.writer.id, False),
        serving: ("both", reader, False),
        quiet: ("use", reader, False),
    }
    assert [_assignable(ai, record) for record in (member, primary, quiet)] == [True, False, True]
    ai.costs.execute(
        "UPDATE hub.org_member SET removed_seq = joined_seq + 100 WHERE org_id = %s AND principal_id = %s",
        ai.org,
        reader,
    )
    # left: its mirror adds nothing any more; the record that served still counts for the span it served, without
    # owner, and stays assignable; the other one is neither counted nor assignable
    assert _counted(ai, params) == {member: ("use", ai.scene.writer.id, False), serving: ("served", None, False)}
    assert [_assignable(ai, record) for record in (serving, quiet)] == [True, False]
    # a span the record did not serve in: not counted at all
    earlier = {"period": "range", "from": format_time(top - 30 * H), "to": format_time(top - 20 * H)}
    assert _counted(ai, earlier) == {member: ("use", ai.scene.writer.id, False)}


def _rows(plan: Any) -> list[float]:
    """The rows every node of an `EXPLAIN (ANALYZE, FORMAT JSON)` plan produced, over all its loops."""
    found = [plan["Actual Rows"] * plan["Actual Loops"]]
    for child in plan.get("Plans", []):
        found.extend(_rows(child))
    return found


def test_the_prices_are_summed_per_tier_not_per_subscription(ai: Value) -> None:
    """The price history only grows (a row per change): the read sums the prices once per tier and start of the active
    time, so no step of it joins every subscription to every price of its tier."""
    top = ai.hour()
    subs = [ai.subscription(top - 100 * H) for _ in range(60)]
    for record in subs:
        ai.use(record, ai.org)
        ai.assign(record, "pro", top - 100 * H)
    ai.costs.execute(
        "INSERT INTO hub.subscription_tier_price (org_id, tier, valid_from, monthly_price_micro_usd, set_by)"
        " SELECT %s, 'pro', %s - n * interval '1 minute', 20000000 + n, %s FROM generate_series(1, 600) n",
        ai.org,
        top,
        ai.scene.admin.id,
    )
    body = ai.read(period="range", **{"from": format_time(top - 24 * H), "to": format_time(top)})
    each = {row["cost_micro_usd"] for row in body["subscriptions"]}
    assert len(body["subscriptions"]) == 60
    assert len(each) == 1
    span = periods.span(period="7d", start=None, end=None, bucket=None, tz=None, now=ai.costs.now())
    params = value._params(UUID(ai.org), span, ai.costs.now(), {"released": [UUID(r) for r in subs], "pooled": []})
    with ai.costs.hub.pool.connection() as connection, connection.transaction():
        plan = connection.execute("EXPLAIN (ANALYZE, FORMAT JSON) " + value._SUBSCRIPTIONS, params).fetchone()
        assert plan is not None
        assert max(_rows(plan[0][0]["Plan"])) <= 60 + 600 + 1, json.dumps(plan[0], indent=1)


def test_a_subscription_counted_only_because_it_served(ai: Value) -> None:
    """A record the rule does not release - a member's own primary record, a former member's further record without a
    use mirror - counts for a span in which it served one of the organization's sessions (`served`), not for a span it
    did not serve in, and stays assignable; a record that served only another organization never counts."""
    top = ai.hour()
    _task, session = ai.costs.session()
    ai.tokens(session, top - H, 1000, 500)
    primary = ai.subscription(top - 100 * H)
    ai.costs.execute("UPDATE hub.credential SET is_primary = true WHERE id = %s", primary)
    ai.served(primary, session, top - 2 * H)
    ai.served(primary, session, top - 80 * H)
    former = ai.subscription(top - 100 * H, ai.scene.stranger)
    ai.served(former, session, top - 3 * H)
    foreign = ai.subscription(top - 100 * H, ai.scene.reader)
    ai.served(foreign, session, top - 2 * H, org=new_id())
    assert _counted(ai, _span(ai, 24)) == {
        primary: ("served", ai.scene.writer.id, False),
        former: ("served", None, False),
    }
    # a span only the primary record served in; a span neither served in
    middle = {"period": "range", "from": format_time(top - 90 * H), "to": format_time(top - 70 * H)}
    assert _counted(ai, middle) == {primary: ("served", ai.scene.writer.id, False)}
    quiet = {"period": "range", "from": format_time(top - 60 * H), "to": format_time(top - 30 * H)}
    assert _counted(ai, quiet) == {}
    assert [_assignable(ai, record) for record in (primary, former, foreign)] == [True, True, False]


def test_the_operators_pool_counts_as_the_rule_releases_it(ai: Value) -> None:
    """A record in the operator's pool counts by its use exactly when the one rule releases it for the organization:
    the verified platform log grants the organization the operator's subscriptions and the owner holds the platform
    role `operator` (ADR-788 section 1, ADR-079); the owner need not be a member and is then not shown. `pool` is true
    only when the pool reaches the organization under the rule, as `use.pool` of the shared list."""
    top = ai.hour()
    _task, session = ai.costs.session()
    ai.tokens(session, top - H, 1000, 500)
    params = _span(ai, 24)
    pooled = ai.subscription(top - 30 * H, ai.scene.stranger)
    ai.use(pooled, pool=True)
    # a member's record whose mirror names the organization and sets the pool flag; the member is no operator
    flagged = ai.subscription(top - 30 * H)
    ai.use(flagged, ai.org, pool=True)
    # a pool record of a non-member that served a session of the organization in the span
    serving = ai.subscription(top - 30 * H, ai.scene.stranger)
    ai.use(serving, pool=True)
    ai.served(serving, session, top - 2 * H)
    counted = {flagged: ("use", ai.scene.writer.id, False), serving: ("served", None, False)}
    assert _counted(ai, params) == counted
    assert not _assignable(ai, pooled)
    log = PlatformLog()
    log.add("root", pub=b64u_encode(log.root.public_key().public_bytes_raw()))
    log.add("org_operator_subscriptions", org=ai.org, granted=True)
    insert_platform_entries(ai.costs.hub.pool, log.entries, ai.costs.hub.clock())
    # granted, but the owner is no operator: the rule releases nothing more, the flags still count for nothing
    assert _counted(ai, params) == counted
    assert not _assignable(ai, pooled)
    log.add("role_grant", subject=ai.scene.stranger.id, role="operator")
    insert_platform_entries(ai.costs.hub.pool, log.entries[2:], ai.costs.hub.clock(), first=2)
    assert _counted(ai, params) == counted | {pooled: ("use", None, True), serving: ("both", None, True)}
    assert _assignable(ai, pooled)


def test_no_tokens_and_no_subscriptions(ai: Value) -> None:
    """An empty span: the prices per million tokens and the factor are null, nothing is divided by zero."""
    body = ai.read()
    assert body["totals"] == {"tokens": 0, "spread_tokens": 0, "tasks": 0, "people": 0}
    assert body["api"]["per_million_micro_usd"] is None
    assert body["subscription"] == {
        "value_micro_usd": 0,
        "per_million_micro_usd": None,
        "cost_micro_usd": 0,
        "subscriptions": 0,
        "priced_subscriptions": 0,
    }
    assert (body["factor"], body["tiers"], body["tasks"], body["models"], body["subscriptions"]) == (
        None,
        [],
        [],
        [],
        [],
    )
    assert {"no_tokens", "no_subscriptions"} <= set(body["assumptions"])
    assert body["factor_reason"] == "no_subscriptions"  # before no_tokens: the first that applies
    assert body["period"] == "today"


def test_a_subscription_cost_without_tokens(ai: Value) -> None:
    """A priced subscription and no tokens: the cost is named, its value 0, the prices and the factor null."""
    top = ai.hour()
    record = ai.subscription(top - 30 * H)
    ai.use(record, ai.org)
    ai.assign(record, "pro", top - 30 * H)
    ai.price("pro", 30_000_000, top - 30 * H)
    body = ai.read(period="range", **{"from": format_time(top - 24 * H), "to": format_time(top)})
    assert body["subscription"]["cost_micro_usd"] == 1_000_000
    assert (body["subscription"]["value_micro_usd"], body["subscription"]["per_million_micro_usd"]) == (0, None)
    assert (body["factor"], body["factor_reason"]) == (None, "no_tokens")
    assert sum(body["series"]["subscription"]) == 0
    assert "price_before_first_set" not in body["assumptions"]


def test_the_factor_reasons_are_the_contracts() -> None:
    """The codes of `factor_reason`, in the order the hub tries them, are the closed list of the contract."""
    schema = json.loads((CONTRACTS / "api" / "org-costs-value.response.json").read_text())
    listed = schema["properties"]["factor_reason"]["anyOf"][0]["enum"]
    assert tuple(listed) == value.FACTOR_REASONS


def _span(ai: Value, hours: int) -> dict[str, str]:
    top = ai.hour()
    return {"period": "range", "from": format_time(top - hours * H), "to": format_time(top)}


def test_no_priced_subscription_names_why_there_is_no_factor(ai: Value) -> None:
    """Counted subscriptions, one without a tier and one whose tier has no price: no cost, no factor."""
    top = ai.hour()
    _task, session = ai.costs.session()
    ai.tokens(session, top - H, 1000, 500)
    untiered = ai.subscription(top - 30 * H)
    ai.use(untiered, ai.org)
    unpriced = ai.subscription(top - 30 * H)
    ai.use(unpriced, ai.org)
    ai.assign(unpriced, "max_5x", top - 30 * H)
    body = ai.read(**_span(ai, 24))
    assert (body["subscription"]["subscriptions"], body["subscription"]["priced_subscriptions"]) == (2, 0)
    assert (body["factor"], body["factor_reason"]) == (None, "no_priced_subscription")
    assert {"tiers_without_price", "subscriptions_without_tier"} <= set(body["assumptions"])


def test_a_tier_priced_at_zero_names_a_cost_of_zero(ai: Value) -> None:
    """A tier priced at 0 USD and a subscription without a tier beside it: one priced subscription, a cost of 0."""
    top = ai.hour()
    _task, session = ai.costs.session()
    ai.tokens(session, top - H, 1000, 500)
    free = ai.subscription(top - 30 * H)
    ai.use(free, ai.org)
    ai.assign(free, "pro", top - 30 * H)
    ai.price("pro", 0, top - 30 * H)
    untiered = ai.subscription(top - 30 * H)
    ai.use(untiered, ai.org)
    body = ai.read(**_span(ai, 24))
    assert (body["subscription"]["priced_subscriptions"], body["subscription"]["cost_micro_usd"]) == (1, 0)
    assert (body["factor"], body["factor_reason"]) == (None, "subscription_cost_zero")
    assert "tiers_without_price" not in body["assumptions"]
    assert "subscriptions_without_tier" in body["assumptions"]


def test_a_price_cleared_inside_the_span_still_values_the_time_before(ai: Value) -> None:
    """The admin clears a tier's price inside the span: its subscription counts with the earlier price for the time it
    was in force, so it is no subscription without a price, although the tier shows none at the span's end."""
    top = ai.hour()
    _task, session = ai.costs.session()
    ai.tokens(session, top - H, 1000, 500)
    record = ai.subscription(top - 30 * H)
    ai.use(record, ai.org)
    ai.assign(record, "max_20x", top - 30 * H)
    ai.price("max_20x", 300_000_000, top - 30 * H)
    ai.price("max_20x", None, top - 12 * H)
    body = ai.read(**_span(ai, 24))
    expected = month_cost(300_000_000, 12 * H)
    assert body["subscription"]["cost_micro_usd"] == expected == 5_000_000
    assert body["subscription"]["priced_subscriptions"] == 1
    (tier,) = body["tiers"]
    assert (tier["tier"], tier["monthly_price_micro_usd"], tier["price_changes"], tier["cost_micro_usd"]) == (
        "max_20x",
        None,
        1,
        expected,
    )
    assert "tiers_without_price" not in body["assumptions"]
    assert (body["factor"], body["factor_reason"]) == (pytest.approx(500 / expected), None)


def test_the_span_is_half_open_and_widened_to_its_hour(ai: Value) -> None:
    costs = ai.costs
    top = ai.hour()
    _task, session = costs.session()
    ai.tokens(session, top - 2 * H, 1, 10)  # on from (after the widening)
    ai.tokens(session, top - H, 2, 20)
    ai.tokens(session, top, 4, 40)  # on to: outside
    body = ai.read(period="range", **{"from": format_time(top - 2 * H + timedelta(minutes=30)), "to": format_time(top)})
    assert body["from"] == format_time(top - 2 * H)
    assert (body["totals"]["tokens"], body["api"]["value_micro_usd"]) == (3, 30)
    assert body["bucket"] == "day"
    hourly = ai.read(period="range", bucket="hour", **{"from": format_time(top - 2 * H), "to": format_time(top + H)})
    assert hourly["series"]["tokens"] == [1, 2, 4]
    # today is the caller's day: the hour of the clock is in it, the day before is not
    ai.tokens(session, top - 48 * H, 8, 80)
    midnight = top.replace(hour=0)
    rows = ((top - 48 * H, 8), (top - 2 * H, 1), (top - H, 2), (top, 4))
    assert ai.read()["totals"]["tokens"] == sum(quantity for hour, quantity in rows if hour >= midnight)


def test_day_buckets_of_a_half_hour_zone(ai: Value) -> None:
    """A day of Asia/Kolkata (UTC+05:30) starts at 18:30 UTC: the hour starting 18:00 UTC is in the day before."""
    _task, session = ai.costs.session()
    first = datetime(2026, 11, 1, 0, tzinfo=UTC)
    ai.tokens(session, datetime(2026, 11, 1, 18, tzinfo=UTC), 1, 1)
    ai.tokens(session, datetime(2026, 11, 1, 19, tzinfo=UTC), 2, 2)
    body = ai.read(
        period="range",
        bucket="day",
        tz="Asia/Kolkata",
        **{"from": format_time(first), "to": "2026-11-03T00:00:00.000Z"},
    )
    assert body["series"]["buckets"] == [
        "2026-10-31T18:30:00.000Z",
        "2026-11-01T18:30:00.000Z",
        "2026-11-02T18:30:00.000Z",
    ]
    assert body["series"]["tokens"] == [1, 2, 0]
    assert body["time_zone"] == "Asia/Kolkata"


def test_more_than_a_thousand_tasks_are_all_counted(ai: Value) -> None:
    costs = ai.costs
    top = ai.hour()
    with seeding(costs.hub.pool) as connection:  # the test's own bulk rows, off the hub's timed pool
        connection.execute(
            "INSERT INTO hub.task (id, org_id, wg_id, owner_id, state, created_at, state_at, last_activity_at, number)"
            " SELECT ('01930000-0000-7000-8000-' || lpad(to_hex(i), 12, '0'))::uuid, %s, %s, %s, 'idle', %s, %s, %s,"
            " 100000 + i FROM generate_series(1, 1001) i",
            (ai.org, ai.scene.wg, ai.scene.writer.id, top, top, top),
        )
        connection.execute(
            "INSERT INTO hub.cost_hour (hour, session_id, task_id, org_id, wg_id, source, model_id, price_id, quantity,"
            " value_micro_usd, spread) SELECT %s, ('01930000-0000-7000-9000-' || lpad(to_hex(t.number), 12, '0'))"
            "::uuid, t.id, t.org_id, t.wg_id, 'tokens', '', 0, 1,"
            " t.number - 100000, false FROM hub.task t WHERE t.number > 100000",
            (top - H,),
        )
    params = {"period": "range", "from": format_time(top - 2 * H), "to": format_time(top)}
    body = ai.read(**params)
    assert (body["totals"]["tasks"], body["totals"]["tokens"]) == (1001, 1001)
    assert (len(body["tasks"]), body["tasks_more"]) == (10, 991)
    assert body["tasks"][0]["api_micro_usd"] == 1001
    assert "tasks_truncated" not in body
    every = ai.read(tasks="all", **params)
    assert (len(every["tasks"]), every["tasks_more"], every["tasks_truncated"]) == (1000, 1, True)
    assert every["limits"]["tasks"] == 1000
    assert every["api"]["value_micro_usd"] == 1001 * 1002 // 2


def test_the_orders_of_each_view(ai: Value) -> None:
    costs = ai.costs
    top = ai.hour()
    tasks = []
    for tokens, api, model in ((300, 100, "m-1"), (100, 300, "m-2"), (200, 200, "m-3")):
        task, session = costs.session()
        ai.tokens(session, top - H, tokens, api, model)
        tasks.append(task)
    first, second, third = tasks
    costs.execute("UPDATE hub.task SET assignee_id = %s WHERE id = %s", ai.scene.reader.id, first)
    costs.execute("UPDATE hub.task SET assignee_id = %s WHERE id = %s", ai.scene.admin.id, second)
    record = ai.subscription(top - 30 * H)
    ai.use(record, ai.org)
    ai.assign(record, "pro", top - 30 * H)
    ai.price("pro", 30_000_000, top - 30 * H)
    params = {"period": "range", "from": format_time(top - 2 * H), "to": format_time(top)}

    def order(**sort: str) -> list[str]:
        return [row["task_id"] for row in ai.read(**params, **sort)["tasks"]]

    assert order() == [second, third, first]
    assert order(tasks_sort="api_asc") == [first, third, second]
    assert order(tasks_sort="tokens_desc") == [first, third, second]
    assert order(tasks_sort="subscription_desc") == [first, third, second]
    assert order(tasks_sort="subscription_asc") == [second, third, first]
    numbers = [ai.costs.rows("SELECT number FROM hub.task WHERE id = %s", task)[0][0] for task in tasks]
    assert order(tasks_sort="number_asc") == [task for _n, task in sorted(zip(numbers, tasks, strict=True))]
    people = ai.read(**params, people_sort="tokens_desc")["people"]
    assert [row["user_id"] for row in people] == [ai.scene.reader.id, ai.scene.writer.id, ai.scene.admin.id]
    people = ai.read(**params, people_sort="subscription_asc")["people"]
    assert [row["user_id"] for row in people] == [ai.scene.admin.id, ai.scene.writer.id, ai.scene.reader.id]
    assert len({row["tasks"] for row in ai.read(**params, people_sort="tasks_desc")["people"]}) == 1
    models = ai.read(**params, models_sort="tokens_asc")["models"]
    assert [row["model_id"] for row in models] == ["m-2", "m-3", "m-1"]
    models = ai.read(**params, models_sort="subscription_desc")["models"]
    assert [row["model_id"] for row in models] == ["m-1", "m-3", "m-2"]
    assert [row["model_id"] for row in ai.read(**params)["models"]] == ["m-2", "m-3", "m-1"]
    for name, text in (
        ("tasks_sort", "computed_desc"),
        ("tasks_sort", "api"),
        ("people_sort", "number_desc"),
        ("models_sort", "number_desc"),
        ("people", "some"),
        ("tasks", "some"),
        ("period", "90d"),
    ):
        response = ai.get(params={name: text}, contract=False)
        assert (response.status_code, response.json()) == (
            400,
            {"error": "request_invalid", "detail": {"pointers": [f"/{name}"]}},
        ), name


def test_the_caps_of_the_lists(ai: Value, monkeypatch: pytest.MonkeyPatch) -> None:
    costs = ai.costs
    top = ai.hour()
    for model in ("m-1", "m-2"):
        _task, session = costs.session()
        ai.tokens(session, top - H, 10, 10, model)
    costs.execute("UPDATE hub.task SET assignee_id = %s WHERE id = %s", ai.scene.reader.id, _task)
    # the first one, never measured, is not listed and takes no place of a listed one
    records = [ai.subscription(top - 30 * H, measured=index > 0) for index in range(3)]
    for record in records:
        ai.use(record, ai.org)
    params = {"period": "range", "from": format_time(top - 2 * H), "to": format_time(top)}
    monkeypatch.setattr(value, "PEOPLE_OVERVIEW", 1)
    short = ai.read(**params)
    assert (len(short["people"]), short["people_more"]) == (1, 1)
    monkeypatch.setattr(value, "PEOPLE_MAX", 1)
    monkeypatch.setattr(value, "MODELS_MAX", 1)
    monkeypatch.setattr(value, "SUBSCRIPTIONS_MAX", 1)
    cut = ai.read(people="all", **params)
    assert (cut["people_truncated"], cut["models_truncated"], cut["subscriptions_truncated"]) == (True, True, True)
    assert (cut["models_count"], len(cut["models"]), len(cut["subscriptions"])) == (2, 1, 1)
    assert cut["subscriptions"][0]["subscription_id"] == records[1]
    assert cut["limits"] == {"tasks": 10, "people": 1, "models": 1, "subscriptions": 1}


def test_recorded_values_name_their_bases(ai: Value) -> None:
    """Tokens recorded through the real outbox: the platform access reports its own cost (`provider`), and a
    back-filled hour counts as spread."""
    costs = ai.costs
    _task, session = costs.session(model=OPUS)
    costs.usage(session, input_tokens=100, output_tokens=50, cache_read_tokens=0, cache_write_tokens=0,
                thinking_tokens=0, cost_micro_usd=700)  # fmt: skip
    ai.tokens(session, ai.hour() - 3 * H, 10, 5, OPUS, spread=True)
    costs.hub.clock.advance(1)
    body = ai.read(period="range", **{"from": format_time(ai.hour() - 4 * H)})
    assert body["api"]["bases"] == ["provider"]
    assert "api_value_provider_cost" in body["assumptions"]
    assert (body["totals"]["spread_tokens"], body["api"]["spread_micro_usd"]) == (10, 5)
    assert (body["totals"]["tokens"], body["api"]["value_micro_usd"]) == (160, 705)


def test_who_reads_the_value(ai: Value) -> None:
    for response in (ai.get(ai.scene.stranger, contract=False),):
        assert (response.status_code, response.json()) == (404, {"error": "not_found"})
    for org in (new_id(), "not-an-id"):
        response = ai.scene.admin.browser.get(f"/v1/orgs/{org}/costs/value", extensions={"contract": False})
        assert (response.status_code, response.json()) == (404, {"error": "not_found"})


@switched_off
def test_switched_off_the_routes_do_not_exist(costs: Costs) -> None:
    ai = Value(costs)
    for response in (ai.get(contract=False), ai.put({"prices": []}, contract=False)):
        assert (response.status_code, response.json()) == (404, {"error": "not_found"})


def test_the_statements_read_by_index(ai: Value) -> None:
    """The answer must come within the page budget (CONTRIBUTING "Every page within 100 ms"): the token rows are read
    by the organization and hour (`cost_hour_org_hour`), never by a scan of the whole table; the served subscriptions:
    `test_the_served_subscriptions_are_found_by_probes`."""
    top = ai.hour()
    span = periods.span(period="7d", start=None, end=None, bucket=None, tz=None, now=ai.costs.now())
    released: dict[str, list[UUID]] = {"released": [], "pooled": []}
    params = value._params(UUID(ai.org), span, ai.costs.now(), released)
    _task, session = ai.costs.session()
    ai.tokens(session, top - H, 1, 1)
    with ai.costs.hub.pool.connection() as connection, connection.transaction():
        connection.execute("SET LOCAL enable_seqscan = off")
        for source, index in ((kept.HOURS, "cost_hour_org_hour"), (kept.DAYS, "cost_day_delta_org_hour")):
            statement = value._base(source, *value._SETS) + value._TOTALS
            plan = "\n".join(str(row[0]) for row in connection.execute("EXPLAIN " + statement, params))
            assert index in plan, plan
            assert "Seq Scan on cost_" not in plan, plan


USAGE_ROWS = (
    "INSERT INTO hub.subscription_usage (credential_id, owner_id, user_id, org_id, session_id, slot, requests,"
    " input_tokens, output_tokens, cache_read_tokens, cache_write_tokens)"
    " SELECT c.id, c.owner_id, c.owner_id, %s, gen_random_uuid(), %s - n * interval '5 minutes', 1, 10, 0, 0, 0"
    " FROM hub.credential c, generate_series(0, %s - 1) n WHERE c.id = %s"
)
"""`count` usage rows of a record for an organization, one session each, every five minutes back from a slot."""


def _usage_scans(plan: Any) -> list[dict[str, Any]]:
    """Every node of an `EXPLAIN (ANALYZE, FORMAT JSON)` plan that reads `hub.subscription_usage`."""
    found = [plan] if plan.get("Relation Name") == "subscription_usage" else []
    for child in plan.get("Plans", []):
        found.extend(_usage_scans(child))
    return found


def test_the_served_subscriptions_are_found_by_probes(ai: Value) -> None:
    """`hub.subscription_usage` only grows (five-minute slots, one row per session): the read finds the subscriptions
    that served the organization in the span, and the write's check whether a named one ever served it, by probes of
    `subscription_usage_org_credential` (`org_id`, `credential_id`, `slot`), at most two rows per subscription read,
    never the usage rows themselves (ADR-1191 section 4; ADR-1164 "Consequences")."""
    top = ai.hour()
    _task, session = ai.costs.session()
    ai.tokens(session, top - H, 1, 1)
    primary = ai.subscription(top - 200 * H)
    ai.costs.execute("UPDATE hub.credential SET is_primary = true WHERE id = %s", primary)
    serving = ai.subscription(top - 200 * H, ai.scene.reader)
    before = ai.subscription(top - 200 * H, ai.scene.reader)  # served only before the span
    foreign = ai.subscription(top - 200 * H, ai.scene.stranger)  # served another organization only
    rare = ai.subscription(top - 200 * H, ai.scene.stranger)  # mostly another organization, once at the span's start
    other = new_id()
    start = ai.costs.now() - 7 * 24 * H
    for record, org, slot, count in (
        (primary, ai.org, top - H, 3_000),
        (serving, ai.org, top - H, 3_000),
        (before, ai.org, top - 200 * H, 3_000),
        (foreign, other, top - H, 3_000),
        (primary, other, top - H, 3_000),
        (rare, other, top - H, 1_900),
        (rare, ai.org, start + H, 1),
    ):
        with seeding(ai.costs.hub.pool) as connection:  # the test's own bulk rows, off the hub's timed pool
            connection.execute(USAGE_ROWS, (org, slot, count, record))
    with ai.costs.hub.pool.connection() as connection:
        connection.autocommit = True
        connection.execute("VACUUM ANALYZE hub.subscription_usage")
    span = periods.span(period="7d", start=None, end=None, bucket=None, tz=None, now=ai.costs.now())
    params = value._params(UUID(ai.org), span, ai.costs.now(), {"released": [], "pooled": []})
    named = (primary, serving, before, foreign, rare)
    check = {"org": UUID(ai.org), "ids": [UUID(r) for r in named], "released": []}
    with ai.costs.hub.pool.connection() as connection, connection.transaction():
        for statement, args, found in (
            (value._SUBSCRIPTIONS, params, {primary, serving, rare}),
            (value._COUNTED_EVER, check, {primary, serving, before, rare}),
        ):
            assert {str(row[0]) for row in connection.execute(statement, args).fetchall()} == found
            plan = connection.execute("EXPLAIN (ANALYZE, FORMAT JSON) " + statement, args).fetchone()
            assert plan is not None
            scans = _usage_scans(plan[0][0]["Plan"])
            assert scans, plan
            for scan in scans:
                assert scan.get("Index Name") == "subscription_usage_org_credential", json.dumps(plan[0], indent=1)
            # the rows the scans read: returned or removed by a filter, at most two per named or found subscription
            read = sum((scan["Actual Rows"] + scan.get("Rows Removed by Filter", 0)) * scan["Actual Loops"]
                       for scan in scans)  # fmt: skip
            assert read <= 2 * len(named) + 1, json.dumps(plan[0], indent=1)


def test_round_even() -> None:
    assert [value.round_even(n, 2) for n in (1, 3, 5, 7)] == [0, 2, 2, 4]
    assert value.per_million(1, 0) is None
    assert value.per_million(3, 2_000_000) == 2
