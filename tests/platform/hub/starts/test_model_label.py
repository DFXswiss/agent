"""A session names its model by the label of the hub's model catalog (`model_label`), of every registered provider
alike: in its row, in its binding (ADR-791) and in the start tree with its figures (ADR-715), never by the ID alone."""

from __future__ import annotations

from typing import Any

from agent_hub.agents.pinning import family_of
from agent_hub.sessions import rows
from agent_hub.subscription_kinds import BY_KIND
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
    assert rows.model_label(None) is None


def test_a_model_no_longer_offered_keeps_its_name(situation: Situation) -> None:
    catalog = situation.hub.config.model_catalog
    withheld = catalog.withheld()
    assert withheld
    assert {model: rows.model_label(model) for model in withheld} == {
        model: entry["label"] for model, entry in withheld.items()
    }
