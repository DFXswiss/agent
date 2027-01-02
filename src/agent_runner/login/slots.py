"""The browsers of the logins a device runs at the same time (05-runner.md section 11.3).

An automated login runs its program and a browser of its own, with a bound of memory for each (`login.container`) and
none for all of them: a person who logs in many subscriptions at once, or many records that are due together, used up
the memory of the machine. At most `AT_ONCE` automated logins of a device run now, whoever asked for them; the others
wait here, in the order they came, before they start anything. A login a person confirms in a browser of their own
needs no place, and an automated one that falls back to the person gives its place back first. A waiting request ends
with its own time like a running one (`requests.service`)."""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager
from weakref import WeakKeyDictionary

AT_ONCE = 3
"""The automated logins that run at the same time. Twelve at once were measured at about 7 GiB together, so three hold
about 2 GiB. With fewer places the last logins of such a group would run out of the 15 minutes of their request."""
_PLACES: WeakKeyDictionary[asyncio.AbstractEventLoop, asyncio.Semaphore] = WeakKeyDictionary()
"""The places per event loop; they go with it."""


@asynccontextmanager
async def place(waits: Callable[[], Awaitable[None]], *, needed: bool = True) -> AsyncIterator[None]:
    """Hold one of the places while the block runs; `waits` is called first when none is free. Without `needed` the
    login has no browser and takes none."""
    if not needed:
        yield
        return
    places = _PLACES.setdefault(asyncio.get_running_loop(), asyncio.Semaphore(AT_ONCE))
    if places.locked():
        await waits()
    async with places:
        yield
