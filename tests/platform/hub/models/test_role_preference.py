"""U-HUB-models (ADR-1012 section 4, ADR-641 section 2 as amended): a model the hub chose for a session - the role model
it stored on a task (`hub.task.model_by_role`) or the executor model of a subagent of an orchestrator task
(`hub.session.requested_by_role`) - is a preference, like the owner's default: the access decision does not require
it, so an access that cannot run that model still serves the session on its own default. A model a person chose - the
task's model after `PUT /v1/tasks/{task}/model`, or the `model_id` of a `subagent.request` - stays required."""

from __future__ import annotations

from collections.abc import Iterator
from datetime import timedelta

import pytest

from agent_hub.device.features import MODEL_ACCESS_ORDER, TASK_MODEL
from agent_hub.models import access
from agent_hub.scheduler import settings
from tests.platform.hub.models.support import Keys
from tests.platform.hub.models.test_access import DEEPSEEK, OPUS, T0, _decide, _obeys, _session, _task
from tests.platform.hub.models.test_choice import _record
from tests.platform.hub.models.test_orders import _features

HAIKU = "claude-haiku-4-5"


@pytest.fixture(autouse=True)
def bound(keys: Keys) -> Iterator[None]:
    """The configuration the decisions of the registration need, bound."""
    settings.bind(keys.hub.config)
    yield
    settings.unbind()


def _required(keys: Keys, session: str) -> tuple[str | None, bool]:
    """The model the access decision of the session reads and whether it requires it (`access.DECIDED_MODEL`)."""
    with keys.hub.pool.connection() as connection:
        facts = access.facts_of(connection, session, T0, keys.hub.config.platform_root_key)
    assert facts is not None
    return facts.model, facts.required


def test_a_role_model_is_a_preference_and_a_persons_model_is_required(keys: Keys) -> None:
    """The owner's own subscription cannot run DeepSeek (the catalog offers it on the platform only): as the task's
    role model it is a preference, and the subscription serves the session on its own default; as a model a person
    chose it is required, and no access of the owner's serves it."""
    _record(keys, keys.bill.scene.writer.id, "claude_subscription")
    preferred = _session(keys)
    _obeys(keys, preferred)
    _task(keys, preferred, model_id=DEEPSEEK, model_by_role=True)
    assert _required(keys, preferred) == (DEEPSEEK, False)
    order = _decide(keys, preferred, T0)
    assert order is not None
    assert (order.kind, order.source) == ("subscription", "own")
    chosen = _session(keys)
    _obeys(keys, chosen)
    _task(keys, chosen, model_id=DEEPSEEK, model_by_role=False)
    assert _required(keys, chosen) == (DEEPSEEK, True)
    order = _decide(keys, chosen, T0 + timedelta(minutes=1))
    assert order is None or order.kind is None


def test_the_executor_model_of_an_orchestrator_child_is_a_preference(keys: Keys) -> None:
    """ADR-1012 section 4: a child of an orchestrator session that names no model runs on the organization's executor
    model, marked `requested_by_role` and not required - here DeepSeek, which the owner's subscription cannot run, so
    the child is served there on its default; a child whose request names that model requires it and gets no access."""
    ops = keys.bill.meter.ops
    _record(keys, keys.bill.scene.writer.id, "claude_subscription")
    parent = _session(keys)
    _obeys(keys, parent)
    _features(keys, parent, MODEL_ACCESS_ORDER, TASK_MODEL)
    _task(keys, parent, handling="orchestrator")
    keys.execute(
        "INSERT INTO hub.org_task_handling (org_id, orchestrator_model, executor_model, session_model,"
        " default_handling, set_by, set_at) SELECT org_id, 'claude-fable-5-2', %s, 'claude-opus-5-5', 'session',"
        " owner_id, now() FROM hub.session WHERE id = %s",
        DEEPSEEK,
        parent,
    )
    answer = ops.register(ops.request(parent, "subagent.request")).json()
    child = answer["child_session_id"]
    assert keys.rows("SELECT requested_model, requested_by_role FROM hub.session WHERE id = %s", child) == [
        (DEEPSEEK, True)
    ]
    assert answer["child_access"]["kind"] == "subscription"
    named = ops.register({**ops.request(parent, "subagent.request"), "child_model": DEEPSEEK}).json()
    asked = named["child_session_id"]
    assert keys.rows("SELECT requested_model, requested_by_role FROM hub.session WHERE id = %s", asked) == [
        (DEEPSEEK, False)
    ]
    assert named["child_access"]["kind"] is None
    assert named["child_model"] == {"model_id": DEEPSEEK, "required": True}


