"""U-RUN-subagents (ADR-1032 sections 3 and 5): a child that runs the model of its task owner's setting for subagents.
The hub names the model and where it came from (`child_model` with `source` `subagent_setting`); the runner starts
the child on exactly that model as a required model and, when the hub ordered no access for it, fails the
`subagent.request` with a sentence that names the model, the setting and the two ways on - never another model. End
to end through the pipeline, the executor `Subagents.start_child` and the session start."""

from __future__ import annotations

from typing import Any

import pytest

from agent_runner.crypto.ids import uuid7
from agent_runner.model import orders
from agent_runner.operations.extensions import message_text
from agent_runner.subagents import remote

from ..reconcile.rig import Rig
from .kit import run, setup
from .test_child_order import DECIDES, FLASH, PLATFORM, PRO
from .test_remote import listed
from .test_remote import setup as remote_setup
from .test_remote import state as remote_state

SETTING = {"model_id": PRO, "required": True, "source": "subagent_setting"}
"""`child_model` of a registration answer for a child that took the subagent setting's model (the parent of these
tests runs `FLASH`)."""


def no_access(reason: str) -> dict[str, Any]:
    """The order of a child the hub found no model access for."""
    return {"seq": 1, "kind": None, "wait": None, "cause": {"trigger": "child", "reason": reason}}


def accepted(child: str, order: dict[str, Any] | None, model: dict[str, Any] | None = None) -> dict[str, Any]:
    decision: dict[str, Any] = {"state": "accepted", "child_session_id": child, "child_access": order}
    if model is not None:
        decision["child_model"] = model
    return decision


def test_a_child_starts_on_the_model_of_the_subagent_setting(rig: Rig) -> None:
    async def body(env: Any) -> None:
        found = await setup(env)
        parent = await found.parent()
        found.service.env.desired = DECIDES
        assert (await found.stored(parent)).model_id == FLASH
        child = uuid7()
        op = await found.subagent(parent, child=child, decision=accepted(child, PLATFORM, SETTING))
        assert (op.state, op.result) == ("succeeded", {"session_id": child})
        stored = await found.stored(child)
        # the model the hub named, not the one its parent runs on
        assert (stored.model_access, stored.model_id, stored.state != "failed") == ("platform", PRO, True)

    run(rig, body)


@pytest.mark.parametrize("reason", sorted(orders.MODEL_REASONS))
def test_the_request_of_a_child_no_access_serves_names_the_subagent_setting(rig: Rig, reason: str) -> None:
    async def body(env: Any) -> None:
        found = await setup(env)
        parent = await found.parent()
        found.service.env.desired = DECIDES
        child = uuid7()
        op = await found.subagent(parent, child=child, decision=accepted(child, no_access(reason), SETTING))
        # the child fails at its start with the existing reason of the hub's order, on no model at all
        stored = await found.stored(child)
        assert (stored.state, stored.model_access, stored.model_id) == ("failed", None, None)
        assert ("failed", reason) in await found.ops.kit.transitions(child)
        # ... and its request fails with the sentence that says where the model came from and what to do
        assert (op.state, op.error_code) == ("failed", "upstream_error")
        assert op.answer is not None
        message = op.answer["error"]["message"]
        assert message == orders.SETTING_FAILURE.format(reason=reason, model=PRO)
        for part in (reason, PRO, "personal setting for subagents", "explicit model_id", "--subagent-model"):
            assert part in message
        assert "It was not started on another model." in message
        assert f"setting_model_unserved child_session_id={child}" in "\n".join(found.lines)

    run(rig, body)


def test_only_a_child_on_the_subagent_setting_gets_that_sentence(rig: Rig) -> None:
    """A child whose model the request, the task or the owner's default named answers as before: the ID of the
    session, whatever became of its start."""

    async def body(env: Any) -> None:
        found = await setup(env)
        parent = await found.parent()
        found.service.env.desired = DECIDES
        unavailable = no_access("model_access_unavailable")
        for n, model in enumerate((None, {"model_id": PRO, "required": True}, {"model_id": None, "required": False})):
            child = uuid7()
            decision = accepted(child, unavailable, model)
            op = await found.subagent(parent, child=child, prompt=f"again {n}", decision=decision)
            assert (op.state, op.result) == ("succeeded", {"session_id": child})
            assert (await found.stored(child)).state == "failed"

    run(rig, body)


