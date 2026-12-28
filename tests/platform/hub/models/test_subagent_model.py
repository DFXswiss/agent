"""U-HUB-models (ADR-1032): the model of a person's subagents. A child session of `subagent.request` that names no
model runs the model of the task owner's setting for subagents (`settings.subagent_model_id`) when one is set -
before the task's model and the owner's default -, as a required model that is never replaced by another one and that
binds the child to its own provider family. The hub takes the setting once, when it creates the child, and tells the
child's runner where the model came from. Without the setting every child resolves as before. Each case is a real
registration of a `subagent.request` (`POST /v1/device/operations`)."""

from __future__ import annotations

from collections.abc import Iterator
from typing import Any, cast
from uuid import UUID

import pytest

from agent_hub.device.features import MODEL_ACCESS_ORDER, TASK_MODEL
from agent_hub.models import access
from agent_hub.operations import children, placement
from agent_hub.operations.register import CHILD_MODEL_REFUSAL
from agent_hub.scheduler import load, settings
from agent_hub.sessions.taskstate import TaskRow, lock_task
from tests.platform.hub.models.support import Keys, own_record
from tests.platform.hub.models.test_access import (
    DEEPSEEK,
    FABLE,
    OPUS,
    _current,
    _decide,
    _obeys,
    _session,
    _settings,
    _task,
)
from tests.platform.hub.models.test_choice import _record
from tests.platform.hub.orgs.support import new_id

SONNET = "claude-sonnet-5-5"
"""A model of the example catalog that the tests name neither as the task's model nor as the owner's default."""
NO_MODEL = {"model_id": None, "required": False}
SETTING = access.SUBAGENT_SETTING


@pytest.fixture(autouse=True)
def bound(keys: Keys) -> Iterator[None]:
    """The configuration the decisions of the registration need, bound."""
    settings.bind(keys.hub.config)
    yield
    settings.unbind()


def _subagents(keys: Keys, model: str | None) -> None:
    """The writer's setting for subagents as the hub stores it (`hub.user_settings.subagent_model_id`)."""
    keys.execute(
        "INSERT INTO hub.user_settings (user_id, updated_at, subagent_model_id) VALUES (%s, %s, %s)"
        " ON CONFLICT (user_id) DO UPDATE SET subagent_model_id = EXCLUDED.subagent_model_id",
        keys.bill.scene.writer.id,
        keys.hub.clock(),
        model,
    )


def _parent(keys: Keys) -> str:
    """A main session of the writer, who has an own subscription, on a device whose runner obeys the orders."""
    _record(keys, keys.bill.scene.writer.id, "claude_subscription")
    parent = _session(keys)
    _obeys(keys, parent)
    # ... and runs a task's chosen model (ADR-641 as amended 2026-12-12: else its subagents are denied)
    keys.execute("UPDATE hub.device SET features = %s WHERE id = %s", [MODEL_ACCESS_ORDER, TASK_MODEL], keys.device.id)
    return parent


def _request(keys: Keys, parent: str, **more: Any) -> dict[str, Any]:
    """The answer of the registration of one more `subagent.request` of `parent`."""
    ops = keys.bill.meter.ops
    response = ops.register({**ops.request(parent, "subagent.request"), **more})
    assert response.status_code == 200, response.text
    found: dict[str, Any] = response.json()
    return found


def _kept(keys: Keys, child: str) -> tuple[Any, ...]:
    """`(requested_model, subagent_setting_model, bound_family, bound_model_id)` of a child's row."""
    [row] = keys.rows(
        "SELECT requested_model, subagent_setting_model, bound_family, bound_model_id FROM hub.session WHERE id = %s",
        child,
    )
    return tuple(row)


def _decided(keys: Keys, child: str) -> tuple[str | None, bool]:
    """The model the decision of the child's access reads, and whether it is required (`access.facts_of`)."""
    with keys.hub.pool.connection() as connection:
        facts = access.facts_of(connection, child, keys.hub.clock(), keys.hub.config.platform_root_key)
    assert facts is not None
    return facts.model, facts.required


# --- the resolution: request > subagent setting > task > owner default ---


