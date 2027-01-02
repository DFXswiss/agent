"""U-RUN-prompts (ADR-5761): the notices of one sender for one session follow one another
(`agent_runner.prompts.inorder`), and once one does not go through those queued behind it are left to a later round at
once."""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable
from types import SimpleNamespace
from typing import Any

import pytest

from agent_runner.prompts import inorder


def work(done: list[str], name: str, answer: bool = True) -> Callable[[], Awaitable[bool]]:
    async def hand() -> bool:
        done.append(f"{name} begins")
        await asyncio.sleep(0)
        done.append(f"{name} ends")
        return answer

    return hand


def test_hand_overs_of_one_session_follow_one_another() -> None:
    async def body() -> None:
        holder: Any = SimpleNamespace()
        done: list[str] = []
        told = await asyncio.gather(*(inorder.hand(holder, "s", work(done, name)) for name in "abc"))
        assert told == [True, True, True]
        assert done == [f"{name} {part}" for name in "abc" for part in ("begins", "ends")]
        assert getattr(holder, inorder.ATTRIBUTE) == {}  # nothing is kept of a session without a hand-over

    asyncio.run(body())


def test_a_hand_over_that_does_not_go_through_leaves_those_behind_it_to_a_later_round() -> None:
    async def body() -> None:
        holder: Any = SimpleNamespace()
        done: list[str] = []
        told = await asyncio.gather(
            inorder.hand(holder, "s", work(done, "a")),
            inorder.hand(holder, "s", work(done, "b", answer=False)),
            inorder.hand(holder, "s", work(done, "c")),
            inorder.hand(holder, "t", work(done, "other session")),
        )
        assert list(told) == [True, False, False, True]
        assert not [entry for entry in done if entry.startswith("c")]
        assert await inorder.hand(holder, "s", work(done, "c")) is True  # the later round

    asyncio.run(body())


def test_an_error_reaches_its_own_sender_only() -> None:
    async def body() -> None:
        holder: Any = SimpleNamespace()
        done: list[str] = []

        async def broken() -> bool:
            await asyncio.sleep(0)  # the second one queues behind it
            raise RuntimeError("bug")

        first = asyncio.create_task(inorder.hand(holder, "s", broken))
        second = asyncio.create_task(inorder.hand(holder, "s", work(done, "b")))
        with pytest.raises(RuntimeError, match="bug"):
            await first
        assert await second is False
        assert await inorder.hand(holder, "s", work(done, "b")) is True

    asyncio.run(body())
