"""What the device sockets hand on so that no frame of a device waits for another one's database work
(`agent_hub.stream.service`).

A VM placed on another device gets its connection only when the hub admitted both ends of its stream, one after the
other. Each admission waited for a thread of the device calls and held up every later frame and heartbeat of its socket
meanwhile, so under load the two waits added up.

- `Backlog`: the work of one socket. What belongs to one key runs in its order, everything else side by side.
- `Asked`: questions of all sockets, answered together by one worker thread at a time (the admissions).
- `Rows`: audit rows of all sockets, written together and in their order by one task. No frame waits for the audit lock,
  and no row is dropped while the process runs.

`Asked` and `Rows` run as tasks of the process (`agent_hub.http.timing.owned_context`), so their threads and connections
are those of the general lane, at most one of each at a time. Everything here belongs to the event loop.
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Awaitable, Callable, Hashable, Sequence

from psycopg import OperationalError

from agent_hub.audit.chain import AuditRow
from agent_hub.http import timing
from agent_hub.jobs.turns import PLACES_MS, REFUSED, WAITS_MS, in_line

LOG = logging.getLogger("agent_hub.stream")
WORK_PER_SOCKET = 128
"""The most frames of one socket that are handled or wait: above the ends one device may hold
(`agent_hub.runplace.stream`), which it renews at once after a reconnect. Beyond it the socket is read no further."""
TOGETHER = 100
"""The most questions one thread answers, and the most rows one transaction writes, before the next ones get a turn."""
ROWS_WAITING = 10_000
"""The audit rows that wait before the sockets whose frames wrote them are read no further."""
HELD_SECONDS = 0.1
"""The pause before the rows are tried again while another transaction holds the audit lock."""
RETRY_SECONDS = 1.0
"""The pause after a failure of the database."""


class Backlog:
    """The work of one device socket: in order for one key, side by side for different ones. The first failure goes to
    `failed`, ends `broken`, and nothing that still waits is begun after it, but for the work of the key `kept`. What
    fails after it is named in the log alone."""

    def __init__(self, failed: Callable[[BaseException], None], *, kept: Hashable = None) -> None:
        self._failed = failed
        self._kept = kept
        self._last: dict[Hashable, asyncio.Task[None]] = {}
        self._tasks: dict[asyncio.Task[None], Hashable] = {}
        self.broken: asyncio.Future[None] = asyncio.get_running_loop().create_future()

    def waits(self, key: Hashable) -> bool:
        """Whether work of `key` runs or waits."""
        return key in self._last

    async def settled(self, key: Hashable) -> None:
        """Return once no work of `key` runs or waits."""
        while (last := self._last.get(key)) is not None:
            await asyncio.wait({last})

    async def add(self, key: Hashable, work: Callable[[], Awaitable[None]]) -> None:
        """Begin `work` after everything of `key` before it, then wait while more than `WORK_PER_SOCKET` pieces are
        open: a caller cancelled in that wait has handed its work over already."""
        task = asyncio.create_task(self._run(key, self._last.get(key), work))
        self._last[key] = task
        self._tasks[task] = key
        task.add_done_callback(lambda done: self._ended(key, done))
        while len(self._tasks) > WORK_PER_SOCKET:
            await asyncio.wait(self._tasks, return_when=asyncio.FIRST_COMPLETED)

    async def drained(self, *, without: Hashable = None) -> None:
        """Return once everything handed over has ended, but for the work of the key `without`, which goes on."""
        while open_work := [task for task, key in self._tasks.items() if without is None or key != without]:
            await asyncio.wait(open_work)

    async def _run(self, key: Hashable, before: asyncio.Task[None] | None, work: Callable[[], Awaitable[None]]) -> None:
        if before is not None:
            await asyncio.wait({before})
        if not self.broken.done() or (self._kept is not None and key == self._kept):
            await work()

    def _ended(self, key: Hashable, task: asyncio.Task[None]) -> None:
        self._tasks.pop(task, None)
        if self._last.get(key) is task:
            del self._last[key]
        error = None if task.cancelled() else task.exception()
        if error is None:
            return
        if self.broken.done():
            LOG.warning("work of a device socket (%s) failed after its first failure", key, exc_info=error)
            return
        self.broken.set_result(None)
        self._failed(error)


class Asked[Q, A]:
    """Questions answered together: `answer` gets all that wait, at most `TOGETHER`, in one worker thread and returns
    their answers in the same order. What arrives meanwhile waits for the next round, so a question waits for the round
    that runs, its own, and one more for each `TOGETHER` questions before it. After a round that fails each of its
    questions is asked alone and gets its own answer or error. Only when the database refuses two of them in succession
    is it taken to be away, and the rest gets that error unasked."""

    def __init__(self, owner: str, answer: Callable[[Sequence[Q]], Sequence[A]]) -> None:
        self._owner = owner
        self._answer = answer
        self._waiting: list[tuple[Q, asyncio.Future[A]]] = []
        self._task: asyncio.Task[None] | None = None

    async def ask(self, question: Q) -> A:
        future: asyncio.Future[A] = asyncio.get_running_loop().create_future()
        self._waiting.append((question, future))
        if self._task is None:
            self._task = asyncio.create_task(self._run(), context=timing.owned_context("task", self._owner))
        return await future

    async def _run(self) -> None:
        try:
            while self._waiting:
                asked, self._waiting = self._waiting[:TOGETHER], self._waiting[TOGETHER:]
                await self._round(asked)
        finally:
            self._task = None

    async def _round(self, asked: list[tuple[Q, asyncio.Future[A]]]) -> None:
        questions = [question for question, _ in asked]
        try:
            answers = await asyncio.to_thread(self._answer, questions)
        except Exception:
            LOG.warning("%d questions of %s are asked again, each alone", len(questions), self._owner, exc_info=True)
            await self._each(asked)
            return
        for (_, future), answer in zip(asked, answers, strict=True):
            if not future.done():  # its asker may be gone
                future.set_result(answer)

    async def _each(self, asked: list[tuple[Q, asyncio.Future[A]]]) -> None:
        refused = 0
        away: OperationalError | None = None
        for question, future in asked:
            if future.done():
                continue
            if away is not None:
                future.set_exception(away)
                continue
            try:
                [answer] = await asyncio.to_thread(self._answer, [question])
            except Exception as error:
                refused = refused + 1 if isinstance(error, OperationalError) else 0
                if isinstance(error, OperationalError) and refused > 1:
                    away = error
                if not future.done():
                    future.set_exception(error)
            else:
                refused = 0
                if not future.done():
                    future.set_result(answer)


class Rows:
    """Audit rows written by one task: `write` gets all that wait, at most `TOGETHER`, in one worker thread and one
    transaction. A failure keeps them for the next try, in their order. `write` bounds its wait for the audit lock by
    the milliseconds it gets (`agent_hub.jobs.turns.bound`), so the connection is free for others between two tries;
    each refusal lengthens the next wait (`WAITS_MS`), because a short one rarely gets its turn while other writers
    queue for the lock without a gap. No try waits longer than a statement may take: after several refusals it waits for
    a place in the line of those writers first (`PLACES_MS`). While the queue is longer than the longest wait the rows
    go on waiting; they are not lost. A connection that breaks during the commit leaves open whether it was made, and its rows
    are then written again."""

    def __init__(self, owner: str, write: Callable[[Sequence[AuditRow], int], None]) -> None:
        self._owner = owner
        self._write = write
        self._rows: list[AuditRow] = []
        self._written = asyncio.Event()
        self._task: asyncio.Task[None] | None = None

    def add(self, row: AuditRow) -> None:
        """Hand over a checked row (`agent_hub.audit.chain.prepare`). It never waits, so no row is lost with a caller
        that is cancelled; who can wait does it afterwards (`room`)."""
        self._rows.append(row)
        if self._task is None:
            self._task = asyncio.create_task(self._run(), context=timing.owned_context("task", self._owner))

    async def room(self) -> None:
        """Return once fewer than `ROWS_WAITING` rows wait."""
        while len(self._rows) >= ROWS_WAITING:
            self._written.clear()
            await self._written.wait()

    async def flushed(self, seconds: float) -> None:
        """Return once every row is written, at the latest after `seconds` (the hub shuts down): what is left then is
        named in the log."""
        if self._task is not None:
            await asyncio.wait({self._task}, timeout=seconds)
        for row in self._rows:
            LOG.error("audit row not written: %s of %s at %s", row.action, row.target_id, row.at.isoformat())

    def _try(self, rows: Sequence[AuditRow], refused: int) -> None:
        with in_line(PLACES_MS[min(refused, len(PLACES_MS) - 1)]):
            self._write(rows, WAITS_MS[min(refused, len(WAITS_MS) - 1)])

    async def _run(self) -> None:
        refused = 0
        try:
            while self._rows:
                rows = self._rows[:TOGETHER]
                try:
                    await asyncio.to_thread(self._try, rows, refused)
                    refused = 0
                except REFUSED:
                    refused += 1
                    await asyncio.sleep(HELD_SECONDS)
                    continue
                except Exception:
                    LOG.error("%d audit rows of streams could not be written yet", len(self._rows), exc_info=True)
                    await asyncio.sleep(RETRY_SECONDS)
                    continue
                del self._rows[: len(rows)]
                self._written.set()
        finally:
            self._task = None
