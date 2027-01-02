"""The WebSocket streams of the hosted orchestrator's relay (05-runner.md section 17.2a, ADR-5546).

The orchestrator's tool has no network in its VM. A WebSocket it needs at the hub - the tunnel of a screen - is opened
by one journaled relay record (``hub.relay`` with ``upgrade``), and its messages then travel between the tool and the
runner through this store, in memory only: nothing of a stream is journaled, logged or written to a disk. A message
is ``{"b": <b64u>}`` (binary) or ``{"t": <text>}``; the guest never opens one.

A stream belongs to the pending call that opened it (its ID names it on every hop) and to the orchestrator's session:

* the tool's side (``orch.sock``, only the account ``agent-orch``): ``send`` and ``recv``;
* the runner's side (the control socket): ``down`` (the hub's messages) and ``up`` (the tool's messages, a long poll).

Each direction holds at most ``MAX_QUEUE`` messages; a sender waits up to its ``wait`` for room and a stream whose
reader does not keep up ends (``overflow``). A stream ends when either side says so (``closed``: the tool or the hub
closed it; ``unreachable``: the runner lost the hub), when the other side did not ask for ``IDLE_SECONDS``
(``abandoned`` for the tool, ``unreachable`` for the runner) and with the orchestrator (``ended``). An ended stream is
kept until both sides learned its end, at most ``IDLE_SECONDS``, then every call on it is ``not_found``.
"""

from __future__ import annotations

import threading
import time
from collections import deque
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from typing import Any

MAX_STREAMS = 2
"""Streams open at a time in one VM: one orchestrator works on one screen, and a second may overlap its end."""
MAX_QUEUE = 512
"""Messages waiting in one direction of one stream (a full picture of a screen is about 260 tunnel records)."""
MAX_BATCH = 64
"""Messages of one call: with ``MAX_MESSAGE_CHARS`` the body of a call stays below 6 MiB."""
MAX_MESSAGE_CHARS = 87382
"""The longest message: 64 KiB as base64url, the largest frame the hub's sockets take."""
IDLE_SECONDS = 60.0
WAIT_SECONDS = 25.0
"""The longest wait of one call, as the journal's long poll."""
ENDS = frozenset({"closed", "unreachable"})
"""The ends a side may name itself."""

Message = dict[str, str]


class StreamError(Exception):
    """A call on a stream that cannot be served: ``not_found``, ``request_invalid`` or ``busy``."""

    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.code = code


def valid(messages: object) -> bool:
    """Whether ``messages`` is a batch of this store: at most ``MAX_BATCH`` messages of the two forms."""
    if not isinstance(messages, list) or len(messages) > MAX_BATCH:
        return False
    return all(
        isinstance(item, dict)
        and len(item) == 1
        and next(iter(item)) in ("b", "t")
        and isinstance(next(iter(item.values())), str)
        and len(next(iter(item.values()))) <= MAX_MESSAGE_CHARS
        for item in messages
    )


@dataclass
class Stream:
    session_id: str
    seen_tool: float
    seen_runner: float
    down: deque[Message] = field(default_factory=deque)
    up: deque[Message] = field(default_factory=deque)
    end: str | None = None
    ended_at: float = 0.0
    told_tool: bool = False
    told_runner: bool = False