@pytest.mark.parametrize("reason", sorted(orders.MODEL_REASONS))
def test_the_request_of_a_child_on_another_device_names_the_subagent_setting_too(rig: Rig, reason: str) -> None:
    """ADR-1032 section 3 with ADR-631 section 7: the hub placed the child on another device, where no access serves
    the model of the setting. The parent's device learns it from the hub's list of its remote children
    (`setting_failure`) and fails the request with the same sentence - not with the general one of a failed start."""

    async def body(env: Any) -> None:
        found = await remote_setup(env)
        parent = await found.parent()
        child = uuid7()
        failed = {**listed(child, parent, "failed"), "setting_failure": {"model_id": PRO, "reason": reason}}
        remote_state(found, remote_children=[failed])
        decision = {**accepted(child, no_access(reason), SETTING), "child_elsewhere": True}
        op = await found.subagent(parent, child=child, decision=decision)
        assert (op.state, op.error_code) == ("failed", "upstream_error")
        assert op.answer is not None
        message = op.answer["error"]["message"]
        assert message == orders.SETTING_FAILURE.format(reason=reason, model=PRO)
        assert message != remote.START_FAILED
        assert "It was not started on another model." in message
        # the child was never started here, on no model
        assert await env.rows("SELECT id FROM runner.session WHERE id = %s", child) == []
        assert f"remote setting_model_unserved child_session_id={child}" in "\n".join(found.lines)

    run(rig, body)


def test_a_failed_child_on_another_device_without_the_hubs_note_fails_as_before(rig: Rig) -> None:
    async def body(env: Any) -> None:
        found = await remote_setup(env)
        parent = await found.parent()
        child = uuid7()
        remote_state(found, remote_children=[listed(child, parent, "failed")])
        decision = {**accepted(child, None), "child_elsewhere": True}
        op = await found.subagent(parent, child=child, decision=decision)
        assert (op.state, op.error_code) == ("failed", "upstream_error")
        assert op.answer is not None
        assert op.answer["error"]["message"] == remote.START_FAILED

    run(rig, body)


def test_the_note_of_the_hub_is_read_strictly() -> None:
    note = {"model_id": PRO, "reason": "model_access_unavailable"}
    said = orders.listed_setting_failure({"setting_failure": note})
    assert said == orders.SETTING_FAILURE.format(reason="model_access_unavailable", model=PRO)
    # no entry, no note, a note that is no object, a reason that is no lack of an access, no model
    for entry in (
        None,
        {},
        {"setting_failure": PRO},
        {"setting_failure": {**note, "reason": "agent_start_failed"}},
        {"setting_failure": {**note, "model_id": ""}},
        {"setting_failure": {"reason": "model_access_unavailable"}},
    ):
        assert orders.listed_setting_failure(entry) is None


def test_the_sentence_reports_only_a_start_that_failed_for_lack_of_an_access() -> None:
    setting = orders.parse_model(SETTING)
    assert setting == orders.ChildModel(PRO, True, True)
    # a `source` the runner does not know is read past: the model stays what the hub named
    assert orders.parse_model({**SETTING, "source": "later"}) == orders.ChildModel(PRO, True)
    unserved = orders.parse(no_access("model_quota_exhausted"))
    said = orders.setting_failure(setting, unserved, "failed")
    assert said is not None
    assert message_text(said) == said  # the form of an operation's message
    # no model of the setting, no order, an order with an access, a reason that is no lack of an access, a child
    # that did not fail or has no row
    served = orders.parse(PLATFORM)
    other = orders.parse(no_access("budget_exceeded"))
    for decided, order, state in (
        (None, unserved, "failed"),
        (orders.ChildModel(PRO, True), unserved, "failed"),
        (setting, None, "failed"),
        (setting, served, "failed"),
        (setting, other, "failed"),
        (setting, unserved, "working"),
        (setting, unserved, None),
    ):
        assert orders.setting_failure(decided, order, state) is None
