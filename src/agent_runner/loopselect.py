"""The selector of the daemon's event loop: a wait for a socket never formats that socket.

asyncio asks its selector for the key of a file object before every `add_reader` and `add_writer`. For one that is not
registered - every new wait - Python 3.12 answers with a `KeyError` whose message holds `repr(fileobj)`. A number costs
nothing to format; a socket object asks the system for both of its addresses (`getsockname`, `getpeername`). anyio, and
so every call of `httpx` to a guest's control socket, hands asyncio the socket object. On 2026-12-26 a runner with 128
sessions spent 4.7 % of its event loop's time in `socket.__repr__`.

`QuietSelector` looks such a file object up by its descriptor, so the message holds a number. A socket that is closed
already has no descriptor any more; it is handed on as it is, because the selector then finds its key by the object.
"""

from __future__ import annotations

import asyncio
import selectors
from collections.abc import Coroutine, Iterator, Mapping
from typing import Any


def descriptor(item: Any) -> Any:
    """The open descriptor of a file object; a number and a closed socket stay as they are."""
    if isinstance(item, int):
        return item
    number = item.fileno()
    return number if number >= 0 else item


class _ByDescriptor(Mapping[Any, selectors.SelectorKey]):
    """The selector's own mapping, read by descriptor."""

    def __init__(self, inner: Mapping[Any, selectors.SelectorKey]) -> None:
        self.inner = inner

    def __getitem__(self, item: Any) -> selectors.SelectorKey:
        return self.inner[descriptor(item)]

    def __len__(self) -> int:
        return len(self.inner)

    def __iter__(self) -> Iterator[Any]:
        return iter(self.inner)


class QuietSelector(selectors.DefaultSelector):
    """The platform's selector (kqueue, epoll) whose lookups never format a socket (module docstring)."""

    def get_key(self, fileobj: Any) -> selectors.SelectorKey:
        return super().get_key(descriptor(fileobj))

    def get_map(self) -> Mapping[Any, selectors.SelectorKey]:
        inner = super().get_map()
        # None once the selector is closed: asyncio and `get_key` read that as closed
        return inner if inner is None else _ByDescriptor(inner)


def new_loop() -> asyncio.AbstractEventLoop:
    """The event loop of the daemon (`run`)."""
    return asyncio.SelectorEventLoop(QuietSelector())


def run(daemon: Coroutine[Any, Any, int]) -> int:
    """`asyncio.run` in the daemon's event loop: it takes a loop factory only since Python 3.12, `asyncio.Runner`
    since 3.11."""
    with asyncio.Runner(loop_factory=new_loop) as runner:
        return runner.run(daemon)
