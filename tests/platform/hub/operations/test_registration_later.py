"""U-HUB-operations-later (ADR-5802): a registration with `later` is answered `queued` while it waits for its turn, and
the device gets the decision at `POST /v1/device/operations/answer` (`agent_hub.operations.later`)."""

from __future__ import annotations

import asyncio
import time
from typing import Any
from uuid import UUID

import pytest

from agent_hub.audit.chain import AUDIT_LOCK
from agent_hub.operations import copies, later
from tests.platform.hub.lock_waits import LIMIT, STEP
from tests.platform.hub.operations.support import Ops
from tests.platform.hub.orgs.support import new_id

ANSWER = "/v1/device/operations/answer"


def _ask(ops: Ops, operation: str, device: Any = None) -> Any:
    return ops.fleet.client(device or ops.device).post(ANSWER, json={"operation_id": operation})


def _decision(ops: Ops, operation: str) -> dict[str, Any]:
    until = time.monotonic() + LIMIT
    while True:
        answer: dict[str, Any] = _ask(ops, operation).json()
        if "queued" not in answer:
            return answer
        assert time.monotonic() < until, "the registration was never decided"
        time.sleep(STEP)


def test_a_registration_behind_the_audit_lock_is_answered_before_its_decision(ops: Ops) -> None:
    body = {**ops.request(ops.session()[1]), "later": True}
    operation = body["operation_id"]
    with ops.hub.pool.connection() as other, other.transaction():
        other.execute("SELECT pg_advisory_xact_lock(%s)", (AUDIT_LOCK,))
        assert ops.register(body).json() == {"queued": operation}
        assert _ask(ops, operation).json() == {"queued": operation}
        assert ops.register(body).json() == {"queued": operation}  # the repeat joins the running one
        assert ops.fleet.rows("SELECT 1 FROM hub.operation WHERE id = %s", operation) == []  # nothing is decided yet
    assert _decision(ops, operation) == {"state": "accepted"}
    assert _ask(ops, operation).json() == {"state": "accepted"}  # as often as it is asked for
    assert ops.state(operation) == "accepted"
    assert ops.register(body).json() == {"state": "accepted", "replayed": True}


def test_a_registration_that_is_decided_at_once_is_answered_with_its_decision(
    ops: Ops, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(later, "HOLD_SECONDS", LIMIT)
    body = {**ops.request(ops.session()[1]), "later": True}
    assert ops.register(body).json() == {"state": "accepted"}
    assert _ask(ops, body["operation_id"]).status_code == 404  # it had its answer, so nothing is held


def test_the_failure_of_a_registration_is_the_answer_of_the_ask(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(later, "HOLD_SECONDS", 0.0)

    async def scene() -> None:
        ends = asyncio.Event()

        async def registered() -> dict[str, Any]:
            await ends.wait()
            raise ValueError("refused")

        device, operation = UUID(new_id()), new_id()
        assert await later.answered(device, operation, asyncio.create_task(registered())) == {"queued": operation}
        ends.set()
        with pytest.raises(ValueError, match="refused"):
            await later.ask(device, operation)
        await later.stop()

    asyncio.run(scene())


def test_only_the_device_that_registered_gets_the_decision(ops: Ops) -> None:
    body = {**ops.request(ops.session()[1]), "later": True}
    operation = body["operation_id"]
    with ops.hub.pool.connection() as other, other.transaction():
        other.execute("SELECT pg_advisory_xact_lock(%s)", (AUDIT_LOCK,))
        assert ops.register(body).json() == {"queued": operation}
        assert _ask(ops, operation, ops.outbox.scene.other_device).status_code == 404
        assert _ask(ops, new_id()).status_code == 404
    assert _decision(ops, operation) == {"state": "accepted"}


def test_an_answer_is_held_for_a_while_and_then_forgotten(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(later, "HOLD_SECONDS", 0.0)
    monkeypatch.setattr(later, "KEEP_SECONDS", 0.05)
    device, operation = UUID(new_id()), new_id()

    async def scene() -> None:
        ends = asyncio.Event()

        async def registered() -> dict[str, Any]:
            await ends.wait()
            return {"state": "accepted"}

        assert "queued" in await later.answered(device, operation, asyncio.create_task(registered()))
        ends.set()
        assert await later.ask(device, operation) == {"state": "accepted"}
        async with asyncio.timeout(LIMIT):
            while later._ACCEPTED:
                await asyncio.sleep(STEP)

    asyncio.run(scene())


def test_a_hub_that_stops_waits_for_what_it_accepted(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(later, "HOLD_SECONDS", 0.0)
    done: list[str] = []

    async def scene() -> None:
        async def registered() -> dict[str, Any]:
            await asyncio.sleep(0.05)
            done.append("registered")
            return {"state": "accepted"}

        await later.answered(UUID(new_id()), new_id(), asyncio.create_task(registered()))
        assert done == []
        await later.stop()

    asyncio.run(scene())
    assert (done, later._ACCEPTED) == (["registered"], {})


def test_whether_a_device_takes_the_answer_later_makes_no_other_registration(ops: Ops) -> None:
    """The repeat without `later`, as of a runner that was put back to an older version, joins the running one."""
    body = ops.request(ops.session()[1])
    with ops.hub.pool.connection() as other, other.transaction():
        other.execute("SELECT pg_advisory_xact_lock(%s)", (AUDIT_LOCK,))
        assert "queued" in ops.register({**body, "later": True}).json()
        assert len(copies._RUNNING) == 1
    assert ops.register(body).json()["state"] == "accepted"
    assert _decision(ops, body["operation_id"]) == {"state": "accepted"}
