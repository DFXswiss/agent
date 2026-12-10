"""U-RUN-taskwipe-hubstate (ADR-776): the state of a task the device holds rows of, from
`GET /v1/device/tasks/{task}` - `closed`, `open`, `gone` for `404` (the device no longer reads the task's workgroup),
None when nothing can be told."""

from __future__ import annotations

import asyncio
from typing import Any

import pytest

from agent_runner.crypto.ids import uuid7
from agent_runner.sync.http import HubRefusal, HubTransportError
from agent_runner.taskwipe import hubstate

TASK = uuid7()


class Client:
    def __init__(self, answer: Any) -> None:
        self.answer = answer
        self.asked: list[tuple[str, str]] = []

    async def request(self, method: str, target: str) -> Any:
        self.asked.append((method, target))
        if isinstance(self.answer, BaseException):
            raise self.answer
        return self.answer


@pytest.mark.parametrize(
    ("answer", "state"),
    [
        ({"task": {"task_id": TASK, "state": "closed"}}, "closed"),
        ({"task": {"task_id": TASK, "state": "idle"}}, "open"),
        (HubRefusal(404, "not_found"), "gone"),
        (HubRefusal(403, "forbidden"), None),
        (HubTransportError("unreachable"), None),
        ({"task": {"task_id": uuid7(), "state": "closed"}}, None),
        ({"task": "closed"}, None),
        (["not", "an", "object"], None),
    ],
)
def test_the_state_of_a_task(answer: Any, state: str | None) -> None:
    client = Client(answer)
    assert asyncio.run(hubstate.task_state(client, TASK)) == state
    assert client.asked == [("GET", f"/v1/device/tasks/{TASK}")]
