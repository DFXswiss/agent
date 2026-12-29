"""U-HUB-costs-fields (03-api.md section 4.11b): every field of both answers carries its own, non-trivial value.

One task of `writer` with a cost of every kind that the other suites leave at 0 - disk, Mac and egress at their market
prices, tokens, a token charge and a runtime charge of different size - so that each field has a value no other field
has, and a field that is replaced by 0, an empty value, a constant or a neighbour's value fails here (review 1 at
8b32562: the sweep of every field). The amounts are chosen so the hub's rounding is exact: a quantity of whole units of
a price (`agent_hub.consumption.prices.DIVISORS`) costs that many times the price.
"""

from __future__ import annotations

from datetime import timedelta
from typing import Any

import pytest

from agent_hub.consumption import prices
from agent_hub.costs import record
from agent_hub.crypto.encoding import format_time
from tests.platform.hub.billing.support import Bill
from tests.platform.hub.costs.support import Costs

COMPUTED = {"tokens": 700, "vcpu": 0, "memory": 0, "disk": 1_000_000, "mac": 1_200_000, "egress": 360_000}
"""The computed amounts of the scene: 2 GiB-months of disk at 0.50, 1 Mac hour at 1.20, 3 GiB of egress at 0.12."""
REAL = {"tokens": 300, "runtime": 900}
COMPUTED_TOTAL = sum(COMPUTED.values())
REAL_TOTAL = sum(REAL.values())


@pytest.fixture
def costs(bill: Bill) -> Costs:
    return Costs(bill)


@pytest.fixture
def scene(costs: Costs) -> dict[str, Any]:
    hour = costs.now().replace(minute=0, second=0, microsecond=0) - timedelta(hours=1)
    ids = {
        resource: costs.price(resource, usd, hour - timedelta(hours=1))
        for resource, usd in (("disk", "0.5"), ("mac", "1.2"), ("egress", "0.12"))
    }
    task, session = costs.session()
    with costs.hub.pool.connection() as connection, connection.transaction():
        record.add(connection, session, hour, "tokens", 10, model="m-1", value=COMPUTED["tokens"])
        for resource, units in (("disk", 2), ("mac", 1), ("egress", 3)):
            record.add(connection, session, hour, resource, units * prices.DIVISORS[resource], price_id=ids[resource])
    costs.charge_tokens(session, REAL["tokens"], "m-1")
    costs.charge(session, REAL["runtime"])  # 1000 ms of runtime
    costs.hub.clock.advance(1)
    wg = costs.rows("SELECT wg_id::text FROM hub.task WHERE id = %s", task)[0][0]
    return {"task": task, "wg": wg, "hour": hour}


def _by_type() -> dict[str, Any]:
    """`by_type` of the scene: the largest amount first, each with its share, quantity in its price's unit and unit."""
    return {
        "computed": [
            {"type": "mac", "amount_micro_usd": 1_200_000, "share": pytest.approx(1_200_000 / COMPUTED_TOTAL),
             "quantity": pytest.approx(1.0), "unit": "hour", "unpriced_quantity": 0},
            {"type": "disk", "amount_micro_usd": 1_000_000, "share": pytest.approx(1_000_000 / COMPUTED_TOTAL),
             "quantity": pytest.approx(2.0), "unit": "gib_month", "unpriced_quantity": 0},
            {"type": "egress", "amount_micro_usd": 360_000, "share": pytest.approx(360_000 / COMPUTED_TOTAL),
             "quantity": pytest.approx(3.0), "unit": "gib", "unpriced_quantity": 0},
            {"type": "tokens", "amount_micro_usd": 700, "share": pytest.approx(700 / COMPUTED_TOTAL),
             "quantity": 10, "unit": "tokens", "unpriced_quantity": 0},
        ],
        "real": [
            {"type": "runtime", "amount_micro_usd": 900, "share": pytest.approx(0.75),
             "quantity": pytest.approx(1000 / prices.HOUR_MS), "unit": "hour"},
            {"type": "tokens", "amount_micro_usd": 300, "share": pytest.approx(0.25), "quantity": 1, "unit": "tokens"},
        ],
    }  # fmt: skip


