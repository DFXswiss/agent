"""The controller's socket beside the runner's main loop (spec 16 section 18.1).

The runner does nearly all its work in one event loop. On 2026-12-31 a device whose loop was busy for minutes answered
the CI controller's `review` later than the controller waits (`controller.RUNNER_ANSWER_S`), poll after poll, so its
pull requests stayed without checks although their Review 1 had passed. The socket therefore has a thread with an event
loop of its own (`Beside`):

- **Answered in the thread** is what `own` gives a function for (`Own`): the `review` whose answer is the hub's and the
  hub's `starts` (`answers`), read with a hub client of the thread (`sync.runtime.own_client`: its own connections, its
  own name look-ups). Nothing of it runs in the main loop.
- **Handed to the main loop** is every other operation, whose records, locks and tasks live there. It goes on there
  when the controller stopped waiting, as before.
- **A late answer is not lost** (`LATE`: `review`, `pull` and `starts`). A question that is asked again while the first
  one still runs joins it, and an answer that came after everybody who asked had gone is kept for its time (`LATE`) and
  given to the next identical question, once. So a hub or a main loop slower than the controller's bound delays the
  answer to the next question instead of starting it from the beginning each time. Giving an answer again never
  lengthens its time.
- **Only an answer that still holds is given to a later question** (`_stands`): a clean Review 1 record of the head, an
  owner, a list of starts. A "no" may be over by then - the record was made, the link was registered -, and the
  controller refuses a head for good on it; the device's record of a comment counts only while the hub says so. After
  such an answer the later question is read anew. A refusal, a failure and an answer whose read of the hub failed
  (`unread`) are never kept, nor is one to a question with `fresh`.
- **A late list of starts says nothing untrue.** The end of a start (`start_end`) drops every list whose read began
  before it: such a list still names the start, and the controller, which forgets a start once its end is confirmed,
  would take it a second time. And the controller counts the age of an admin's start past the review rule from the
  moment it asked (`controller._given`), so one who did not begin the read gets the ages with the time since then
  added (`Found.later`): a start looks older then, never younger.

`serve` starts the thread and returns once the socket listens; `Beside.close` closes the socket and ends the thread.
Work the thread handed to the main loop is not ended by it.
"""

from __future__ import annotations

import asyncio
import contextlib
import contextvars
import functools
import json
import math
import threading
import time
from collections.abc import AsyncIterator, Awaitable, Callable, Mapping
from pathlib import Path
from typing import Any

from agent_runner.ci import link
from agent_runner.ci.area import Area, recorded_review
from agent_runner.ci.starts import HubStarts
from agent_runner.github import review_records
from agent_runner.sync.runtime import own_client

Answer = Mapping[str, Any]
OnMain = Callable[[Callable[[], Awaitable[Answer]]], Awaitable[Answer]]
"""Runs a call in the main loop and gives its answer (or its exception) to the thread."""
Own = Callable[[OnMain], contextlib.AbstractAsyncContextManager[Mapping[str, Callable[[Answer], Awaitable[Answer]]]]]
"""Opens, in the thread, the functions that answer an operation there, by its name."""

LATE_KEEP_S = 30.0
"""How long an answer nobody heard waits for its question to be asked again (three ticks of the controller)."""
STARTS_KEEP_S = 900.0
"""The same for `starts`, which only a poll asks: a poll that waits for the runner at many pull requests takes minutes.
A list that old does no harm: its ages count on (`Found.later`), the hub itself decides every end the controller asks,
and what is newer comes with the next read, since a kept list is given once."""
LATE = {"review": LATE_KEEP_S, "pull": LATE_KEEP_S, "starts": STARTS_KEEP_S}
"""The questions that change nothing and may wait for the hub, each with how long a late answer is kept."""


class Found(dict[str, Any]):
    """An answer to a question of `LATE`, with the answer as it was read and when its reading began."""

    def __init__(self, answer: Answer, began: float) -> None:
        super().__init__(answer)
        self.read = answer
        self.began = began
        self.until: float | None = None
        """Until when it is kept, once it was given to a later question."""

    def later(self, now: float) -> Found:
        """The answer for one who asked after its reading began (module docstring)."""
        found, past = Found(self.read, self.began), self.read.get("past_review")
        if isinstance(past, list):
            waited = math.ceil((now - self.began) * 1000)
            found["past_review"] = [
                start if start.get("age_ms") is None else {**start, "age_ms": start["age_ms"] + waited}
                for start in past
            ]
        return found


