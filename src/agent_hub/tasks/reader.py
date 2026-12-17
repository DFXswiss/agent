"""The per-reader object of a task, `task_reader` (ADR-906 section 11; work package WM-01).

The task row (`task_row`) is one object for every reader and is sent as a live frame to every browser that reads the
task, so it holds only what is the same for all of them. What depends on the caller stands in `task_reader`
`{task_id, …}`: it is answered only where the answer is the caller's own - as `reader` beside the row by
`GET /v1/tasks/{task}` and as `readers` beside the rows by `GET /v1/workgroups/{wg}/tasks` - and never in a frame. It
belongs to the feature `work_management` (`agent_hub.features`): while that is off the answers carry neither field.

The fields of the object are an extension point (ADR-027 section 4: files are added, lists are never edited): an area
registers `agent_hub/<area>/task_reader.py:FIELDS`, a mapping from the field's name to a function
`field(connection, user, tasks)` that answers, for the caller `user` and the task IDs of one answer, the value per
task - computed over what this caller reads, in one statement for the whole page. A task the function leaves out has
no such field. This package registers none: the object is `{task_id}` until the packages of the data add theirs.

**The reader's day** (ADR-906 section 12, invariant 15; work package WM-09). A field may depend on the reader's day -
`overdue` of the dates (`agent_hub.dates.task_reader`). The reader's request options belong to this mechanism, not to
a route: they are one object, `Reading` - the time zone the request names in the query parameter `tz` (`UTC` or a
region's zone, `agent_hub.tasks.days.zone_of`; an unknown name is `400 request_invalid` at `/tz`; UTC without it) and
the hub's time of the request -, a required argument of `readers`, through which alone a route answers `reader` or
`readers`. So every such route takes `tz`, whichever package built it: it declares `PARAMETERS` among its query
parameters of the feature (`HubRouter`, `query_features`) and reads them with `reading`. A field function asks
`current()` for the options of the answer it computes (the day of the reader is `Reading.day`); the signature of a
field stays `field(connection, user, tasks)`.
"""

from __future__ import annotations

import threading
from collections.abc import Callable, Iterator, Mapping, Sequence
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass
from datetime import date, datetime, tzinfo
from typing import Any
from uuid import UUID

import psycopg

from agent_hub.features import WORK_MANAGEMENT
from agent_hub.registry import ExtensionPoint, RegistryError, merge_mappings
from agent_hub.tasks import days

Connection = psycopg.Connection[Any]
TASK_READER = ExtensionPoint("task_reader", "FIELDS")
TASK_ID = "task_id"
ReaderField = Callable[[Connection, UUID, Sequence[UUID]], Mapping[UUID, Any]]
TZ = "tz"
PARAMETERS = {TZ: WORK_MANAGEMENT}
"""The query parameters of the reader mechanism, with their feature: every route that answers `reader` or `readers`
declares them among its `query_features` (`agent_hub.http.routing.HubRouter`), so while the feature is off the
parameter is none of the route's and is refused like any name the route does not have."""


@dataclass(frozen=True)
class Reading:
    """The reader's request options of one answer (module docstring): the time zone the request names and the hub's
    time of the request."""

    zone: tzinfo
    now: datetime

    @property
    def day(self) -> date:
        """The reader's day: the calendar day of `now` in the reader's time zone."""
        return self.now.astimezone(self.zone).date()


def reading(tz: str | None, now: datetime) -> Reading:
    """The options of a request from its parameter `tz` (`400 request_invalid` at `/tz` for a name the hub does not
    take; UTC without one) at the hub's time `now`."""
    return Reading(days.zone_of(tz), now)


_current: ContextVar[Reading | None] = ContextVar("task_reader_reading", default=None)


def current() -> Reading:
    """The options of the answer `readers` computes now. A field is computed only inside `readers`, which names them;
    asked outside it this is a `RuntimeError`, never a guessed day."""
    found = _current.get()
    if found is None:
        raise RuntimeError("the reader's options exist only while readers() computes an answer")
    return found


@contextmanager
def _reading(options: Reading) -> Iterator[None]:
    token = _current.set(options)
    try:
        yield
    finally:
        _current.reset(token)


_lock = threading.Lock()
_state: dict[str, dict[str, ReaderField]] = {}


def configure(found: Mapping[str, ReaderField] | None = None) -> dict[str, ReaderField]:
    """Set the fields (None discovers `<area>/task_reader.py:FIELDS`, areas in sorted order) and return them."""
    known = dict(merge_mappings(TASK_READER) if found is None else found)
    if TASK_ID in known or not all(isinstance(name, str) and callable(field) for name, field in known.items()):
        raise RegistryError("task_reader.py FIELDS must map field names other than task_id to functions")
    with _lock:
        _state["fields"] = known
    return known


def registered() -> dict[str, ReaderField]:
    """The registered fields by name. The app discovers them when it is built (`agent_hub.app.create_app`), so no
    request imports a module on the event loop; code that runs without an app discovers them on first use."""
    found = _state.get("fields")
    return found if found is not None else configure()


def readers(connection: Connection, user: UUID, tasks: Sequence[UUID], options: Reading) -> list[dict[str, Any]]:
    """The `task_reader` objects of `tasks` for the caller `user` with the request's options (`Reading`), in their
    order; the caller of this function checked that `user` reads every one of them."""
    with _reading(options):
        values = {name: field(connection, user, tasks) for name, field in registered().items()} if tasks else {}
    return [
        {TASK_ID: str(task), **{name: found[task] for name, found in values.items() if task in found}} for task in tasks
    ]