def test_the_model_of_the_request_wins_over_the_subagent_setting(keys: Keys) -> None:
    parent = _parent(keys)
    _subagents(keys, SONNET)
    answer = _request(keys, parent, child_model=OPUS)
    assert answer["child_model"] == {"model_id": OPUS, "required": True}
    # the hub keeps the request's model with the child and nothing of the setting
    assert _kept(keys, answer["child_session_id"])[:2] == (OPUS, None)
    assert answer["child_access"]["source"] == "own"


def test_the_subagent_setting_wins_over_the_tasks_model(keys: Keys) -> None:
    parent = _parent(keys)
    _task(keys, parent, model_id=OPUS)
    _subagents(keys, SONNET)
    answer = _request(keys, parent)
    child = answer["child_session_id"]
    assert answer["child_model"] == {"model_id": SONNET, "required": True, "source": SETTING}
    assert _decided(keys, child) == (SONNET, True)
    assert _kept(keys, child)[:2] == (None, SONNET)
    assert answer["child_access"]["kind"] == "subscription"
    # the main agent keeps the task's model: the setting is for children only
    _decide(keys, parent, keys.hub.clock(), applied=True)
    assert _decided(keys, parent) == (OPUS, True)
    assert keys.rows("SELECT subagent_setting_model FROM hub.session WHERE id = %s", parent) == [(None,)]


def test_the_subagent_setting_wins_over_the_owners_default(keys: Keys) -> None:
    parent = _parent(keys)
    _settings(keys, "auto", FABLE)
    _subagents(keys, SONNET)
    answer = _request(keys, parent)
    assert answer["child_model"] == {"model_id": SONNET, "required": True, "source": SETTING}
    assert _decided(keys, answer["child_session_id"]) == (SONNET, True)


def test_without_the_subagent_setting_a_child_runs_the_tasks_model(keys: Keys) -> None:
    parent = _parent(keys)
    _settings(keys, "auto", FABLE)
    _task(keys, parent, model_id=OPUS)
    _subagents(keys, None)
    answer = _request(keys, parent)
    # exactly the answer of before this decision: no `source`
    assert answer["child_model"] == {"model_id": OPUS, "required": True}
    assert _kept(keys, answer["child_session_id"])[:2] == (None, None)


def test_without_the_subagent_setting_and_a_task_model_a_child_runs_the_owners_default(keys: Keys) -> None:
    parent = _parent(keys)
    # no settings row at all: nothing names a model
    answer = _request(keys, parent)
    assert answer["child_model"] == NO_MODEL
    # the owner's default: a preference the order binds the child to (ADR-791, ADR-818 section 11)
    _settings(keys, "auto", FABLE)
    answer = _request(keys, parent)
    assert answer["child_model"] == {"model_id": FABLE, "required": True}
    assert _kept(keys, answer["child_session_id"])[:2] == (None, None)


def test_a_child_without_the_subagent_setting_resolves_as_before(keys: Keys) -> None:
    """The regression of ADR-1032: with the setting null the registration answers, the child's row and its entry of
    the device state are those of before - no `source`, no kept model, the parent's binding taken over."""
    parent = _parent(keys)
    _decide(keys, parent, keys.hub.clock(), applied=True)
    answer = _request(keys, parent)
    child = answer["child_session_id"]
    order = {
        "seq": 1,
        "kind": "subscription",
        "source": "own",
        "subscription_id": own_record(keys, keys.bill.scene.writer.id),
        "wait": None,
        "cause": {"trigger": "child", "reason": None},
    }
    assert answer == {"state": "accepted", "child_session_id": child, "child_access": order, "child_model": NO_MODEL}
    assert _kept(keys, child) == (None, None, "claude", None)
    [entry] = [item for item in keys.state(keys.device)["sessions"] if item["session_id"] == child]
    assert (entry["model_id_pref"], "model_required" in entry) == (None, False)
    assert entry["binding"] == {"family": "claude", "model_id": None}


# --- required, never replaced ---


