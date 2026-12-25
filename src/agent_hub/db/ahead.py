"""The reads of a snapshot sent ahead in one pipeline (ADR-1191, V1 of the hub call inventory).

`GET /v1/device/state` asks about 60 small questions, one after the other. The database answers each in less than a tenth
of a millisecond; the hub waits for each answer, and after it for the interpreter another thread holds. So the time of the
request follows its round trips. Most of the questions are those the device's request before asked, with the same values.

`reading(connection, key, now)` gives the readers a connection that sends the questions kept under `key` together, in one
pipeline, before the first read. A reader that then asks one of them - the same text with the same values - gets that
answer; every other question goes to the database as before. Nothing but questions is kept between two requests: every
answer is read in the request's own transaction. That transaction is a repeatable-read one, so an answer read a moment
earlier in it is the answer the reader would get now; a question no reader asks any more costs its execution once and is
forgotten.

- Only a statement that starts with `SELECT` or `WITH` and names no lock is kept (`_reads`). Any other statement of the
  request may change what the transaction itself sees: from it on no answer sent ahead is given (`execute`).
- A value that is a whole number of seconds away from `now` is kept as that distance (`_Clock`): the clock of the next
  request is another one. A wrong guess is only a question more, because the reader compares the values.
"""

from __future__ import annotations

import re
import threading
from collections import OrderedDict
from collections.abc import Hashable, Iterator, Mapping, Sequence
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any, cast

import psycopg

Connection = psycopg.Connection[Any]
KEYS = 256
"""How many keys (devices) keep their questions; the one not asked for longest is forgotten first."""
QUESTIONS = 128
"""The most questions kept under one key."""
_READ = re.compile(r"\s*(SELECT|WITH)\b", re.IGNORECASE)
_NO_READ = re.compile(
    r"\b(FOR\s+(UPDATE|SHARE|NO\s+KEY|KEY\s+SHARE)|INSERT|UPDATE|DELETE|MERGE|nextval|set_config|pg_\w*lock\w*)\b", re.I
)


@dataclass(frozen=True)
class _Clock:
    """A value kept as its distance to the clock of the request."""

    distance: timedelta


@dataclass(frozen=True)
class _Question:
    query: str
    params: Any


_lock = threading.Lock()
_kept: OrderedDict[Hashable, tuple[_Question, ...]] = OrderedDict()


def _reads(query: object) -> bool:
    return isinstance(query, str) and _READ.match(query) is not None and _NO_READ.search(query) is None


def _map(params: Any, change: Any) -> Any:
    if isinstance(params, Mapping):
        return {name: change(value) for name, value in params.items()}
    if isinstance(params, Sequence) and not isinstance(params, str | bytes):
        return tuple(change(value) for value in params)
    return params


def _kept_value(now: datetime) -> Any:
    def change(value: Any) -> Any:
        if isinstance(value, datetime) and value.tzinfo is not None and not (value - now).microseconds:
            return _Clock(value - now)
        return list(value) if isinstance(value, list) else value  # a reader may go on with its own list

    return change


def _value(now: datetime) -> Any:
    return lambda value: now + value.distance if isinstance(value, _Clock) else value


class _Ahead:
    """The connection of the readers: `execute` answers a question sent ahead, everything else is the connection's."""

    def __init__(self, connection: Connection, now: datetime, kept: tuple[_Question, ...]) -> None:
        self._connection, self._now = connection, now
        self.asked: list[_Question] = []
        self._answers: dict[str, list[tuple[Any, psycopg.Cursor[Any]]]] = {}
        if len(kept) > 1:
            with connection.pipeline():
                for question in kept:
                    params = _map(question.params, _value(now))
                    self._answers.setdefault(question.query, []).append(
                        (params, connection.execute(question.query, params))
                    )

    def __getattr__(self, name: str) -> Any:
        return getattr(self._connection, name)

    def execute(self, query: Any, params: Any = None, **options: Any) -> psycopg.Cursor[Any]:
        if not _reads(query):
            self._answers.clear()
            return self._connection.execute(query, params, **options)
        if options.get("binary") or options.get("prepare") is not None:
            return self._connection.execute(query, params, **options)
        self.asked.append(_Question(query, _map(params, _kept_value(self._now))))
        wanted = _map(params, lambda value: value)
        found = self._answers.get(query, [])
        for index, (values, cursor) in enumerate(found):
            if values == wanted:
                del found[index]  # its rows are read once; the same question again goes to the database
                return cursor
        return self._connection.execute(query, params, **options)


@contextmanager
def reading(connection: Connection, key: Hashable, now: datetime) -> Iterator[Connection]:
    """The connection for the readers of `key` in this repeatable-read transaction (module docstring). What they asked is
    kept for the next request when the block ends without an error: a question that failed is never asked ahead twice."""
    with _lock:
        kept = _kept.pop(key, ())
    ahead = _Ahead(connection, now, kept)
    yield cast(Connection, ahead)
    with _lock:
        _kept[key] = tuple(ahead.asked[:QUESTIONS])
        _kept.move_to_end(key)
        while len(_kept) > KEYS:
            _kept.popitem(last=False)
