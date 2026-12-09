"""U-RUN-operations (KONZEPT E-69, ADR-818 section 5): a child session starts before a device state lists it, so the
registration of its `subagent.request` names the model it asked for (`child_model`, only towards a hub that decides
the model access) and the hub answers its access order (`child_access`), which the runner keeps for the child's
start."""

from __future__ import annotations

from typing import Any

import pytest

from agent_runner.model import orders
from agent_runner.operations import register
from agent_runner.sessions import records as session_records
from agent_runner.subagents import controller

from ..reconcile.rig import Env, Rig
from ..sessions.kit import session_id
from .kit import ok, run, setup

SUBAGENT = {"purpose": "Review", "prompt": "Review PR 7."}
CHILD = session_id(42)
ORDER = {
    "seq": 1,
    "kind": "subscription",
    "source": "file",
    "file": "max-01",
    "wait": None,
    "cause": {"trigger": "child", "reason": None},
}
RECORD = "01930060-0000-7000-8000-000000000060"
RECORD_ORDER = {
    **{name: value for name, value in ORDER.items() if name != "file"},
    "source": "shared",
    "subscription_id": RECORD,
}
"""An order for a further subscription: the child's remembered order names its record."""
DECIDES = {"subscriptions": {"api": 6, "shared": [], "duplicates": []}}


def test_the_decision_with_the_order_of_the_child() -> None:
    accepted = {"state": "accepted", "child_session_id": CHILD}
    found = register.parse_decision({**accepted, "child_access": ORDER})
    assert (found.child_access, found.child_access_named) == (orders.parse(ORDER), True)
    undecided = register.parse_decision({**accepted, "child_access": None})
    assert (undecided.child_access, undecided.child_access_named) == (None, True)
    plain = register.parse_decision(accepted)
    assert (plain.child_access, plain.child_access_named) == (None, False)
    for wrong in (
        {**accepted, "child_access": {**ORDER, "seq": 0}},
        {**accepted, "child_access": "subscription"},
        {**accepted, "child_order": ORDER},
        {"state": "denied", "error_code": "rights_denied", "child_access": None},
    ):
        with pytest.raises(ValueError, match=r"decision|access"):
            register.parse_decision(wrong)


def test_the_registration_names_the_model_and_keeps_the_order(rig: Rig) -> None:
    async def body(env: Env) -> None:
        took: list[Any] = []
        held: dict[str, Any] = {}

        async def start(_ctx: Any) -> dict[str, Any]:
            # the child's start reads its order while the operation runs (`subagents.controller.start_child`)
            took.append(orders.remembered(held["context"], CHILD))
            return {}

        kit_ = await setup(env, executors={"subagent.request": start, "task.set_title": ok})
        sid = await kit_.session()
        session_env = kit_.pipeline.env
        context = held["context"] = session_env.context

        async def request(params: dict[str, Any], decision: dict[str, Any], op_type: str = "subagent.request") -> Any:
            kit_.hub.decisions.append(decision)
            done = await kit_.run(sid, op_type, params)
            assert done.state == "succeeded", kit_.answers()[-1]
            return kit_.hub.requests[-1]

        accepted = {"state": "accepted", "child_session_id": CHILD}
        # a hub that does not decide the access: no model in the registration, no order kept
        session_env.desired = {"subscriptions": {"api": 5, "shared": [], "duplicates": []}}
        sent = await request({**SUBAGENT, "model_id": "claude-opus-5-5"}, accepted)
        assert "child_model" not in sent
        assert orders.remembered(context, CHILD) is None
        # a hub that decides: the model the request asked for, and the order of its answer for the child's start
        session_env.desired = DECIDES
        sent = await request(
            {**SUBAGENT, "prompt": "a", "model_id": "claude-opus-5-5"}, {**accepted, "child_access": ORDER}
        )
        assert sent["child_model"] == "claude-opus-5-5"
        assert took.pop() == orders.parse(ORDER)
        # the operation ended without a session of the child: its order is not left behind
        assert orders.remembered(context, CHILD) is None
        # a request without a model names none; an answer without a decision keeps that
        sent = await request({**SUBAGENT, "prompt": "b"}, {**accepted, "child_access": None})
        assert "child_model" not in sent
        assert took.pop() is None
        assert orders.remembered(context, CHILD) is None
        # the order names a further subscription, whose record this device opens for it (`orders.records`). The
        # child's session lives when its operation ends: the order stays the child's until the device state lists it
        await kit_.session(42)
        shared = orders.parse(RECORD_ORDER)
        await request({**SUBAGENT, "prompt": "c"}, {**accepted, "child_access": RECORD_ORDER})
        assert (took.pop(), orders.remembered(context, CHILD)) == (shared, shared)
        orders.forget(context, {sid, CHILD}, {"sessions": [{"session_id": sid}]})
        assert orders.records(context, None) == frozenset({RECORD})
        orders.forget(context, {sid, CHILD}, {"sessions": [{"session_id": CHILD, "access": RECORD_ORDER}]})
        # the listed entry names the record from now on
        assert (orders.remembered(context, CHILD), orders.records(context, None)) == (None, frozenset())
        # the child's start failed: its session ended, and with the operation its order is gone - no record is
        # opened for an order no start will take
        async with env.pool.connection() as conn:
            await session_records.update(conn, CHILD, state="failed")
        await request({**SUBAGENT, "prompt": "d"}, {**accepted, "child_access": RECORD_ORDER})
        assert took.pop() == shared
        assert (orders.remembered(context, CHILD), orders.records(context, None)) == (None, frozenset())
        # any other operation names none either
        sent = await request({"title": "Fix"}, {"state": "accepted"}, "task.set_title")
        assert "child_model" not in sent
        # the order reaches the child's start as its access
        orders.remember(context, CHILD, orders.parse(ORDER))
        parent = await kit_.kit.stored(sid)
        wanted = controller.child_desired(parent, CHILD, None, orders.remembered(context, CHILD))
        assert (wanted.access, wanted.depth, wanted.parent_session_id) == (orders.parse(ORDER), 1, sid)
        # no order, no access: nothing of the parent stands in for a decision (ADR-818 section 10)
        assert controller.child_desired(parent, session_id(43)).access is None

    run(rig, body)
