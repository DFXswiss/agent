"""U-RUN-operations (KONZEPT E-73, ADR-818 section 5): a child session starts before a device state lists it, so the
registration of its `subagent.request` names the model it asked for (`child_model`, only towards a hub that decides
the model access) and the hub answers its access order (`child_access`), which the runner keeps for the child's
start."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from agent_runner.model import orders
from agent_runner.operations import register
from agent_runner.sessions import records as session_records
from agent_runner.subagents import controller
from agent_runner.vm.named import NamedVm

from ..named_vms import vm_wire
from ..reconcile.rig import Env, Rig
from ..sessions.kit import OTHER_VM, WG, named_for, session_id
from .kit import ok, run, setup

PROGRAM_ANSWER = (
    Path(__file__).resolve().parents[4]
    / "contracts/fixtures/api/device-operations.response/valid/subagent-program.json"
)
"""An answer that names the child's agent program (ADR-1027)."""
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
MODEL = {"model_id": "claude-sonnet-5-5", "required": True}
"""`child_model` of the answer: the task's model, which the hub decided the child's access for."""
NO_MODEL = {"model_id": None, "required": False}


def test_the_decision_with_the_order_of_the_child() -> None:
    accepted = {"state": "accepted", "child_session_id": CHILD}
    found = register.parse_decision({**accepted, "child_access": ORDER})
    assert (found.child_access, found.child_access_named) == (orders.parse(ORDER), True)
    undecided = register.parse_decision({**accepted, "child_access": None})
    assert (undecided.child_access, undecided.child_access_named) == (None, True)
    plain = register.parse_decision(accepted)
    assert (plain.child_access, plain.child_access_named, plain.child_model) == (None, False, None)
    # the model the hub decided the child's access for, and whether it is a required model
    decided = register.parse_decision({**accepted, "child_access": ORDER, "child_model": MODEL})
    assert decided.child_model == orders.ChildModel("claude-sonnet-5-5", True)
    unnamed = register.parse_decision({**accepted, "child_access": None, "child_model": NO_MODEL})
    assert unnamed.child_model == orders.ChildModel(None, False)
    for wrong in (
        {**accepted, "child_access": {**ORDER, "seq": 0}},
        {**accepted, "child_access": "subscription"},
        {**accepted, "child_order": ORDER},
        {"state": "denied", "error_code": "rights_denied", "child_access": None},
        {**accepted, "child_model": None},
        {**accepted, "child_model": "claude-sonnet-5-5"},
        {**accepted, "child_model": {"model_id": "claude-sonnet-5-5"}},
        {"state": "denied", "error_code": "rights_denied", "child_model": MODEL},
    ):
        with pytest.raises(ValueError, match=r"decision|access|model"):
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


def test_the_answer_names_the_model_the_childs_order_was_decided_for(rig: Rig) -> None:
    """A subagent that names no model runs the task's model as a required model (ADR-641 section 2): the hub decides
    its access for that model and names it with the order, and the child's start takes both from the answer."""

    async def body(env: Env) -> None:
        took: list[Any] = []
        vms: list[NamedVm | None] = []
        programs: list[Any] = []
        held: dict[str, Any] = {}

        async def start(_ctx: Any) -> dict[str, Any]:
            context = held["context"]
            took.append((orders.remembered(context, CHILD), orders.remembered_model(context, CHILD)))
            vms.append(orders.remembered_vm(context, CHILD))
            programs.append(orders.remembered_program(context, CHILD))
            return {}

        kit_ = await setup(env, executors={"subagent.request": start})
        sid = await kit_.session()
        context = held["context"] = kit_.pipeline.env.context
        kit_.pipeline.env.desired = DECIDES
        accepted = {"state": "accepted", "child_session_id": CHILD}

        async def request(prompt: str, **answer: Any) -> None:
            kit_.hub.decisions.append({**accepted, **answer})
            done = await kit_.run(sid, "subagent.request", {**SUBAGENT, "prompt": prompt})
            assert done.state == "succeeded", kit_.answers()[-1]

        # the task's model, required: the child's start reads it with the order while the operation runs
        await request("a", child_access=ORDER, child_model=MODEL)
        assert took.pop() == (orders.parse(ORDER), orders.ChildModel("claude-sonnet-5-5", True))
        # the operation ended without a session of the child: neither is left behind
        assert (orders.remembered(context, CHILD), orders.remembered_model(context, CHILD)) == (None, None)
        # an answer without a decision still names the model; one of a hub that names none leaves none
        await request("b", child_access=None, child_model=NO_MODEL)
        assert took.pop() == (None, orders.ChildModel(None, False))
        await request("c", child_access=ORDER)
        assert took.pop() == (orders.parse(ORDER), None)
        # a child the hub placed on another device (ADR-631 section 7) takes its order from that device's state: the
        # answer names both as for every child, and this device keeps neither (`pipeline._decide`)
        await request("d", child_access=ORDER, child_model=MODEL, child_elsewhere=True)
        assert took.pop() == (None, None)
        # rule E-110: the child's VM (`child_vm`) is kept for its start here, like its order, and dropped with the
        # operation; a child placed on another device takes its VM from that device's state
        assert vms == [named_for(WG), named_for(WG), named_for(WG), None]
        await request("e", child_access=ORDER, child_vm=vm_wire(OTHER_VM), child_vm_cpus=8)
        assert (took.pop(), vms.pop()) == ((orders.parse(ORDER), None), OTHER_VM)
        assert orders.remembered_vm(context, CHILD) is None
        # an answer that names none leaves none, also with the former size of a hub before rule E-110
        await request("f", child_access=ORDER, child_vm=None, child_vm_cpus=8)
        assert (took.pop(), vms.pop()) == ((orders.parse(ORDER), None), None)
        # ADR-1027: the child's agent program (`child_program`) the same way; an answer names none for a child elsewhere
        assert set(programs) == {None}
        named = json.loads(PROGRAM_ANSWER.read_text(encoding="utf-8"))["child_program"]
        await request("g", child_access=ORDER, child_program=named)
        assert (programs.pop() or [None])[0] == "codex-app-server"
        assert orders.remembered_program(context, CHILD) is None
        # the model reaches the child's start, required where the hub says so
        parent = await kit_.kit.stored(sid)
        decided = controller.child_desired(parent, CHILD, None, orders.parse(ORDER), orders.parse_model(MODEL))
        assert (decided.model_id_pref, decided.model_required) == ("claude-sonnet-5-5", True)
        # an answer that names no model is the hub's decision too (rule E-76, ADR-1027 amendment of 2026-12-29): the
        # program's default, neither the parent's model nor the request's
        for asked in (None, "claude-opus-5-5"):
            plain = controller.child_desired(parent, CHILD, asked, orders.parse(ORDER), orders.parse_model(NO_MODEL))
            assert (plain.model_id_pref, plain.model_required) == (None, False)
        # only without an answer about the model (an older hub) the request's own counts, as a required model
        own = controller.child_desired(parent, CHILD, "claude-opus-5-5", orders.parse(ORDER), None)
        assert (own.model_id_pref, own.model_required) == ("claude-opus-5-5", True)

    run(rig, body)
