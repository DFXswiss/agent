"""The query fields and the list function of the issue types area (ADR-906 sections 2 and 6; work package WM-03),
entries of the extension point `<area>/query_fields.py` (`agent_hub.tasks.query`).

- `type` - the code of the task's type, `task.issue_type`: a built-in code or `custom` for an own type; counted per
  value. The rows carry it (`issue_type`).
- `own_type` - the own type of a task of the code `custom`, `task.type_id`; empty for a built-in type. The clients
  resolve the name of an own type through the sealed `type.profile` events. The rows carry it (`type_id`).
- `parent` - the task one level above, `task.parent_id`; empty for a root. The rows carry it (`parent_id`).
- `epic` - the epic of a task, derived from its parents when it is asked (its parent when that is an epic, for a
  sub-task its parent's parent), so it is stored nowhere; empty for an epic and for a task without one. The rows carry
  it (`epic_id`).
- `key` - the number of the task's current key in its topic (`hub.task_key`, the key that has not ended); empty in a
  topic whose keys were not started and for a task without a topic. The rows carry it (`key.number`). A key written
  as `ABC-12` in a query is resolved by the client to its task (the prefix through the sealed `topic.key` events, the
  number through `GET /v1/orgs/{org}/topics/{topic}/keys/{number}`), so the hub never sees a prefix.
- `childrenOf(task)` - the list function of the children of a task (`task IN childrenOf(ABC-1)`): the tasks whose
  parent is the named one. The rows do not carry it, so only the hub evaluates it. A task the caller cannot read has no
  children for the caller: a tree lives in one workgroup, and the named task is looked up among the workgroups the
  caller reads.
"""

from __future__ import annotations

from typing import Any

from agent_hub.issuetypes.codes import TYPES
from agent_hub.tasks.query import CODE, ID, NUMBER, TASK, QueryField, QueryFunction, Reader

EPIC_SOURCE = (
    "ep",
    "SELECT CASE WHEN hub.task_level(p.issue_type, p.type_id) = 'epic' THEN p.id ELSE p.parent_id END AS id"
    " FROM hub.task p WHERE p.id = t.parent_id",
)
"""The derived source of `epic`: the parent when it is an epic, else the parent's parent (`QueryField.derived`)."""
KEY_SOURCE = ("tk", "SELECT k.number FROM hub.task_key k WHERE k.task_id = t.id AND k.ended_at IS NULL")
"""The derived source of `key`: the number of the task's current key."""

FIELDS = {
    "type": QueryField(CODE, "t.issue_type", codes=TYPES, row="issue_type", group=True),
    "own_type": QueryField(ID, "t.type_id", nullable=True, row="type_id", group=True),
    "parent": QueryField(ID, "t.parent_id", nullable=True, row="parent_id", group=True),
    "epic": QueryField(ID, "ep.id", nullable=True, row="epic_id", derived=EPIC_SOURCE),
    "key": QueryField(NUMBER, "tk.number", nullable=True, row="key.number", derived=KEY_SOURCE),
}


def _children(reader: Reader, args: tuple[Any, ...]) -> tuple[str, list[Any]]:
    """The children of the named task (module docstring); the sub-select names no task of the row."""
    ref = args[0]
    named, value = ("x.id = %s", ref.id) if ref.id is not None else ("x.number = %s", ref.number)
    sql = f"SELECT c.id FROM hub.task x JOIN hub.task c ON c.parent_id = x.id WHERE {named} AND x.wg_id = ANY(%s)"
    return sql, [value, reader.readable()]


FUNCTIONS = {"childrenOf": QueryFunction(TASK, args=(TASK,), members=_children)}