def test_a_subagent_setting_no_access_serves_gives_no_access_and_never_another_model(keys: Keys) -> None:
    parent = _parent(keys)
    # the task's model and the owner's default would both run on the own subscription
    _settings(keys, "auto", FABLE)
    _task(keys, parent, model_id=OPUS)
    _subagents(keys, DEEPSEEK)  # a model of DFX access, which this device does not offer
    answer = _request(keys, parent)
    child = answer["child_session_id"]
    # the existing reason, and the model the child was to run with where it came from - never the task's or the
    # owner's model in its place
    assert answer["child_access"] == {
        "seq": 1,
        "kind": None,
        "wait": None,
        "cause": {"trigger": "child", "reason": access.UNAVAILABLE},
    }
    assert answer["child_model"] == {"model_id": DEEPSEEK, "required": True, "source": SETTING}
    assert _decided(keys, child) == (DEEPSEEK, True)
    # no order with an access: nothing is bound, so nothing can run another model later
    assert _kept(keys, child) == (None, DEEPSEEK, None, None)
    assert _current(keys, child)[6] is False


def test_the_device_state_names_the_subagent_settings_model_as_a_required_model(keys: Keys) -> None:
    parent = _parent(keys)
    _task(keys, parent, model_id=OPUS)
    _subagents(keys, DEEPSEEK)
    child = _request(keys, parent)["child_session_id"]
    entries = {item["session_id"]: item for item in keys.state(keys.device)["sessions"]}
    # the child: the setting's model before the task's, required, and no binding (no access was ordered)
    assert (entries[child]["model_id_pref"], entries[child]["model_required"]) == (DEEPSEEK, True)
    assert "binding" not in entries[child]
    # the main agent: the task's model, as before
    assert (entries[parent]["model_id_pref"], entries[parent]["model_required"]) == (OPUS, True)


# --- the binding ---


def test_a_child_on_the_subagent_setting_is_bound_to_the_family_of_that_model(keys: Keys) -> None:
    device = keys.bill.platform(keys.device)
    _record(keys, keys.bill.scene.writer.id, "claude_subscription")
    _settings(keys, "auto", own_to_dfx=True)
    parent = _session(keys, device)
    # the main agent runs on the own subscription: bound to the Claude family
    _decide(keys, parent, keys.hub.clock(), applied=True)
    assert _kept(keys, parent)[2:] == ("claude", None)
    # a child nobody chose a model for takes its parent's binding
    plain = _request(keys, parent)["child_session_id"]
    assert _kept(keys, plain)[2:] == ("claude", None)
    # a child on the setting's model is bound by its own first order to the family that serves that model
    _subagents(keys, DEEPSEEK)
    answer = _request(keys, parent)
    child = answer["child_session_id"]
    assert answer["child_access"]["kind"] == "platform"
    assert answer["child_model"] == {"model_id": DEEPSEEK, "required": True, "source": SETTING}
    assert _kept(keys, child) == (None, DEEPSEEK, "openrouter", DEEPSEEK)
    entries = {item["session_id"]: item for item in keys.state(device)["sessions"]}
    assert entries[child]["binding"] == {"family": "openrouter", "model_id": DEEPSEEK}
    # ... and one of the same family as its parent to that model, not to the parent's default
    _subagents(keys, SONNET)
    same = _request(keys, parent)["child_session_id"]
    assert _kept(keys, same) == (None, SONNET, "claude", SONNET)


# --- taken once, when the child is created ---


def test_a_later_change_of_the_setting_changes_no_existing_child(keys: Keys) -> None:
    parent = _parent(keys)
    _subagents(keys, DEEPSEEK)
    waiting = _request(keys, parent)["child_session_id"]  # no access: not bound
    _subagents(keys, SONNET)
    later = _request(keys, parent)["child_session_id"]
    _subagents(keys, None)
    plain = _request(keys, parent)["child_session_id"]
    assert [_kept(keys, child)[1] for child in (waiting, later, plain)] == [DEEPSEEK, SONNET, None]
    # the unbound child still decides for the model it was created with
    assert _decided(keys, waiting) == (DEEPSEEK, True)
    with keys.hub.pool.connection() as connection:
        assert access.model_of(connection, waiting) == {"model_id": DEEPSEEK, "required": True, "source": SETTING}
        assert access.model_of(connection, plain) == NO_MODEL