class Streams:
    """The streams of one control process (module docstring); every method is safe from any thread."""

    def __init__(self, monotonic: Callable[[], float] = time.monotonic) -> None:
        self.monotonic = monotonic
        self._cond = threading.Condition()
        self._streams: dict[str, Stream] = {}

    # -- life -------------------------------------------------------------------------------------------------

    def create(self, session_id: str, make: Callable[[], str]) -> str:
        """A new stream of ``session_id`` named by the ID ``make`` returns (the pending call, journaled inside this
        call, so the runner never meets a stream this store does not know); ``busy`` at ``MAX_STREAMS``."""
        with self._cond:
            self._sweep()
            if len(self._streams) >= MAX_STREAMS:
                raise StreamError("busy")
            stream_id = make()
            now = self.monotonic()
            self._streams[stream_id] = Stream(session_id, now, now)
            return stream_id

    def drop(self, stream_id: str) -> None:
        """Forget a stream that never opened (the hub or the runner refused it, or did not answer)."""
        with self._cond:
            self._streams.pop(stream_id, None)
            self._cond.notify_all()

    def end_all(self, reason: str = "ended") -> None:
        """End every stream: the orchestrator ended."""
        with self._cond:
            for stream in self._streams.values():
                self._end(stream, reason)

    def count(self) -> int:
        with self._cond:
            self._sweep()
            return len(self._streams)

    def _end(self, stream: Stream, reason: str) -> None:
        if stream.end is None:
            stream.end = reason
            stream.ended_at = self.monotonic()
        self._cond.notify_all()

    def _sweep(self) -> None:
        """(Under the lock.) End what a side abandoned and forget what ended long enough ago or is known to both."""
        now = self.monotonic()
        for stream_id, stream in list(self._streams.items()):
            if stream.end is None:
                if now - stream.seen_tool > IDLE_SECONDS:
                    self._end(stream, "abandoned")
                elif now - stream.seen_runner > IDLE_SECONDS:
                    self._end(stream, "unreachable")
            elif (stream.told_tool and stream.told_runner) or now - stream.ended_at > IDLE_SECONDS:
                del self._streams[stream_id]

    def _found(self, stream_id: str, side: str) -> Stream:
        """(Under the lock.) The stream, seen by ``side`` now; ``not_found`` for none."""
        self._sweep()
        stream = self._streams.get(stream_id)
        if stream is None:
            raise StreamError("not_found")
        now = self.monotonic()
        if side == "tool":
            stream.seen_tool = now
        else:
            stream.seen_runner = now
        return stream

    # -- the two directions -----------------------------------------------------------------------------------

    def _put(self, stream_id: str, side: str, messages: Sequence[Message], end: str | None, wait: float) -> None:
        if not valid(list(messages)) or (end is not None and end not in ENDS):
            raise StreamError("request_invalid")
        deadline = self.monotonic() + min(max(wait, 0.0), WAIT_SECONDS)
        with self._cond:
            while True:
                stream = self._found(stream_id, side)
                if stream.end is not None:
                    self._told(stream, side)
                    raise StreamError("not_found")
                queue = stream.up if side == "tool" else stream.down
                if len(queue) + len(messages) <= MAX_QUEUE:
                    break
                left = deadline - self.monotonic()
                if left <= 0:
                    self._end(stream, "overflow")
                    raise StreamError("not_found")
                self._cond.wait(left)
            queue.extend(messages)
            if end is not None:
                self._end(stream, end)
                self._told(stream, side)
            self._cond.notify_all()

    def _take(self, stream_id: str, side: str, wait: float) -> dict[str, Any]:
        deadline = self.monotonic() + min(max(wait, 0.0), WAIT_SECONDS)
        with self._cond:
            while True:
                stream = self._found(stream_id, side)
                queue = stream.down if side == "tool" else stream.up
                if queue or stream.end is not None:
                    break
                left = deadline - self.monotonic()
                if left <= 0:
                    return {"messages": [], "end": None}
                self._cond.wait(left)
            messages = [queue.popleft() for _ in range(min(len(queue), MAX_BATCH))]
            end = stream.end if not queue else None
            if end is not None:
                self._told(stream, side)
            self._cond.notify_all()
            return {"messages": messages, "end": end}

    def _told(self, stream: Stream, side: str) -> None:
        if side == "tool":
            stream.told_tool = True
        else:
            stream.told_runner = True

    def send(self, stream_id: str, messages: Sequence[Message], end: str | None = None) -> None:
        """The tool's messages for the hub, and its end of the stream (``closed``)."""
        self._put(stream_id, "tool", messages, end, WAIT_SECONDS)

    def recv(self, stream_id: str, wait: float) -> dict[str, Any]:
        """``{messages, end}`` for the tool: the hub's next messages, waiting up to ``wait`` seconds for the first;
        ``end`` names why the stream ended once its last message was taken, else None."""
        return self._take(stream_id, "tool", wait)

    def down(self, stream_id: str, messages: Sequence[Message], end: str | None = None) -> None:
        """The hub's messages for the tool, and the runner's end of the stream (``closed``, ``unreachable``)."""
        self._put(stream_id, "runner", messages, end, WAIT_SECONDS)

    def up(self, stream_id: str, wait: float) -> dict[str, Any]:
        """``{messages, end}`` for the runner: the tool's next messages, as ``recv``."""
        return self._take(stream_id, "runner", wait)