def test_the_executor_model_stays_a_preference_on_a_task_whose_model_a_person_chose(keys: Keys) -> None:
    """The flag follows the model the session runs on (`access.REQUIRED_MODEL`): a child that names no model runs on
    the executor model, not on the task's, so the person's model of the task does not make the executor model
    required - the owner's subscription serves the child, and its device state names no `model_required`."""
    ops = keys.bill.meter.ops
    _record(keys, keys.bill.scene.writer.id, "claude_subscription")
    parent = _session(keys)
    _obeys(keys, parent)
    _features(keys, parent, MODEL_ACCESS_ORDER, TASK_MODEL)
    _task(keys, parent, handling="orchestrator", model_id=OPUS, model_by_role=False)  # the person's model
    keys.execute(
        "INSERT INTO hub.org_task_handling (org_id, orchestrator_model, executor_model, session_model,"
        " default_handling, set_by, set_at) SELECT org_id, 'claude-fable-5-2', %s, 'claude-opus-5-5', 'session',"
        " owner_id, now() FROM hub.session WHERE id = %s",
        DEEPSEEK,
        parent,
    )
    answer = ops.register(ops.request(parent, "subagent.request")).json()
    child = answer["child_session_id"]
    assert keys.rows("SELECT requested_model, requested_by_role FROM hub.session WHERE id = %s", child) == [
        (DEEPSEEK, True)
    ]
    assert answer["child_access"]["kind"] == "subscription"
    assert answer["child_model"]["required"] is False
    assert _required(keys, child)[1] is False
    entry = {item["session_id"]: item for item in keys.state(keys.device)["sessions"]}[child]
    assert entry["model_id_pref"] == DEEPSEEK
    assert "model_required" not in entry


def _subagent(keys: Keys, parent: str, model: str | None = None) -> str:
    """A subagent of `parent` registered through `subagent.request`, with the request's own `model` when given."""
    ops = keys.bill.meter.ops
    body = ops.request(parent, "subagent.request")
    if model is not None:
        body["child_model"] = model
    response = ops.register(body)
    assert response.status_code == 200, response.text
    child = str(response.json()["child_session_id"])
    ops.scene.sessions[child] = ops.scene.sessions[parent]
    return child


@pytest.mark.parametrize("by_role", [False, True], ids=["persons-model", "role-model"])
def test_below_a_subagent_with_its_own_model_a_persons_model_of_the_task_wins(keys: Keys, by_role: bool) -> None:
    """ADR-1012 section 4 with ADR-791 section 2 (`access.CHOSEN_MODEL`): on an orchestrator task a subagent below one
    whose request named its own model names none itself. When a person chose the task's model, it runs on that model -
    required, without its parent's binding; when the task's model is only the role model, it takes its parent's
    binding. Placed on another device than its parent, the device state says the same."""
    _record(keys, keys.bill.scene.writer.id, "claude_subscription")
    parent = _session(keys)
    _obeys(keys, parent)
    _features(keys, parent, MODEL_ACCESS_ORDER, TASK_MODEL)
    _task(keys, parent, handling="orchestrator", model_id=OPUS, model_by_role=by_role)
    named = _subagent(keys, parent, HAIKU)  # depth 1, its own model
    keys.execute("UPDATE hub.session SET bound_family = 'claude', bound_model_id = %s WHERE id = %s", HAIKU, named)
    # its device carries no access order out for now, so no order binds it yet (`access.bind`)
    _features(keys, named, TASK_MODEL)
    below = _subagent(keys, named)  # depth 2, no model of its own
    assert keys.rows(
        "SELECT depth, requested_model, requested_by_role, bound_family FROM hub.session WHERE id = %s", below
    ) == [(2, None, False, None)]
    with keys.hub.pool.connection() as connection:
        assert access.model_of(connection, below) == {"model_id": HAIKU if by_role else OPUS, "required": True}
    # on another device than its parent: the device state names its parent's binding only for a subagent nobody chose
    # a model for (`device_state.BINDING_OF`, the join `ps`)
    keys.execute("UPDATE hub.session SET device_id = %s WHERE id = %s", keys.issuer.id, below)
    entry = {item["session_id"]: item for item in keys.state(keys.issuer)["sessions"]}[below]
    if by_role:
        assert entry["binding"] == {"family": "claude", "model_id": HAIKU}
    else:
        assert (entry["model_id_pref"], entry["model_required"]) == (OPUS, True)
        assert "binding" not in entry
