"""The tool's end of a tunnel at the hub (`GET /v1/vnc/{request}`), opened so that one refused or lost upgrade is not
the end of it (ADR-5285, ADR-106 section 3): `steady` signs and asks again after each of `PAUSES`, and what still fails
is `Unjoined` with the hub's status."""

from __future__ import annotations

import asyncio
import contextlib
from collections.abc import AsyncIterator, Callable, Mapping, Sequence

from agent_platform.wsclient import HandshakeFailed
from agent_runner.vnc.tunnel import Connect, Socket

PAUSES = (1.0, 3.0)
"""Seconds before the second and the third try."""


class Unjoined(Exception):
    """The hub took no upgrade: its `status` of the last try, 0 without an answer."""

    def __init__(self, status: int) -> None:
        super().__init__(status)
        self.status = status


def steady(
    upgrade: Callable[[], tuple[str, Mapping[str, str]]], connect: Connect, *, pauses: Sequence[float] | None = None
) -> Connect:
    """`connect` with further tries (module docstring); each one is signed anew by `upgrade`, since the hub takes a
    signature once."""

    @contextlib.asynccontextmanager
    async def opened(url: str, headers: Mapping[str, str]) -> AsyncIterator[Socket]:
        async with contextlib.AsyncExitStack() as stack:
            waits = list(PAUSES if pauses is None else pauses)
            while True:
                try:
                    socket = await stack.enter_async_context(connect(url, headers))
                    break
                except (HandshakeFailed, OSError) as error:
                    if not waits:
                        raise Unjoined(error.status if isinstance(error, HandshakeFailed) else 0) from None
                await asyncio.sleep(waits.pop(0))
                url, headers = upgrade()
            yield socket

    return opened
