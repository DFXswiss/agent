"""The figures per model name every model by the label of the hub's catalog (`model_label`), of every registered
provider alike: the cost monitoring (03-api.md section 4.11b), the AI value overview and the consumption of a task."""

from __future__ import annotations

from datetime import timedelta
from typing import Any
from uuid import UUID

import pytest

from agent_hub.agents.pinning import family_of
from agent_hub.consumption import read
from agent_hub.subscription_kinds import BY_KIND
from tests.platform.hub.billing.support import Bill
from tests.platform.hub.costs.support import Costs
from tests.platform.hub.costs.value_support import Value
from tests.platform.kind_cases import each_kind

NAMELESS = "model-without-a-name"


@pytest.fixture
def costs(bill: Bill) -> Costs:
    return Costs(bill)


def _named(rows: list[dict[str, Any]]) -> dict[str | None, str | None]:
    return {row["model_id"]: row["model_label"] for row in rows}


@each_kind()
def test_every_figure_of_a_model_names_it(costs: Costs, subscription_kind: str) -> None:
    catalog = costs.hub.config.model_catalog
    family = BY_KIND[subscription_kind].family
    model = next(model for model in catalog.models() if family_of(catalog, model) == family)
    names = {model: catalog.models()[model]["label"], NAMELESS: None, None: None}
    assert names[model] != model
    value = Value(costs)
    hour = value.hour() - timedelta(hours=1)
    task, session = costs.session(model=model)
    for listed in names:
        value.tokens(session, hour, 1000, 3000, listed or "")
    costs.usage(session, model, input_tokens=10)
    costs.usage(session, NAMELESS, input_tokens=10)
    writer = costs.scene.writer.id
    for part in ({}, {"part": "models"}):
        assert _named(costs.overview(period="7d", **part)["models"]).items() >= names.items()
        assert _named(costs.person(writer, period="7d", **part)["models"]).items() >= names.items()
        assert _named(value.read(period="7d", **part)["models"]).items() >= names.items()
    body = costs.consumption(task)
    assert _named(body["models"]) == {model: names[model], NAMELESS: None}
    assert _named(body["sessions"]) == {model: names[model]}
    answer = costs.scene.writer.browser.get(f"/v1/tasks/{task}/consumption/sessions")
    assert answer.status_code == 200, answer.text
    assert _named(answer.json()["sessions"]) == {model: names[model]}


def test_what_no_model_was_reported_for_has_no_name(costs: Costs) -> None:
    """The rest of a task's tokens stands without a model and without a name (`agent_hub.consumption.read`)."""
    task, _session = costs.session()
    with costs.hub.pool.connection() as connection:
        rest = read._models(connection, UUID(task), dict.fromkeys(read.AI, 1), 5)
    assert _named(rest) == {None: None}
