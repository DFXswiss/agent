"""The condition catalog of workflow transitions (ADR-906 section 1; work package WM-02).

A transition may carry conditions: codes of a closed catalog that the hub judges over IDs, codes and numbers of the
task, in the transaction that changes the status. No client judges one.

The catalog is an extension point (ADR-027 section 4: files are added, lists are never edited): an area registers
`agent_hub/<area>/transition_conditions.py:CONDITIONS`, a mapping from the condition's code to a `Condition`. The
package whose data a condition needs adds it (work-management-work-packages.md section 4): this package registers the
two over its own and the base's data (`agent_hub.workflows.transition_conditions`). No condition looks at the tasks
that block a task (ADR-906 section 1, open decision D-906-9).

A `Condition` names its check - `holds(connection, task, after)`, where `after` holds every registered field of the
task (`agent_hub.tasks.fields`) with the value it has once the request is applied, so a field given with the move
counts - and `field`, the field of `PUT /v1/tasks/{task}/fields` whose value in the same request can satisfy it
(None: nothing of the request can). `GET /v1/tasks/{task}/transitions` answers both, so a client offers the field and
judges nothing.
"""

from __future__ import annotations

import re
import threading
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from typing import Any

import psycopg

from agent_hub.registry import ExtensionPoint, RegistryError, merge_mappings
from agent_hub.sessions.taskstate import TaskRow

Connection = psycopg.Connection[Any]
TRANSITION_CONDITIONS = ExtensionPoint("transition_conditions", "CONDITIONS")
CODE_RE = re.compile(r"[a-z][a-z0-9_]{0,62}")
MAX_CONDITIONS = 8
"""The most conditions one transition carries."""


@dataclass(frozen=True)
class Condition:
    """One condition of the catalog (module docstring)."""

    holds: Callable[[Connection, TaskRow, Mapping[str, Any]], bool]
    """Whether the task, as it is once the request is applied, meets the condition."""
    field: str | None = None
    """The field of the fields route whose value in the same request can satisfy the condition."""


_lock = threading.Lock()
_state: dict[str, dict[str, Condition]] = {}


def configure(found: Mapping[str, Condition] | None = None) -> dict[str, Condition]:
    """Set the catalog (None discovers `<area>/transition_conditions.py:CONDITIONS`) and return it."""
    known = dict(merge_mappings(TRANSITION_CONDITIONS) if found is None else found)
    for code, entry in known.items():
        if not isinstance(code, str) or CODE_RE.fullmatch(code) is None or not isinstance(entry, Condition):
            raise RegistryError("transition_conditions.py CONDITIONS must map condition codes to Condition entries")
    with _lock:
        _state["conditions"] = known
    return known


def registered() -> dict[str, Condition]:
    """The catalog by code. The app discovers it when it is built (`agent_hub.app.create_app`); code that runs
    without an app discovers it on first use."""
    found = _state.get("conditions")
    return found if found is not None else configure()


def failed(connection: Connection, task: TaskRow, after: Mapping[str, Any], codes: Sequence[str]) -> list[str]:
    """The codes of `codes` the task does not meet, in their order. A stored code the catalog no longer has fails:
    a condition nobody can judge never lets a move pass."""
    known = registered()
    return [code for code in codes if code not in known or not known[code].holds(connection, task, after)]