def _stands(op: str, answer: Answer) -> bool:
    """Whether an answer also holds for one who asked after its reading began (module docstring)."""
    if op == "review":
        return answer.get("records") is True and answer.get("first") is True and answer.get("unread") is None
    return op != "pull" or isinstance(answer.get("owner"), Mapping)


def answers(area: Area, context: Any) -> Own:
    """What the thread answers for `area`: `review` from the hub's records, and the hub's `starts` with a reader of its
    own (`HubStarts`; the area's ends them). Where the comments decide, this device's record does (`Area.commented`),
    read in the main loop. A device without a hub answers everything there. Called in the main loop, which writes the
    reader's log lines."""
    main = asyncio.get_running_loop()

    def log(text: str) -> None:
        with contextlib.suppress(RuntimeError):  # the main loop is closed: the daemon ended
            main.call_soon_threadsafe(area.log, text)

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
            yield {"review": review, "starts": HubStarts(client, log).relayed}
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
        self.asking: dict[tuple[str, str], asyncio.Task[Found]] = {}
        self.unheard: dict[tuple[str, str], tuple[Found, float]] = {}
        """Late answers and until when they are kept."""
        self.ended_at = -math.inf
        """When the controller last ended a start: a list of starts read from before then is over."""
        self.loop: asyncio.AbstractEventLoop | None = None
        self.ending: asyncio.Event | None = None
        self.closing = False
        """`close` was called. The thread reads it after it made `ending`, and `close` looks for `ending` after it set
        this, so one of the two always sees the other, however early the thread is closed."""
        self.thread = threading.Thread(target=self._thread, name="ci-link", daemon=True)

    # -- in the main loop ------------------------------------------------------------------------------------------

    async def close(self) -> None:
        self.closing = True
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
        if self.closing:  # closed before there was an `ending` to set: the socket is never opened
            return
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
        if op == "start_end":
            self._end_lists()
        if op not in LATE or body.get("fresh") is True:  # who asks `fresh` wants the hub's answer of now
            return await self._find(op, body)
        key = _key(op, body)
        kept = self.unheard.pop(key, None)
        if kept is not None and self.clock() < kept[1]:
            again = kept[0].later(self.clock())
            again.until = kept[1]
            return again
        task = self.asking.get(key)
        if task is not None:
            found = await asyncio.shield(task)
            if _stands(op, found):
                return found.later(self.clock())
            task = self.asking.get(key)  # one that began after this question, by another who waited as well
        if task is None:
            task = self.asking[key] = asyncio.create_task(self._read(op, body))
            task.add_done_callback(functools.partial(self._asked, key))
        return await asyncio.shield(task)

    async def _read(self, op: str, body: Answer) -> Found:
        began = self.clock()
        return Found(await self._find(op, body), began)

    def _end_lists(self) -> None:
        """The controller ends a start: no later question gets a list whose read began before (module docstring)."""
        self.ended_at = self.clock()
        self.unheard = {key: kept for key, kept in self.unheard.items() if key[0] != "starts"}
        self.asking = {key: task for key, task in self.asking.items() if key[0] != "starts"}

    def _asked(self, key: tuple[str, str], task: asyncio.Task[Found]) -> None:
        if self.asking.get(key) is task:  # not when `_end_lists` left it and the question was asked anew
            del self.asking[key]
        if not task.cancelled():
            task.exception()  # taken here as well: everybody who asked may be gone

    def _told(self, op: str, body: Answer, answer: Answer, heard: bool) -> None:
        """An answer went to the one who asked, or that one had gone. They are told in the order they asked, so an
        answer the last of them heard is not kept."""
        if not isinstance(answer, Found):
            return
        now, key = self.clock(), _key(op, body)
        if op == "starts" and answer.began <= self.ended_at:
            return
        self.unheard = {other: kept for other, kept in self.unheard.items() if now < kept[1] and other != key}
        if not heard and _stands(op, answer):
            self.unheard[key] = (answer, now + LATE[op] if answer.until is None else answer.until)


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
