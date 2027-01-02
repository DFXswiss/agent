"""U-HUB-operations-copies (ADR-1191): the repeat of a registration that still waits for its turn or runs joins it
(`agent_hub.operations.copies`): it takes no turn of its own and gets the same answer."""

from __future__ import annotations

import asyncio
import threading
import time
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from typing import Any
from uuid import UUID

import pytest

from agent_hub.audit import turns
from agent_hub.operations import copies
from agent_hub.operations.register import RegistrationRequest
from tests.platform.hub.lock_waits import LIMIT, STEP
from tests.platform.hub.operations.support import Ops
from tests.platform.hub.orgs.support import new_id


def _body(ops: Ops, **options: Any) -> RegistrationRequest:
    return RegistrationRequest.model_validate(ops.request(ops.session()[1], **options))


def test_repeats_join_the_registration_that_waits_for_its_turn(ops: Ops, monkeypatch: pytest.MonkeyPatch) -> None:
    body = ops.request(ops.session()[1])
    asked: list[None] = []
    joined: list[None] = []
    free = threading.Event()
    run, join = turns.REGISTRATIONS.run, copies.joined

    async def held(work: Callable[[], Any]) -> Any:
        asked.append(None)
        while not free.is_set():
            await asyncio.sleep(STEP)
        return await run(work)

    async def counted(*args: Any) -> Any:
        joined.append(None)
        return await join(*args)

    monkeypatch.setattr(turns.REGISTRATIONS, "run", held)
    monkeypatch.setattr(copies, "joined", counted)
    with ThreadPoolExecutor(3) as callers:
        answers = [callers.submit(ops.register, body) for _ in range(3)]
        try:
            until = time.monotonic() + LIMIT
            while len(joined) < 3 or not asked:
                assert time.monotonic() < until, (len(joined), len(asked))
                time.sleep(STEP)
        finally:
            free.set()
        assert [answer.result().json() for answer in answers] == [{"state": "accepted"}] * 3
    assert len(asked) == 1
    assert ops.state(body["operation_id"]) == "accepted"
    assert ops.register(body).status_code == 200  # a repeat after the end asks the database, as before
    assert len(asked) == 2
    assert not copies._RUNNING


def test_a_cancelled_request_leaves_its_registration_to_the_repeat(ops: Ops) -> None:
    body, device = _body(ops), UUID(ops.device.id)
    ran: list[None] = []

    async def scene() -> dict[str, Any]:
        free = asyncio.Event()

        async def registered() -> dict[str, Any]:
            ran.append(None)
            await free.wait()
            return {"state": "accepted"}

        first = asyncio.create_task(copies.joined(device, body, registered))
        await asyncio.sleep(0)
        first.cancel()
        with pytest.raises(asyncio.CancelledError):
            await first
        repeat = asyncio.create_task(copies.joined(device, body.model_copy(deep=True), registered))
        await asyncio.sleep(0)
        free.set()
        return await repeat

    assert asyncio.run(scene()) == {"state": "accepted"}
    assert len(ran) == 1
    assert not copies._RUNNING


def test_only_the_same_device_and_body_join_and_a_failure_is_the_answer_of_both(ops: Ops) -> None:
    body, device = _body(ops), UUID(ops.device.id)
    other = body.model_copy(update={"local_check": "rejected"})
    ran: list[None] = []

    async def scene() -> list[Any]:
        free = asyncio.Event()

        async def registered() -> dict[str, Any]:
            ran.append(None)
            await free.wait()
            raise ValueError("lost")

        calls = [
            asyncio.create_task(copies.joined(whose, what, registered))
            for whose, what in ((device, body), (device, body), (device, other), (UUID(new_id()), body))
        ]
        await asyncio.sleep(0.01)
        free.set()
        return await asyncio.gather(*calls, return_exceptions=True)

    assert [str(end) for end in asyncio.run(scene())] == ["lost"] * 4
    assert len(ran) == 3
    assert not copies._RUNNING


@pytest.mark.parametrize("failure", [None, ValueError("lost")])
def test_the_answer_of_a_long_registration_is_kept_for_the_repeat(
    ops: Ops, monkeypatch: pytest.MonkeyPatch, failure: Exception | None
) -> None:
    """Its requests may have been given up, so the next one gets the answer; a failure is never kept."""
    monkeypatch.setattr(copies, "WAITED_SECONDS", 0.0)
    monkeypatch.setattr(copies, "KEPT_SECONDS", 0.2)
    body, device = _body(ops), UUID(ops.device.id)
    ran: list[None] = []

    async def scene() -> list[int]:
        async def registered() -> dict[str, Any]:
            ran.append(None)
            if failure is not None:
                raise failure
            return {"state": "accepted"}

        counts = []
        for pause in (0.0, 0.0, 0.5):
            await asyncio.sleep(pause)
            await asyncio.gather(copies.joined(device, body, registered), return_exceptions=True)
            counts.append(len(ran))
        await asyncio.sleep(0.5)
        return counts

    assert asyncio.run(scene()) == ([1, 1, 2] if failure is None else [1, 2, 3])
    assert not copies._RUNNING
