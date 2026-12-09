"""U-RUN-subagents (KONZEPT E-69, ADR-818 section 5): a child session starts on the access the hub ordered for it in
the registration answer of its `subagent.request` (`child_access`), end to end through the pipeline, the executor
`Subagents.start_child` and the session start - and on no access when the hub named no order."""

from __future__ import annotations

from typing import Any

from agent_runner.crypto.ids import uuid7
from agent_runner.model import orders

from ..reconcile.rig import Rig
from .kit import run, setup

DECIDES = {"subscriptions": {"api": 6, "shared": [], "duplicates": []}}
PLATFORM = {"seq": 1, "kind": "platform", "wait": None, "cause": {"trigger": "child", "reason": None}}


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
