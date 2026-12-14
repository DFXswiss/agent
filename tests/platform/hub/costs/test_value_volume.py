"""The token consumption of the volume data set (`scripts/hub_test_volume.py`, `Seeder.value`; ADR-1164, KOR-35): the
AI value overview of the volume org lists tasks, people and models over the last 30 days, the counted subscriptions
with their tiers, a price change and a tier without a price - and the seed's sizes reach past the lists' caps."""

from __future__ import annotations

from datetime import timedelta
from typing import Any

import pytest

from agent_hub.costs import read
from agent_hub.crypto.ids import uuid7
from agent_hub.crypto.keys import Identity
from tests.platform.hub.billing.support import Bill
from tests.platform.hub.costs.support import Costs
from tests.platform.hub.costs.value_support import Value
from tests.platform.hub.test_volume_cache import Director, script

H = timedelta(hours=1)
COUNTS = {"value_tasks": 20, "value_hours": 3, "value_people": 2, "value_subscriptions": 5}


@pytest.fixture
def ai(bill: Bill) -> Value:
    return Value(Costs(bill))


def test_the_seed_reaches_past_the_caps_of_the_lists() -> None:
    volume: Any = script("hub_test_volume")
    # the caps of the AI value lists are the cost monitoring's (ADR-1164 section 5)
    assert volume.COUNTS["value_tasks"] > read.TASKS_MAX  # `tasks_more` and `tasks_truncated` show
    assert volume.COUNTS["value_people"] > read.PEOPLE_OVERVIEW  # `people_more` shows
    assert volume.COUNTS["value_subscriptions"] > len(volume.VALUE_TIERS)  # every tier, one without a price
    assert volume.COUNTS["value_tasks"] <= volume.COUNTS["tasks"] - 2 - volume.COUNTS["live_sessions"]
    assert volume.COUNTS["value_people"] <= volume.COUNTS["members"]
    assert volume.COUNTS["value_subscriptions"] <= volume.COUNTS["shared_subscriptions"]


def test_the_volume_seed_fills_the_ai_value_overview(ai: Value, monkeypatch: pytest.MonkeyPatch) -> None:
    volume: Any = script("hub_test_volume")
    scene = ai.scene
    monkeypatch.setattr(volume, "now", ai.costs.now)  # the seed writes at the hub's clock
    seeder = volume.Seeder(Director(ai.costs.hub.pool))
    founder = volume.Actor(scene.admin.id, "user", Identity.generate())
    seeder.org = volume.Org(ai.org, scene.wg, founder)
    seeder.device = volume.Actor(scene.device.id, "device", Identity.generate())
    at = ai.costs.now()
    tasks = [str(uuid7()) for _ in range(COUNTS["value_tasks"] + 3)]
    for task in tasks:
        ai.costs.execute(
            "INSERT INTO hub.task (id, org_id, wg_id, owner_id, state, created_at, state_at, last_activity_at)"
            " VALUES (%s, %s, %s, %s, 'idle', %s, %s, %s)",
            task,
            ai.org,
            scene.wg,
            scene.admin.id,
            at - 40 * 24 * H,
            at,
            at,
        )
    records = [ai.subscription(at - H) for _ in range(COUNTS["value_subscriptions"] + 1)]
    for record in records:
        ai.use(record, ai.org)
    people = [scene.writer.id, scene.reader.id, scene.stranger.id]  # beyond `value_people`: not chosen

    seeder.value(seeder.org, tasks, people, records, COUNTS)

    # the sessions: one stopped session per task with consumption, its hours inside the last 29 days
    stopped = ai.costs.rows(
        "SELECT s.state, count(DISTINCT s.id), count(*), min(c.hour), max(c.hour) FROM hub.session s"
        " JOIN hub.cost_hour c ON c.session_id = s.id AND c.task_id = s.task_id WHERE s.org_id = %s"
        " AND c.source = 'tokens' AND c.hour >= s.created_at AND c.hour < s.ended_at GROUP BY s.state",
        ai.org,
    )
    top = ai.hour()
    assert len(stopped) == 1
    state, sessions, hours, first, last = stopped[0]
    assert (state, sessions, hours) == ("stopped", COUNTS["value_tasks"], COUNTS["value_tasks"] * COUNTS["value_hours"])
    assert top - volume.VALUE_SPAN_HOURS * H <= first
    assert last <= top - H
    transitions = ai.costs.rows(
        "SELECT t.seq, t.state, count(*) FROM hub.session_transition t JOIN hub.session s ON s.id = t.session_id"
        " WHERE s.org_id = %s AND s.state = 'stopped' GROUP BY t.seq, t.state ORDER BY t.seq",
        ai.org,
    )
    assert transitions == [(1, "working", COUNTS["value_tasks"]), (2, "stopped", COUNTS["value_tasks"])]

    body = ai.read(period="30d", tasks="all", people="all")
    tokens = ai.costs.rows("SELECT sum(quantity), sum(value_micro_usd) FROM hub.cost_hour WHERE org_id = %s", ai.org)
    assert (body["totals"]["tokens"], body["api"]["value_micro_usd"]) == tuple(int(n) for n in tokens[0])
    assert (body["totals"]["tasks"], body["tasks_more"], len(body["tasks"])) == (COUNTS["value_tasks"], 0, 20)
    assert {row["task_id"] for row in body["tasks"]} == set(tasks[: COUNTS["value_tasks"]])
    # the founder answers for every third task (no assignee), the two chosen people for the others
    people_tasks = {row["user_id"]: row["tasks"] for row in body["people"]}
    assert people_tasks == {scene.admin.id: 7, scene.writer.id: 7, scene.reader.id: 6}
    # every model of the list, the unknown one last
    models = [row["model_id"] for row in body["models"]]
    assert models[-1] is None
    assert set(models[:-1]) == {model for model, _rate in volume.VALUE_MODELS}
    rates = dict(volume.VALUE_MODELS)
    for row in body["models"][:-1]:
        assert row["api_micro_usd"] == row["tokens"] * rates[row["model_id"]]
    # the subscriptions: five with a tier, one without; the priced tiers changed their price inside the span
    assert body["subscription"]["subscriptions"] == COUNTS["value_subscriptions"] + 1
    assert body["subscription"]["priced_subscriptions"] == 4
    assert body["unassigned"]["subscriptions"] == 1
    tiers = {row["tier"]: row for row in body["tiers"]}
    assert list(tiers) == ["pro", "max_5x", "max_20x", "team_standard", "team_premium"]
    for tier, _before, inside in volume.VALUE_PRICES:
        assert (tiers[tier]["subscriptions"], tiers[tier]["monthly_price_micro_usd"]) == (1, inside)
        assert tiers[tier]["price_changes"] == 1
        assert tiers[tier]["cost_micro_usd"] > 0
    assert (tiers["team_premium"]["subscriptions"], tiers["team_premium"]["monthly_price_micro_usd"]) == (1, None)
    assert body["subscription"]["cost_micro_usd"] == sum(row["cost_micro_usd"] for row in body["tiers"])
    assert {"tiers_without_price", "subscriptions_without_tier"} <= set(body["assumptions"])
    created = sorted(row["created_at"] for row in body["subscriptions"] if row["tier"] is not None)
    assert created[0] < created[-1]
    assert body["factor"] is not None
