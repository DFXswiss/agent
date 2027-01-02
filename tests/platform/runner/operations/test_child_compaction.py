"""The earlier compaction of a child in the registration of its `subagent.request` (ADR-5798): the runner names what the
request ordered, only to a hub that says it takes it, and keeps the number of the answer for the child's start."""

from __future__ import annotations

from typing import Any

import pytest

from agent_runner.model import orders
from agent_runner.operations import register
from agent_runner.operations.checks import TYPES
from agent_runner.subagents import controller

from ..reconcile.rig import Env, Rig
from ..sessions.kit import session_id
from .kit import run, setup

SUBAGENT = {"purpose": "Review", "prompt": "Review PR 7."}
CHILD = session_id(42)
ACCEPTED = {"state": "accepted", "child_session_id": CHILD}
TOKENS = 150_000


def test_the_answer_names_the_tokens_of_a_child_on_this_device() -> None:
    assert register.parse_decision(ACCEPTED).child_compact_tokens is None
    assert register.parse_decision({**ACCEPTED, "child_compact_tokens": TOKENS}).child_compact_tokens == TOKENS
    for wrong in (
        {**ACCEPTED, "child_compact_tokens": 1},
        {**ACCEPTED, "child_compact_tokens": "150000"},
        {"state": "accepted", "child_compact_tokens": TOKENS},
        {"state": "denied", "error_code": "rights_denied", "child_compact_tokens": TOKENS},
    ):
        with pytest.raises(ValueError, match=r"decision|sessions"):
            register.parse_decision(wrong)


def test_the_order_of_a_subagent_takes_only_a_boolean() -> None:
    rule = TYPES["subagent.request"].fields["early_compaction"]
    assert [rule(value) for value in (True, False, None, "on", 1)] == [True, True, False, False, False]


def test_the_registration_names_the_order_and_the_start_takes_the_answer(rig: Rig) -> None:
    async def body(env: Env) -> None:
        took: list[int | None] = []
        held: dict[str, Any] = {}

        async def start(_ctx: Any) -> dict[str, Any]:
            took.append(controller.child_compact_tokens(held["env"], CHILD))
            return {}

        kit_ = await setup(env, executors={"subagent.request": start})
        sid = await kit_.session()
        session_env = held["env"] = kit_.pipeline.env

        async def request(prompt: str, answer: dict[str, Any], **order: Any) -> Any:
            kit_.hub.decisions.append({**ACCEPTED, **answer})
            done = await kit_.run(sid, "subagent.request", {**SUBAGENT, "prompt": prompt, **order})
            assert done.state == "succeeded", kit_.answers()[-1]
            return kit_.hub.requests[-1]

        # a hub before the change: nothing is named, and the child starts as before
        sent = await request("a", {}, early_compaction=True)
        assert "child_compaction" not in sent
        assert took.pop() is None
        session_env.desired = {**(session_env.desired or {}), "child_compaction": True}
        sent = await request("b", {"child_compact_tokens": TOKENS})
        assert (sent["child_compaction"], took.pop()) == ("task", TOKENS)
        # the operation ended without a session of the child: nothing is left behind
        assert orders.remembered_compact_tokens(session_env.context, CHILD) is None
        sent = await request("c", {"child_compact_tokens": TOKENS}, early_compaction=True)
        assert (sent["child_compaction"], took.pop()) == ("on", TOKENS)
        sent = await request("d", {}, early_compaction=False)
        assert (sent["child_compaction"], took.pop()) == ("off", None)

    run(rig, body)
