"""U-RUN-subagents (KONZEPT E-73, ADR-818 section 5): a child session starts on the access the hub ordered for it in
the registration answer of its `subagent.request` (`child_access`), end to end through the pipeline, the executor
`Subagents.start_child` and the session start - and on no access when the hub named no order."""

from __future__ import annotations

from typing import Any

import pytest

from agent_runner.crypto.ids import uuid7
from agent_runner.model import orders
from agent_runner.subagents import instructions
from agent_runner.subagents.controller import child_desired, listed_model

from ..named_vms import vm_wire
from ..reconcile.rig import Rig
from ..sessions.kit import named_for
from .kit import run, setup

DECIDES = {"subscriptions": {"api": 6, "shared": [], "duplicates": []}}
PLATFORM = {"seq": 1, "kind": "platform", "wait": None, "cause": {"trigger": "child", "reason": None}}
PRO = "deepseek/deepseek-v4-pro"
FLASH = "deepseek/deepseek-v4.1-flash-1017"


def entry_of(parent: Any, child: str, **more: Any) -> dict[str, Any]:
    """The child's entry of the device state as the hub lists it: the task's model `PRO` as a required model, and
    its access order."""
    return {
        "session_id": child,
        "task_id": parent.task_id,
        "org_id": parent.org_id,
        "wg_id": parent.wg_id,
        "state": "requested",
        "parent_session_id": parent.id,
        "depth": 1,
        "owner_id": parent.owner_id,
        "model_access_pref": "auto",
        "model_id_pref": PRO,
        "vm_cpus": 4,
        "vm": vm_wire(named_for(parent.wg_id)),
        "model_required": True,
        "access": PLATFORM,
        **more,
    }


def test_a_child_starts_on_the_access_its_registration_answer_ordered(rig: Rig) -> None:
    async def body(env: Any) -> None:
        found = await setup(env)
        parent = await found.parent()
        found.service.env.desired = DECIDES
        accepted: dict[str, Any] = {"state": "accepted"}
        # the hub ordered DFX access for the child: nothing is probed or walked here, the child starts there
        child = uuid7()
        decision = {**accepted, "child_session_id": child, "child_access": PLATFORM}
        assert (await found.subagent(parent, child=child, decision=decision)).state == "succeeded"
        stored = await found.stored(child)
        assert (stored.model_access, stored.parent_id, stored.depth) == ("platform", parent, 1)
        assert orders.memory(env.context).held[child] == 1
        assert f"order_provisioned session_id={child} seq=1 access=platform" in "\n".join(found.lines)
        # the hub made no decision for the child: it starts on no access and fails with the reason people see
        other = uuid7()
        decision = {**accepted, "child_session_id": other, "child_access": None}
        assert (await found.subagent(parent, child=other, prompt="again", decision=decision)).state == "succeeded"
        assert (await found.stored(other)).state == "failed"
        assert ("failed", orders.MISSING) in await found.ops.kit.transitions(other)

    run(rig, body)


def test_a_child_listed_before_its_start_runs_the_model_of_its_entry(rig: Rig) -> None:
    """The device state lists the child before its start ran: its entry counts from then on, and nothing of the
    registration answer names a model for the start any more (`orders.forget` drops it for a listed child). The
    child runs the model its entry names - the task's, as a required model -, never silently its parent's."""

    async def body(env: Any) -> None:
        found = await setup(env)
        parent = await found.parent()
        row = await found.stored(parent)
        assert row.model_id != PRO
        child = uuid7()
        found.service.env.desired = {**DECIDES, "sessions": [entry_of(row, child)]}
        decision = {"state": "accepted", "child_session_id": child, "child_access": PLATFORM}
        assert (await found.subagent(parent, child=child, decision=decision)).state == "succeeded"
        stored = await found.stored(child)
        assert (stored.model_access, stored.model_id) == ("platform", PRO)
        # also when the request named another one: a listed child runs the model of its entry (rule E-76, ADR-1027
        # amendment of 2026-12-29); only towards an older hub, which decides no model, the request's own counts (its
        # answer names no access order either, so that child gets no access)
        older = {"subscriptions": {"api": 5, "shared": [], "duplicates": []}}
        for hub, prompt, model in ((DECIDES, "again", PRO), (older, "once more", FLASH)):
            asked = uuid7()
            found.service.env.desired = {**hub, "sessions": [entry_of(row, asked)]}
            decision = {"state": "accepted", "child_session_id": asked, "child_access": PLATFORM}
            op = await found.subagent(parent, child=asked, prompt=prompt, decision=decision, model_id=FLASH)
            assert op.state == "succeeded"
            async with env.pool.connection() as conn:
                assert await instructions.requested_model(conn, asked) == model
            assert (await found.stored(asked)).model_id == (model if hub is DECIDES else None)

    run(rig, body)


def test_a_child_whose_answer_the_restarted_daemon_forgot_runs_the_model_of_its_entry(
    rig: Rig, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The daemon restarted between the registration and the start: its memory of the answer is empty. The device
    state lists the child by then, so the start takes the order and the model of its entry - not the model the
    forgotten answer named, and not the parent's."""

    async def body(env: Any) -> None:
        found = await setup(env)
        parent = await found.parent()
        row = await found.stored(parent)
        child = uuid7()
        found.service.env.desired = {**DECIDES, "sessions": [entry_of(row, child)]}
        decision = {
            "state": "accepted",
            "child_session_id": child,
            "child_access": PLATFORM,
            "child_model": {"model_id": FLASH, "required": True},
        }
        # the restart: whatever the answer named is gone when the start asks for it
        monkeypatch.setattr(orders, "remember", lambda *_args, **_more: None)
        assert (await found.subagent(parent, child=child, decision=decision)).state == "succeeded"
        assert orders.remembered_model(env.context, child) is None
        stored = await found.stored(child)
        assert (stored.model_access, stored.model_id) == ("platform", PRO)

    run(rig, body)


def test_the_model_of_a_childs_entry(rig: Rig) -> None:
    async def body(env: Any) -> None:
        found = await setup(env)
        row = await found.stored(await found.parent())
        senv = found.service.env
        child = uuid7()
        plain = child_desired(row, child)
        assert (plain.model_id_pref, plain.model_required) == (row.model_id, False)
        # no device state, and one that does not list the child: the start stays as it is
        senv.desired = None
        assert listed_model(senv, plain) == plain
        senv.desired = {**DECIDES, "sessions": [entry_of(row, uuid7())]}
        assert listed_model(senv, plain) == plain
        # a malformed entry, and an entry that names another task, are not the child's
        senv.desired = {**DECIDES, "sessions": [entry_of(row, child, depth=-1)]}
        assert listed_model(senv, plain) == plain
        senv.desired = {**DECIDES, "sessions": [entry_of(row, child, task_id=uuid7())]}
        assert listed_model(senv, plain) == plain
        # the entry's model, required as the hub says
        senv.desired = {**DECIDES, "sessions": [entry_of(row, child)]}
        taken = listed_model(senv, plain)
        assert (taken.model_id_pref, taken.model_required, taken.bound_family) == (PRO, True, None)
        assert taken.access == plain.access
        # a bound child: the model of its binding (ADR-791), whatever the entry's own fields say
        binding = {"family": "openrouter", "model_id": FLASH}
        senv.desired = {**DECIDES, "sessions": [entry_of(row, child, binding=binding)]}
        taken = listed_model(senv, plain)
        assert (taken.model_id_pref, taken.model_required) == (FLASH, True)
        assert (taken.bound_family, taken.bound_model_id) == ("openrouter", FLASH)

    run(rig, body)
