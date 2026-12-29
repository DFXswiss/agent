"""A session names its model by the label of the hub's model catalog (`model_label`), of every registered provider
alike: in its row, in its binding (ADR-791) and in the start tree with its figures (ADR-715), never by the ID alone.
The names are kept in `hub.model_name` (`agent_hub.models.names`)."""

from __future__ import annotations

import copy
from dataclasses import replace
from types import SimpleNamespace
from typing import Any

from agent_hub.agents.pinning import family_of
from agent_hub.app import create_app
from agent_hub.models import names
from agent_hub.models.jobs import JOBS
from agent_hub.subscription_kinds import BY_KIND, SUBSCRIPTIONS, SubscriptionKind
from tests.platform.hub.attention.support import Situation
from tests.platform.hub.orgs.support import new_id
from tests.platform.hub.starts.support import task, tree
from tests.platform.kind_cases import each_kind

NAMELESS = "model-without-a-name"


def _running(situation: Situation, model: str, program: str, family: str) -> tuple[str, str]:
    """A task with a session of `program` on `model`, bound to it."""
    desk, scene = situation.desk, situation.scene
    created, session = task(situation), new_id()
    desk.execute(
        "INSERT INTO hub.session (id, task_id, org_id, wg_id, owner_id, device_id, depth, state, model_access,"
        " model_id, bound_family, bound_model_id, created_at)"
        " VALUES (%s, %s, %s, %s, %s, %s, 0, 'working', 'subscription', %s, 'claude', %s, %s)",
        *(session, created, desk.org, desk.wg, scene.writer.id, scene.device.id, model, model, situation.hub.clock()),
    )
    desk.execute(
        "INSERT INTO hub.session_combination (session_id, agent_program, provider_family, access_kind, model_id,"
        " created_at) VALUES (%s, %s, %s, 'subscription', %s, %s)",
        *(session, program, family, model, situation.hub.clock()),
    )
    return created, session


def _get(situation: Situation, path: str) -> dict[str, Any]:
    answer = situation.scene.writer.browser.get(path)
    assert answer.status_code == 200, answer.text
    return dict(answer.json())


@each_kind()
def test_every_answer_with_a_session_names_its_model(situation: Situation, subscription_kind: str) -> None:
    entry, catalog = BY_KIND[subscription_kind], situation.hub.config.model_catalog
    model = next(model for model in catalog.models() if family_of(catalog, model) == entry.family)
    label = catalog.models()[model]["label"]
    assert label != model
    created, session = _running(situation, model, entry.program, entry.family)
    named = {"model_id": model, "model_label": label}
    found = [
        _get(situation, f"/v1/sessions/{session}")["session"],
        _get(situation, f"/v1/tasks/{created}")["sessions"][0]["session"],
        _get(situation, f"/v1/tasks/{created}/sessions")["sessions"][0]["session"],
    ]
    for row in found:
        assert {name: row[name] for name in named} == named
        assert row["binding"] == {"family": entry.family, **named}
    body = tree(situation, situation.scene.writer)
    assert [{name: row[name] for name in named} for row in body["sessions"]] == [named]
    assert body["totals"]["models"] == [{"model": model, "model_label": label, "count": 1}]


@each_kind()
def test_a_model_the_catalog_does_not_name_has_no_label(situation: Situation, subscription_kind: str) -> None:
    entry = BY_KIND[subscription_kind]
    _created, session = _running(situation, NAMELESS, entry.program, entry.family)
    row = _get(situation, f"/v1/sessions/{session}")["session"]
    assert (row["model_id"], row["model_label"]) == (NAMELESS, None)
    assert row["binding"] == {"family": entry.family, "model_id": NAMELESS, "model_label": None}


def _named(situation: Situation, model: str, entry: SubscriptionKind) -> str | None:
    """The name a session on `model` has in its row and its binding."""
    _created, session = _running(situation, model, entry.program, entry.family)
    row = _get(situation, f"/v1/sessions/{session}")["session"]
    assert row["binding"]["model_label"] == row["model_label"]
    label: str | None = row["model_label"]
    return label


def test_a_model_no_longer_offered_keeps_its_name(situation: Situation) -> None:
    catalog, entry = situation.hub.config.model_catalog, SUBSCRIPTIONS[0]
    withheld = catalog.withheld()
    assert withheld
    assert {model: _named(situation, model, entry) for model in withheld} == {
        model: item["label"] for model, item in withheld.items()
    }


@each_kind()
def test_a_second_app_with_another_catalog_takes_no_name_away(
    situation: Situation, subscription_kind: str
) -> None:
    """The names are the database's, not a process's: an app whose catalog no longer has a model leaves the model its
    name, and a new name of another one is read by every app."""
    entry, config = BY_KIND[subscription_kind], situation.hub.config
    catalog = config.model_catalog
    models = [model for model in catalog.models() if family_of(catalog, model) == entry.family]
    gone, label = models[0], catalog.models()[models[0]]["label"]
    document = copy.deepcopy(dict(catalog.document))
    del document["models"][gone]
    document["models"]["model-of-another-app"] = {**catalog.models()[models[-1]], "label": "Another app's model"}
    other = SimpleNamespace(
        pool=situation.hub.pool,
        config=SimpleNamespace(model_catalog=replace(catalog, document=document)),
    )
    assert gone not in other.config.model_catalog.labels()
    create_app(replace(config, model_catalog=other.config.model_catalog), pool=situation.hub.pool, run_jobs=False)
    names.fill_pass(other)
    assert _named(situation, gone, entry) == label
    assert _named(situation, "model-of-another-app", entry) == "Another app's model"


def test_the_names_are_written_once_and_a_changed_one_again(situation: Situation) -> None:
    """A pass that finds every name as it is writes no row; the hub writes the names before it serves."""
    [job] = [item for item in JOBS if item.name == "models.names"]
    assert job.at_start
    labels = situation.hub.config.model_catalog.labels()
    stored = "SELECT model_id, label, xmin::text FROM hub.model_name ORDER BY model_id"
    before = situation.desk.rows(stored)
    assert {model: label for model, label, _write in before} == labels
    job.run(situation.hub.app.state.hub)
    assert situation.desk.rows(stored) == before
    situation.desk.execute("UPDATE hub.model_name SET label = 'old' WHERE model_id = %s", before[0][0])
    job.run(situation.hub.app.state.hub)
    after = situation.desk.rows(stored)
    assert [row[:2] for row in after] == [row[:2] for row in before]
    assert after[1:] == before[1:]
