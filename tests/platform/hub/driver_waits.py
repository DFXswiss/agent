"""How often psycopg waits for a connection: each time it asks the system whether the connection is ready, it gives up
the interpreter and has to get it back from the other threads of the process (`TimedConnection._sending`). How often it
waits for one answer depends on the pieces in which the answer arrives (`counted`); how often a request turns to the
server does not (`round_trips`)."""

from __future__ import annotations

import threading
from collections.abc import Generator, Iterator
from contextlib import contextmanager
from typing import Any
from unittest import mock

from psycopg import waiting

from agent_hub.http import timing


@contextmanager
def counted() -> Iterator[list[Any]]:
    """What the test's own thread waited for, one entry per wait; an entry says what it waited for."""
    found: list[Any] = []
    own = threading.get_ident()
    real: Any = waiting.wait

    def noting(gen: Generator[Any, Any, Any]) -> Generator[Any, Any, Any]:
        try:
            asked = next(gen)
            while True:
                found.append(asked)
                while not (ready := (yield asked)):  # the interval of psycopg's wait passed: still the same wait
                    continue
                asked = gen.send(ready)
        except StopIteration as end:
            return end.value

    def wait(gen: Any, *args: Any, **options: Any) -> Any:
        return real(noting(gen) if threading.get_ident() == own else gen, *args, **options)

    with mock.patch.object(waiting, "wait", wait):
        yield found


@contextmanager
def round_trips() -> Iterator[list[str]]:
    """How often the test's own thread turned to the server on the hub's connections, one entry each: a statement or a
    command outside a pipeline, or a whole pipeline, which begins while none is on. The same on every machine."""
    found: list[str] = []
    own = threading.get_ident()
    real: Any = timing.TimedConnection.wait

    def wait(self: Any, gen: Any, *args: Any, **options: Any) -> Any:
        if threading.get_ident() == own and not self.pipeline_on():
            found.append(gen.__name__)
        return real(self, gen, *args, **options)

    with mock.patch.object(timing.TimedConnection, "wait", wait):
        yield found
