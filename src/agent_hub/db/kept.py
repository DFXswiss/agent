"""Reads kept for one snapshot or one registration (ADR-1191, V1 and V33 of the hub call inventory).

`GET /v1/device/state` asks some thirty areas in one repeatable-read transaction. Several of them need the same rows -
the head of the platform log, the central executors, the users the device is eligible for, the device's live sessions -
and each read them again. Inside `snapshot(connection)` the read of such rows runs once (`once`) and its result serves
every later reader; outside such a block `once` always reads, so no other route is touched.

A result may be kept only for rows the transaction itself does not write: a repeatable-read transaction sees no other
transaction's change, so a second read would give the same rows. A reader must not change what `once` returned.

The registration of a `subagent.request` (`agent_hub.operations.register`) is no repeatable-read transaction, and it
asked for the same rows again as well: the task's pin and model, the profiles, the scheduler's candidates of a reviewer
that falls back. It keeps them apart (`registration`, `once_registered`), because a reader of `once` may read rows the
registration writes (the head of the platform log). There a result may be kept only for rows the registration does not
write and that it need not read again after a lock: the first read decides the whole registration, so two of its checks
never decide on two states of a row. What a placement must see as it is under the placement lock - occupancy,
reservations, bookings (`agent_hub.scheduler.load.refreshed`, `agent_hub.operations.placement.with_room`) - is never
kept.

**Lists without rows** (`foresee`, `rows`). Most of the lists of a device's state are empty most of the time, and each
was asked with a round trip of its own. Eight devices that asked at once spent most of their time in these round trips:
each one wakes a backend and then a thread of the hub, which is dear when the two run on different cores. `foresee`
counts the rows of many lists in one statement, and `rows` then answers a list without rows with no statement of its
own. Both take the same `Read`, a query with its values, and a list counts as empty only for exactly that query and
those values, inside the same snapshot: so `rows` gives what the query itself would give, and a read nobody foresaw is
simply sent. The rule above holds here as well: only rows the transaction does not write before it reads them.

**Reads sent ahead** (`foresee` with `ahead`). Reads that usually have rows go out beside that count in one pipeline, as
those of `agent_hub.tasks.completion.report`: the request waits once for all of them, and `rows` gives each its rows.
The lists that do have rows follow in a second pipeline, so a device with work waits once for all of these as well.

**Reads in rounds** (`Asking`, `rounds`). Some answers need several reads one after another, because the values of a
later one come from the rows of an earlier one. Such a reader is a generator: it yields the reads it needs next, gets
their rows and returns its answer. `rounds` runs many of them side by side and sends the reads of one round of all of
them in one pipeline, so together they wait as often as the longest of them alone. `alone` runs a single one.
"""

from __future__ import annotations

import functools
import re
from collections.abc import Callable, Generator, Hashable, Iterator, Mapping, Sequence
from contextlib import AbstractContextManager, contextmanager, nullcontext
from contextvars import ContextVar
from typing import Any, NamedTuple, cast

_Kept = ContextVar[tuple[object, dict[Hashable, Any]] | None]
_KEPT: _Kept = ContextVar("agent_hub_db_kept", default=None)
_REGISTERED: _Kept = ContextVar("agent_hub_db_registered", default=None)


@contextmanager
def _block(kept: _Kept, connection: object) -> Iterator[None]:
    token = kept.set((connection, {}))
    try:
        yield
    finally:
        kept.reset(token)


def snapshot(connection: object) -> AbstractContextManager[None]:
    """Keep the reads of `once` on `connection` until the block ends; only around a repeatable-read transaction."""
    return _block(_KEPT, connection)


def registration(connection: object) -> AbstractContextManager[None]:
    """Keep the reads of `once_registered` on `connection` until the block ends: around the registration of one
    `subagent.request` (module docstring)."""
    return _block(_REGISTERED, connection)


def once[T](connection: object, key: Hashable, read: Callable[[], T]) -> T:
    """`read()`, run once per `key` inside the `snapshot` of this connection and every time outside of one. A read that
    fails keeps nothing."""
    return _once(_KEPT, connection, key, read)


def once_registered[T](connection: object, key: Hashable, read: Callable[[], T]) -> T:
    """`once` for the `registration` of this connection: `read()` once per `key` inside it, every time outside."""
    return _once(_REGISTERED, connection, key, read)


def _once[T](kept: _Kept, connection: object, key: Hashable, read: Callable[[], T]) -> T:
    found = kept.get()
    if found is None or found[0] is not connection:
        return read()
    values = found[1]
    if key not in values:
        values[key] = read()
    return cast(T, values[key])


class Read(NamedTuple):
    """A list the snapshot may read: its query and the query's values, by position or by name."""

    query: str
    params: Sequence[Any] | Mapping[str, Any]


type Asking[T] = Generator[Sequence[Read], Sequence[list[Any]], T]
"""A reader in rounds (module docstring): yields the reads of its next round, gets the rows of each, returns its
answer. No read of a round may depend on another one of the same round."""

_EMPTY = "agent_hub.db.kept.empty"
"""The first part of the key under which the values of a query whose list has no rows are kept."""
_ROWS = "agent_hub.db.kept.rows"
"""The first part of the key under which the rows of a read sent ahead are kept."""
_ALL: ContextVar[bool] = ContextVar("agent_hub_db_kept_all", default=False)
_PLACE = re.compile(r"%(?:\((\w+)\))?([sbt%])")
"""A placeholder of psycopg: by position, by name, or the escaped `%%`."""


