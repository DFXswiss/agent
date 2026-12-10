"""The per-reader object of a task, `task_reader` (ADR-906, Context "Per-reader figures"; work package WM-01).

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
"""

from __future__ import annotations

import threading
from collections.abc import Callable, Mapping, Sequence
from typing import Any
from uuid import UUID

import psycopg

from agent_hub.registry import ExtensionPoint, RegistryError, merge_mappings

Connection = psycopg.Connection[Any]
TASK_READER = ExtensionPoint("task_reader", "FIELDS")
TASK_ID = "task_id"
ReaderField = Callable[[Connection, UUID, Sequence[UUID]], Mapping[UUID, Any]]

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


def readers(connection: Connection, user: UUID, tasks: Sequence[UUID]) -> list[dict[str, Any]]:
    """The `task_reader` objects of `tasks` for the caller `user`, in their order; the caller of this function checked
    that `user` reads every one of them."""
    values = {name: field(connection, user, tasks) for name, field in registered().items()} if tasks else {}
    return [
        {TASK_ID: str(task), **{name: found[task] for name, found in values.items() if task in found}} for task in tasks
    ]
