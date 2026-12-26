"""An event loop whose clock a test puts forward, for the timers of code that waits for hours.

`run(body())` runs a coroutine like `asyncio.run`; `await forward(3600)` inside it moves the loop's clock by an hour, so
every timer due by then fires in its order (`call_later`, `asyncio.sleep`, `asyncio.timeout`) and the callbacks run.
Nothing is replaced in the code under test, and what waits for a process or a socket still takes its real time. A
periodic timer sets its next one when it fires, so several periods are several calls of `forward`.
"""

from __future__ import annotations

import asyncio
from collections.abc import Coroutine
from typing import Any

PASSES = 20
"""The passes of the loop after its clock moved: a timer's callback, the task it starts and what that task awaits."""


class ForwardLoop(asyncio.SelectorEventLoop):
    ahead = 0.0

    def time(self) -> float:
        return super().time() + self.ahead


async def forward(seconds: float) -> None:
    loop = asyncio.get_running_loop()
    assert isinstance(loop, ForwardLoop)
    loop.ahead += seconds
    for _ in range(PASSES):
        await asyncio.sleep(0)


def run[T](body: Coroutine[Any, Any, T]) -> T:
    return asyncio.run(body, loop_factory=ForwardLoop)