@contextmanager
def every_list() -> Iterator[None]:
    """Inside the block `rows` sends every query, also one whose list has no rows: for a read whose purpose is that its
    statements run (`agent_hub.device.rehearsal`)."""
    token = _ALL.set(True)
    try:
        yield
    finally:
        _ALL.reset(token)


def every_list_runs() -> bool:
    """Inside a block of `every_list`: the statements run for their plans, in a transaction that may write nothing."""
    return _ALL.get()


@functools.lru_cache(maxsize=256)
def _counting(queries: tuple[str, ...]) -> tuple[str, tuple[tuple[tuple[str, int | str], ...], ...]]:
    """The one statement that counts the rows of each of `queries`, and per query the names its values get in it. The
    count reads a query as the query itself is read (`EXISTS` would let the planner bet on an early first row, and a
    list without rows never has one)."""
    parts, names = [], []
    for number, query in enumerate(queries):
        given: dict[str, int | str] = {}

        def named(found: re.Match[str], number: int = number, given: dict[str, int | str] = given) -> str:
            name, form = found.groups()
            if form == "%":
                return "%%"
            key = f"r{number}_{len(given) if name is None else name}"
            given[key] = len(given) if name is None else name
            return f"%({key}){form}"

        parts.append(f"(SELECT count(*) FROM ({_PLACE.sub(named, query)}) r{number})")
        names.append(tuple(given.items()))
    return "SELECT " + ", ".join(parts), tuple(names)


def foresee(connection: Any, lists: Sequence[Read], ahead: Sequence[Read] = ()) -> None:
    """Count the rows of `lists` in one statement and keep, for the snapshot, which of them have none; send the reads
    `ahead` beside it in one pipeline and keep their rows, and then those of `lists` that have rows in another one
    (`rows` answers all of them). No read may depend on another. Without a read, or outside a `snapshot` of this
    connection, it does nothing."""
    found = _KEPT.get()
    if not (lists or ahead) or found is None or found[0] is not connection:
        return
    query, names = _counting(tuple(read.query for read in lists))
    values = {
        key: cast(Any, read.params)[place] for read, given in zip(lists, names, strict=True) for key, place in given
    }
    counting = [Read(query, values)] if lists else []
    answers = _together(connection, [*counting, *ahead])
    counts, sent = (answers[0][0], answers[1:]) if lists else ((), answers)
    full = []
    for read, count in zip(lists, counts, strict=True):
        if count:
            full.append(read)
        else:
            found[1].setdefault((_EMPTY, read.query), []).append(read.params)
    for read, kept_rows in zip([*ahead, *full], [*sent, *_together(connection, full)], strict=True):
        found[1].setdefault((_ROWS, read.query), []).append((read.params, kept_rows))


def _together(connection: Any, reads: Sequence[Read]) -> list[list[Any]]:
    """The rows of each of `reads`, sent in one pipeline; a single one goes without, which would only add a wait."""
    with connection.pipeline() if len(reads) > 1 else nullcontext():
        cursors = [connection.execute(read.query, read.params) for read in reads]
    return [cursor.fetchall() for cursor in cursors]


def rounds(connection: Any, asking: Sequence[Asking[Any]], ahead: Sequence[Read] = ()) -> list[Any]:
    """The answers of `asking`, in their order, the reads of one round of all of them in one pipeline (module
    docstring). Inside a `snapshot` of this connection the reads `ahead` go out with the first round, and `rows`
    answers them; outside of one nobody could keep their rows, so they are left to `rows`."""
    found = _KEPT.get()
    first = list(ahead) if found is not None and found[0] is connection else []
    answers: list[Any] = [None] * len(asking)
    waiting: dict[int, Sequence[Read]] = {}

    def go_on(number: int, given: Sequence[list[Any]] | None) -> None:
        try:
            # None starts a generator; the type of `send` knows only what a started one gets
            waiting[number] = asking[number].send(cast(Any, given))
        except StopIteration as end:
            waiting.pop(number, None)
            answers[number] = end.value

    for number in range(len(asking)):
        go_on(number, None)
    while waiting or first:
        sent = list(waiting.items())
        answered = iter(_together(connection, [*first, *(read for _number, reads in sent for read in reads)]))
        for read in first:
            cast(Any, found)[1].setdefault((_ROWS, read.query), []).append((read.params, next(answered)))
        first = []
        for number, reads in sent:
            go_on(number, [next(answered) for _read in reads])
    return answers


def alone[T](connection: Any, asking: Asking[T]) -> T:
    """The answer of one reader in rounds (`rounds`)."""
    return cast(T, rounds(connection, [asking])[0])


def rows(connection: Any, read: Read) -> list[Any]:
    """The rows of `read`: those `foresee` read, or none where it counted none, for the same query and values in
    this snapshot and without a statement; else those the query gives."""
    found = _KEPT.get()
    if found is not None and found[0] is connection:
        for params, kept_rows in found[1].get((_ROWS, read.query), ()):
            if params == read.params:
                return list(kept_rows)
        if not _ALL.get() and read.params in found[1].get((_EMPTY, read.query), ()):
            return []
    return cast(list[Any], connection.execute(read.query, read.params).fetchall())