def _totals() -> dict[str, Any]:
    return {
        "real_micro_usd": REAL_TOTAL,
        "computed_micro_usd": COMPUTED_TOTAL,
        "real": {f"{kind}_micro_usd": amount for kind, amount in REAL.items()},
        "computed": {**{f"{source}_micro_usd": amount for source, amount in COMPUTED.items()}, "spread_micro_usd": 0},
        "held_ms": 0,
        "tokens": 10,
        "unpriced": [],
        "tasks": 1,
    }


def test_every_field_of_the_overview(costs: Costs, scene: dict[str, Any]) -> None:
    body = costs.overview(period="7d", bucket="hour")
    writer, task = costs.scene.writer.id, scene["task"]
    assert (body["org_id"], body["currency"], body["at"]) == (costs.org, "USD", format_time(costs.now()))
    assert (body["period"], body["bucket"], body["time_zone"]) == ("7d", "hour", "UTC")
    assert body["totals"] == _totals() | {"people": 1, "without_task": {"real_micro_usd": 0, "charges": 0}}
    assert body["by_type"] == _by_type()
    assert body["models"] == [
        {
            "model_id": "m-1",
            "model_label": None,
            "tokens": 10,
            "computed_micro_usd": 700,
            "share": 1.0,
            "real_micro_usd": 300,
        }
    ]
    assert body["by_person"] == [
        {
            "user_id": writer,
            "real_micro_usd": REAL_TOTAL,
            "computed_micro_usd": COMPUTED_TOTAL,
            "real_share": 1.0,
            "computed_share": 1.0,
            "tasks": 1,
            "computed": COMPUTED,
            "real": REAL,
        }
    ]
    number = int(costs.rows("SELECT number FROM hub.task WHERE id = %s", task)[0][0])
    assert body["top_tasks"] == [
        {
            "task_id": task,
            "number": number,
            "wg_id": scene["wg"],
            "readable": True,
            "responsible_id": writer,
            "real_micro_usd": REAL_TOTAL,
            "computed_micro_usd": COMPUTED_TOTAL,
        }
    ]
    hour = body["series"]["buckets"].index(format_time(scene["hour"]))
    for source, amount in COMPUTED.items():
        assert body["series"]["computed"][source][hour] == amount, source
    assert {resource: sum(values) for resource, values in body["series"]["computed"].items()} == COMPUTED
    assert {kind: sum(values) for kind, values in body["series"]["real"].items()} == REAL


def test_every_field_of_a_persons_answer(costs: Costs, scene: dict[str, Any]) -> None:
    writer, task = costs.scene.writer.id, scene["task"]
    body = costs.person(writer, period="7d")
    assert (body["org_id"], body["user_id"], body["at"]) == (costs.org, writer, format_time(costs.now()))
    assert (body["period"], body["bucket"]) == ("7d", "day")
    assert body["totals"] == _totals()
    assert body["by_type"] == _by_type()
    number = int(costs.rows("SELECT number FROM hub.task WHERE id = %s", task)[0][0])
    state, status = costs.rows("SELECT state, status FROM hub.task WHERE id = %s", task)[0]
    assert body["tasks"] == [
        {
            "task_id": task,
            "number": number,
            "wg_id": scene["wg"],
            "readable": True,
            "state": state,
            "status": status,
            "real_micro_usd": REAL_TOTAL,
            "computed_micro_usd": COMPUTED_TOTAL,
            "computed": COMPUTED,
            "real": REAL,
            "held_ms": 0,
            "tokens": 10,
        }
    ]
    assert body["next"] is None
    # another person of the same organization: their own ID, none of the writer's figures
    other = costs.person(costs.scene.admin.id, period="7d")
    assert (other["org_id"], other["user_id"], other["tasks"]) == (costs.org, costs.scene.admin.id, [])
    assert other["totals"]["computed_micro_usd"] == 0
