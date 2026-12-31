"""The controller's socket beside the runner's main loop (spec 16 section 18.1).

The runner does nearly all its work in one event loop. On 2026-12-31 a device whose loop was busy for minutes answered
the CI controller's `review` later than the controller waits (`controller.RUNNER_ANSWER_S`), poll after poll, so its
pull requests stayed without checks although their Review 1 had passed. The socket therefore has a thread with an event
loop of its own (`Beside`):

- **Answered in the thread** is what `own` gives a function for (`Own`): the `review` whose answer is the hub's
  (`answers`), read with a hub client of the thread (`sync.runtime.own_client`: its own connections, its own name
  look-ups). Nothing of it runs in the main loop.
- **Handed to the main loop** is every other operation, whose records, locks and tasks live there. It goes on there
  when the controller stopped waiting, as before.
- **A late answer is not lost** (`LATE`: `review` and `pull`). A question that is asked again while the first one still
  runs joins it, and an answer that came after everybody who asked had gone is kept for `LATE_KEEP_S` and given to the
  next identical question, once. So a hub or a main loop slower than the controller's bound delays the answer to the
  next question instead of starting it from the beginning each time. A refusal, a failure and an answer whose read of
  the hub failed (`unread`) are never kept.

`serve` starts the thread and returns once the socket listens; `Beside.close` closes the socket and ends the thread.
Work the thread handed to the main loop is not ended by it.
"""

from __future__ import annotations

import asyncio
import contextlib
import contextvars
import functools
import json
import threading
import time
from collections.abc import AsyncIterator, Awaitable, Callable, Mapping
from pathlib import Path
from typing import Any

from agent_runner.ci import link
from agent_runner.ci.area import Area, recorded_review
from agent_runner.github import review_records
from agent_runner.sync.runtime import own_client

Answer = Mapping[str, Any]
OnMain = Callable[[Callable[[], Awaitable[Answer]]], Awaitable[Answer]]
"""Runs a call in the main loop and gives its answer (or its exception) to the thread."""
Own = Callable[[OnMain], contextlib.AbstractAsyncContextManager[Mapping[str, Callable[[Answer], Awaitable[Answer]]]]]
"""Opens, in the thread, the functions that answer an operation there, by its name."""

LATE = frozenset({"review", "pull"})
"""The questions that change nothing and may wait for the hub: asked again they join, and a late answer is kept."""
LATE_KEEP_S = 30.0
"""How long an answer nobody heard waits for its question to be asked again (three ticks of the controller)."""


def answers(area: Area, context: Any) -> Own:
    """What the thread answers for `area`: `review` from the hub's records. Where the comments decide, this device's
    record does (`Area.commented`), read in the main loop. A device without a hub answers everything there."""

    @contextlib.asynccontextmanager
    async def own(on_main: OnMain) -> AsyncIterator[Mapping[str, Callable[[Answer], Awaitable[Answer]]]]:
        client = own_client(context)
        if client is None:
            yield {}
            return
        facts = functools.partial(review_records.read, context, client=client)

        async def review(body: Answer) -> Answer:
            found = await recorded_review(body, facts)
            return found if found is not None else await on_main(lambda: area.commented(body))

        try:
            yield {"review": review}
        finally:
            await client.aclose()

    return own


