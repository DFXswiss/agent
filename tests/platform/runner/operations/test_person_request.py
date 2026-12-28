"""U-RUN-operations: `person.request` (ADR-351; 03-api.md section 9) through the real pipeline with the
contract-checking hub: checked, registered with the `person_request` the hub captures the task from - a new task ID,
the person, the urgency and a `task.meta` sealed by the device (the request never reaches the hub in plaintext) - and
`succeeded` with the task's ID; a subagent's request a hub accepts anyway fails `rights_denied`; the hub's answer names
the task. The pre-check that refuses it for every session (ADR-2911 as amended by #3282, `test_human.py`) is left out
here: what remains is the way of a request a runner before that rule already registered."""

from __future__ import annotations

import asyncio
from collections.abc import Mapping
from types import SimpleNamespace
from typing import Any

import pytest

from agent_runner.operations import register
from agent_runner.operations.executors import EXECUTORS
from agent_runner.operations.extensions import OperationFailed

from ..reconcile.rig import Rig
from .kit import run, setup

PERSON = "01930000-0000-7000-8000-0000000000aa"
PARAMS = {"person": PERSON, "title": "Release window", "text": "Tuesday or Thursday?", "urgency": "high"}


def test_a_request_captures_a_task_for_the_person(rig: Rig) -> None:
    async def body(env: Any) -> None:
        kit_ = await setup(env, executors=EXECUTORS)
        sid = await kit_.session()
        op = await kit_.run(sid, "person.request", dict(PARAMS))
        (registration,) = kit_.hub.requests
        request = registration["person_request"]
        assert (registration["type"], registration["local_check"], registration["dedupe"]) == (
            "person.request",
            "passed",
            None,
        )
        assert (request["assignee_id"], request["urgency"]) == (PERSON, "high")
        meta = request["meta_event"]["header"]
        assert (meta["kind"], meta["task"], meta["session"], meta["scope"], meta["ref"]) == (
            "task.meta",
            request["task_id"],
            "",
            "wg",
            "",
        )
        assert (op.state, op.result) == ("succeeded", {"task_id": request["task_id"]})
        assert op.answer == {"operation_id": op.id, "status": "succeeded", "result": {"task_id": request["task_id"]}}
        # neither the title nor the text reaches the hub in plaintext
        assert "Thursday" not in str(kit_.hub.requests)
        assert "Release window" not in str(kit_.hub.requests)

    run(rig, body)


def test_the_person_sees_the_reason_with_the_request() -> None:
    """ADR-2194: the reason of the request ends the description of the task captured for the person; a request without
    one (a session before the rule) keeps its text as it is. The reason fits the description's bound: the text is at
    most 4,000 characters, the line and a reason name at most 78."""
    assert register.described({"text": "Which window?"}) == "Which window?"
    reasoned = register.described({"text": "Which window?", "reason": "reserved_approval"})
    assert reasoned == "Which window?\n\nWhy only a person can settle it (ADR-2194): reserved_approval"
    longest = register.described({"text": "x" * 4000, "reason": "r" * 32})
    assert len(longest) <= 4096


def test_without_urgency_and_a_local_rejection_without_request(rig: Rig) -> None:
    async def body(env: Any) -> None:
        kit_ = await setup(env, executors=EXECUTORS)
        sid = await kit_.session()
        await kit_.run(sid, "person.request", {"person": PERSON, "title": "Hello", "text": "A question"})
        kit_.hub.decisions.append({"state": "rejected", "error_code": "params_invalid"})
        bad = await kit_.run(sid, "person.request", {"person": "someone", "title": "Hello", "text": "A question"})
        assert (bad.state, bad.error_code) == ("rejected", "params_invalid")
        first, second = kit_.hub.requests
        assert "urgency" not in first["person_request"]
        assert "person_request" not in second

    run(rig, body)


def test_a_subagent_request_a_hub_accepts_fails_rights_denied(rig: Rig) -> None:
    async def body(env: Any) -> None:
        kit_ = await setup(env, executors=EXECUTORS)
        sid = await kit_.session(depth=1)
        op = await kit_.run(sid, "person.request", dict(PARAMS))
        assert (op.state, op.error_code) == ("failed", "rights_denied")

    run(rig, body)


class KeyLostAfterParams:
    """The device's sealer that loses the workgroup key right after sealing the `operation.params` event (the
    workgroup was unassigned from the device in between): the `task.meta` of the request finds no key."""

    def __init__(self, sealer: Any) -> None:
        self.sealer = sealer
        self.sealed: list[str] = []

    async def seal(self, conn: Any, draft: Mapping[str, Any], *, min_epoch: int = 1) -> dict[str, object] | None:
        kind = str(draft["header"]["kind"])
        self.sealed.append(kind)
        if kind == "task.meta" and self.sealed.count("task.meta") == 1:
            return None
        found: dict[str, object] | None = await self.sealer.seal(conn, draft, min_epoch=min_epoch)
        return found


def test_a_request_whose_key_is_lost_waits_and_names_one_task(rig: Rig) -> None:
    """Without the key for its `task.meta` the registration waits like one without any key (`NoKey`); the next attempt
    seals both and the hub gets one request."""

    async def body(env: Any) -> None:
        kit_ = await setup(env, executors=EXECUTORS)
        sid = await kit_.session()
        sealer = KeyLostAfterParams(env.sync.pusher.sealer)
        kit_.pipeline.sealer = sealer
        op = await kit_.run(sid, "person.request", dict(PARAMS))
        assert sealer.sealed[:2] == ["operation.params", "task.meta"]
        assert sum("waiting_for_key" in line for line in kit_.lines) == 1
        (registration,) = kit_.hub.requests
        assert (op.state, op.result) == ("succeeded", {"task_id": registration["person_request"]["task_id"]})

    run(rig, body)


@pytest.mark.parametrize("registration", [None, {}, {"person_request": {}}, {"person_request": "x"}])
def test_an_operation_without_its_task_fails(registration: Any) -> None:
    ctx = SimpleNamespace(session=SimpleNamespace(depth=0), operation=SimpleNamespace(registration=registration))
    with pytest.raises(OperationFailed) as failed:
        asyncio.run(EXECUTORS["person.request"](ctx))
    assert failed.value.code == "params_invalid"


def test_the_answer_names_the_task() -> None:
    task = "01930000-0000-7000-8000-0000000000bb"
    decision = register.parse_decision({"state": "accepted", "request_task_id": task})
    assert (decision.state, decision.request_task_id) == ("accepted", task)
    assert register.parse_decision({"state": "accepted"}).request_task_id is None
    with pytest.raises(ValueError, match="uuid"):
        register.parse_decision({"state": "accepted", "request_task_id": "x"})