def test_the_setting_is_read_for_the_owner_of_the_task(keys: Keys) -> None:
    owner = keys.bill.scene.writer.id
    _subagents(keys, SONNET)
    with keys.hub.pool.connection() as connection:
        assert children.setting_model(connection, owner, None) == SONNET
        # a request that names a model takes nothing from the setting; another person's setting is not this one's
        assert children.setting_model(connection, owner, OPUS) is None
        assert children.setting_model(connection, UUID(new_id()), None) is None


def test_a_task_handled_by_an_orchestrator_takes_nothing_from_the_setting(keys: Keys) -> None:
    """ADR-1032 section 2 with ADR-1012 section 4: the subagents of an orchestrator task keep the models of
    ADR-1012 - the setting is not read for them, so nothing is kept with the child and no device is refused."""
    parent = _parent(keys)
    _subagents(keys, SONNET)
    [(task,)] = keys.rows("SELECT task_id FROM hub.session WHERE id = %s", parent)
    with keys.hub.pool.connection() as connection:
        assert children.setting_model(connection, keys.bill.scene.writer.id, None, task) == SONNET
    keys.execute("UPDATE hub.task SET handling = 'orchestrator' WHERE id = %s", task)
    with keys.hub.pool.connection() as connection:
        assert children.setting_model(connection, keys.bill.scene.writer.id, None, task) is None
    answer = _request(keys, parent)
    assert "source" not in answer["child_model"]
    assert _kept(keys, answer["child_session_id"])[1] is None


# --- a runner that would not start the child on the model the hub names ---


@pytest.mark.parametrize("anywhere", [True, False], ids=["on", "off"])
def test_the_request_is_denied_while_the_device_cannot_carry_the_setting_out(
    keys: Keys, monkeypatch: pytest.MonkeyPatch, anywhere: bool
) -> None:
    """ADR-1032 section 6, by the rule of the task's model (ADR-641, amendment 2026-12-12): the same check (the
    requesting device announced the feature), the same reason (`model_not_allowed`) and the same scope (that request
    only, no child, nobody else held back) - with the hub switch `child_anywhere` on (`placement._by_order`) and off
    (`placement._beside_parent`)."""
    monkeypatch.setitem(load._bound, "child_anywhere", anywhere)
    ops = keys.bill.meter.ops
    parent = _parent(keys)
    _obeys(keys, parent, False)  # a runner from before the access orders: it gets no `child_model`
    # without the setting nothing is refused: the child starts as before
    assert set(ops.decide(parent, "subagent.request")[1]) == {"state", "child_session_id"}
    created = keys.rows("SELECT count(*) FROM hub.session")
    # with the setting the child would have to run a model its runner is never told: denied, no child
    _subagents(keys, SONNET)
    operation, answer = ops.decide(parent, "subagent.request")
    assert (answer["state"], answer["error_code"]) == ("denied", CHILD_MODEL_REFUSAL)
    assert "child_session_id" not in answer
    assert ops.operation(operation)[:2] == ("denied", CHILD_MODEL_REFUSAL)
    assert keys.rows("SELECT count(*) FROM hub.session") == created
    [(task,)] = keys.rows("SELECT task_id FROM hub.session WHERE id = %s", parent)
    with keys.hub.pool.connection() as connection:
        device = UUID(keys.device.id)
        assert placement.outdated_for_setting(connection, device) is True
        # the placement itself answers no device for such a child, and one for a child without the setting
        row = cast(TaskRow, lock_task(connection, task))
        assert placement.device_for(connection, row, device, keys.hub.clock(), 30, setting=True) is None
        assert placement.device_for(connection, row, device, keys.hub.clock(), 30) == device
        connection.rollback()
    # only that request: any other operation of the session registers as before
    assert ops.decide(parent)[1]["state"] == "accepted"
    # once the runner announces that it obeys the orders, the same request creates the child on the setting's model
    keys.execute("UPDATE hub.device SET features = %s WHERE id = %s", [MODEL_ACCESS_ORDER], keys.device.id)
    answer = _request(keys, parent)
    assert answer["child_model"] == {"model_id": SONNET, "required": True, "source": SETTING}