class Beside:
    """The thread of the socket (module docstring); made and closed in the main loop."""

    def __init__(
        self,
        path: Path,
        handler: link.Handler,
        *,
        gid: int | None,
        failed: Callable[[str, BaseException], None],
        own: Own,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self.path = path
        self.handler = handler
        self.gid = gid
        self.failed = failed
        self.own = own
        self.clock = clock
        self.main = asyncio.get_running_loop()
        self.context = contextvars.copy_context()
        self.listening: asyncio.Future[None] = self.main.create_future()
        self.carried: set[asyncio.Task[None]] = set()
        """The calls that run in the main loop for the thread."""
        self.near: Mapping[str, Callable[[Answer], Awaitable[Answer]]] = {}
        self.asking: dict[tuple[str, str], asyncio.Task[Answer]] = {}
        self.unheard: dict[tuple[str, str], tuple[Answer, float]] = {}
        """Late answers and until when they are kept."""
        self.loop: asyncio.AbstractEventLoop | None = None
        self.ending: asyncio.Event | None = None
        self.thread = threading.Thread(target=self._thread, name="ci-link", daemon=True)

    # -- in the main loop ------------------------------------------------------------------------------------------

    async def close(self) -> None:
        if self.loop is not None and self.ending is not None:
            with contextlib.suppress(RuntimeError):  # the thread's loop ended by itself
                self.loop.call_soon_threadsafe(self.ending.set)
        await asyncio.to_thread(self.thread.join)

    def _carry(self, call: Callable[[], Awaitable[Answer]], answered: asyncio.Future[Answer]) -> None:
        async def carry() -> None:
            try:
                found = await call()
            except Exception as error:  # the thread's connection turns it into the controller's code
                self._tell(answered, None, error)
            else:
                self._tell(answered, found, None)

        task = self.main.create_task(carry())
        self.carried.add(task)
        task.add_done_callback(self.carried.discard)

    def _tell(self, answered: asyncio.Future[Answer], found: Answer | None, error: Exception | None) -> None:
        def settle() -> None:
            if answered.done():
                return
            if error is not None:
                answered.set_exception(error)
            else:
                answered.set_result({} if found is None else found)

        with contextlib.suppress(RuntimeError):  # the thread ended meanwhile: nobody waits any more
            answered.get_loop().call_soon_threadsafe(settle)

    # -- in the thread ---------------------------------------------------------------------------------------------

    def _thread(self) -> None:
        try:
            asyncio.run(self._run())
        except BaseException as error:
            self._in_main(self._not_listening, error)

    def _in_main(self, call: Callable[..., None], *args: Any) -> None:
        with contextlib.suppress(RuntimeError):  # the main loop is closed: the daemon ended
            self.main.call_soon_threadsafe(functools.partial(call, *args), context=self.context)

    def _now_listening(self) -> None:
        if not self.listening.done():
            self.listening.set_result(None)

    def _not_listening(self, error: BaseException) -> None:
        if not self.listening.done():
            self.listening.set_exception(error)
        else:
            self.failed("link", error)

    async def _run(self) -> None:
        self.loop, self.ending = asyncio.get_running_loop(), asyncio.Event()
        async with self.own(self.on_main) as near:
            self.near = near
            server = await link.serve(
                self.path,
                self.handle,
                gid=self.gid,
                failed=lambda op, error: self._in_main(self.failed, op, error),
                told=self._told,
            )
            self._in_main(self._now_listening)
            try:
                await self.ending.wait()
            finally:
                server.close()

    async def on_main(self, call: Callable[[], Awaitable[Answer]]) -> Answer:
        answered: asyncio.Future[Answer] = asyncio.get_running_loop().create_future()
        self._in_main(self._carry, call, answered)
        return await answered

    async def _find(self, op: str, body: Answer) -> Answer:
        near = self.near.get(op)
        return await (self.on_main(lambda: self.handler(op, body)) if near is None else near(body))

    async def handle(self, op: str, body: Answer) -> Answer:
        """One question of the controller (module docstring)."""
        if op not in LATE:
            return await self._find(op, body)
        key = _key(op, body)
        kept = self.unheard.pop(key, None)
        if kept is not None and self.clock() < kept[1]:
            return kept[0]
        task = self.asking.get(key)
        if task is None:
            task = self.asking[key] = asyncio.create_task(self._find(op, body))
            task.add_done_callback(functools.partial(self._asked, key))
        return await asyncio.shield(task)

    def _asked(self, key: tuple[str, str], task: asyncio.Task[Answer]) -> None:
        self.asking.pop(key, None)
        if not task.cancelled():
            task.exception()  # taken here as well: everybody who asked may be gone

    def _told(self, op: str, body: Answer, answer: Answer, heard: bool) -> None:
        """An answer went to the one who asked, or that one had gone. They are told in the order they asked, so an
        answer the last of them heard is not kept."""
        if op not in LATE:
            return
        now, key = self.clock(), _key(op, body)
        self.unheard = {other: kept for other, kept in self.unheard.items() if now < kept[1] and other != key}
        if not heard and answer.get("unread") is None:
            self.unheard[key] = (answer, now + LATE_KEEP_S)


def _key(op: str, body: Answer) -> tuple[str, str]:
    return op, json.dumps(body, sort_keys=True)


async def serve(
    path: Path,
    handler: link.Handler,
    *,
    gid: int | None,
    failed: Callable[[str, BaseException], None],
    own: Own,
) -> Beside:
    """Listen on `path` in a thread of its own (module docstring); raises what kept the socket from being opened."""
    found = Beside(path, handler, gid=gid, failed=failed, own=own)
    found.thread.start()
    try:
        await found.listening
    except BaseException:
        await found.close()
        raise
    return found
