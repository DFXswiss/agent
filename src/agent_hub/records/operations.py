"""The session operations of the to-do list of a task (docs/platform/pull-request-records.md, "The to-do list of a
task"; switch `task_todos`): the hub does their work when it accepts the registration, like the milestone operations
(`agent_hub.milestones.operations`).

The parameters stay sealed in the operation's `operation.params` event - for `task.todo_add` that holds the to-do's
text, and the to-do's ID is the operation's ID, so the text is the event whose `ref` is the to-do. The device writes the
clear fields the hub needs into the registration (`agent_hub.operations.register`), `task_todo`:

| Type | `task_todo` | Answer (`todo`) |
|---|---|---|
| `task.todo_list` | `{after?}` | `{todos, next_after, open_todos}`, a page of 50 by position |
| `task.todo_add` | `{}` | `{todo, open_todos}`, origin `session` |
| `task.todo_done` | `{todo_id, repo, number, head_sha}` | `{todo, open_todos}` |
| `task.todo_drop` | `{todo_id}` | none: a session never drops a to-do (`denied` `rights_denied`, H4b) |
| `task.complete` | `{}` | `{error: params_invalid, reason: open_todos, open_todos}` while a to-do is open, else none |

A registration of a to-do type without its field, or with a field that does not fit the type, is refused
`params_invalid` (`refusal`, check H4b). `task.complete` takes the field from a device that knows the second condition
of a finished task (hub API 10); a device without it is not asked, and the hub's own booking holds such a task anyway
(`agent_hub.tasks.completion`).

A session acts on the to-do list of its own task: the registration names the session's task, and a review runs as a
subagent of the task whose pull request it reviews. Every write runs in a savepoint: a refused work writes nothing and
answers `{error, reason?}`, which the executor fails with - `not_found` (no to-do of the task, or no listed and
coordinated core repository `owner/name` of the organization, reason `repo`), `limit_exceeded` (`open_todos_limit`:
200 open to-dos), `params_invalid` (`todo_state`: the to-do is not open; `todo_exists`; or parameters the store
refuses). A write is one audit row of the task with the session as actor (`task.todo_add`, `task.todo_done`).

A repeated registration (`replayed`) writes nothing: `task.todo_list` reads again, `task.todo_add` answers the to-do of
the operation as it stands now, `task.todo_done` the to-do it names as it stands now (`not_found` when there is none),
`task.complete` the count as of now.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from typing import Annotated, Any
from uuid import UUID

import psycopg
from pydantic import Field

from agent_hub.auth.fields import Strict, Uuid7
from agent_hub.errors import HubError
from agent_hub.records import store, todos
from agent_hub.sessions.taskstate import Actor, TaskRow

Connection = psycopg.Connection[Any]
LIST, ADD, DONE, DROP = "task.todo_list", "task.todo_add", "task.todo_done", "task.todo_drop"
COMPLETE = "task.complete"
TYPES = frozenset({LIST, ADD, DONE, DROP})
WORK = frozenset({LIST, ADD, DONE})
"""The types whose work the hub does in the registration; `task.todo_drop` is denied before (module docstring)."""
PARAMS_INVALID = "params_invalid"
REPO_RE = r"^[A-Za-z0-9][A-Za-z0-9-]{0,38}/[A-Za-z0-9._-]{1,100}$"
SHA_RE = r"^([0-9a-f]{40}|[0-9a-f]{64})$"


class TaskTodo(Strict):
    """`task_todo` of a registration (module docstring)."""

    after: Annotated[int, Field(ge=0, le=2**31 - 1)] | None = None
    todo_id: Uuid7 | None = None
    repo: Annotated[str, Field(pattern=REPO_RE, max_length=140)] | None = None
    number: Annotated[int, Field(ge=1, le=2**31 - 1)] | None = None
    head_sha: Annotated[str, Field(pattern=SHA_RE)] | None = None


@dataclass(frozen=True)
class Session:
    """The requesting session as the work needs it: its task, its ID, the audit actor's kind and person."""

    task: TaskRow
    session_id: UUID
    actor_kind: str
    on_behalf_of: UUID | None


def refusal(kind: str, field: TaskTodo | None) -> tuple[str, str] | None:
    """H4b: the clear field of a to-do type is there and fits it (`rejected` `params_invalid` otherwise); a
    `task.todo_drop` is `denied` `rights_denied` (only a person drops a to-do); None for every other type and for
    `task.complete`, which may carry an empty field."""
    if kind == DROP:
        return "denied", "rights_denied"
    if kind == COMPLETE:
        empty = field is None or field.model_dump(exclude_none=True) == {}
        return None if empty else ("rejected", PARAMS_INVALID)
    if kind not in TYPES:
        return None
    if field is None:
        return "rejected", PARAMS_INVALID
    named = frozenset(field.model_dump(exclude_none=True))
    fits = {
        LIST: named <= {"after"},
        ADD: named == frozenset(),
        DONE: named == {"todo_id", "repo", "number", "head_sha"},
    }
    return None if fits[kind] else ("rejected", PARAMS_INVALID)


ERRORS = {"not_found": "not_found", "quota_exceeded": "limit_exceeded"}
"""The hub's codes of the store and the error the executor fails with (module docstring); every other code - `conflict`
with `todo_state` or `todo_exists` among them - is `params_invalid` with the store's reason, an operation error code."""


def _error(error: HubError) -> dict[str, Any]:
    answer: dict[str, Any] = {"error": ERRORS.get(error.code, PARAMS_INVALID)}
    reason = (error.detail or {}).get("reason")
    if isinstance(reason, str):
        answer["reason"] = reason
    return answer


def _count(connection: Connection, task: TaskRow) -> int:
    return store.open_todos(connection, task.org_id, task.id) or 0


def _one(connection: Connection, task: TaskRow, todo: store.Todo) -> dict[str, Any]:
    return {"todo": todos.shown(connection, [todo])[0], "open_todos": _count(connection, task)}


def listed(connection: Connection, task: TaskRow, after: int) -> dict[str, Any]:
    """A page of the task's to-dos by position, from after `after` (the answer of `task.todo_list` and of the route)."""
    page = store.todos_of_task(connection, task.org_id, task.id, after)
    return {
        "todos": todos.shown(connection, page.rows),
        "next_after": page.next,
        "open_todos": _count(connection, task),
    }


def perform(
    connection: Connection, kind: str, session: Session, field: TaskTodo, *, operation: UUID, now: datetime
) -> dict[str, Any]:
    """The work of an accepted to-do operation (module docstring; `refusal` passed before): the answer."""
    task = session.task
    try:
        with connection.transaction():  # a savepoint: a refused work writes nothing
            if kind == LIST:
                return listed(connection, task, field.after or 0)
            actor = Actor(session.actor_kind, session.session_id)
            if kind == ADD:
                todo = store.add_todo(
                    connection,
                    task.org_id,
                    task.id,
                    origin="session",
                    now=now,
                    session=session.session_id,
                    todo_id=operation,
                )
                action = todos.ADD
            else:
                repo = todos.listed_repo(connection, task.org_id, str(field.repo))
                todo = store.finish_todo(
                    connection,
                    task.org_id,
                    task.id,
                    UUID(str(field.todo_id)),
                    repo=repo,
                    number=int(str(field.number)),
                    head=str(field.head_sha),
                    now=now,
                    session=session.session_id,
                )
                action = todos.DONE
            todos.record(
                connection,
                action,
                task,
                actor,
                todo,
                now=now,
                session=session.session_id,
                on_behalf_of=session.on_behalf_of,
            )
            return _one(connection, task, todo)
    except HubError as error:
        return _error(error)


def replayed(
    connection: Connection, kind: str, task: TaskRow, field: TaskTodo, *, operation: UUID
) -> dict[str, Any] | None:
    """The answer of a repeated registration of an accepted type (module docstring), writing nothing."""
    if kind == LIST:
        return listed(connection, task, field.after or 0)
    if kind == COMPLETE:
        return held(connection, task)
    todo_id = operation if kind == ADD else UUID(str(field.todo_id))
    todo = store.todo(connection, task.org_id, todo_id)
    if todo is None or todo.task != task.id:
        return {"error": "not_found"}
    return _one(connection, task, todo)


def held(connection: Connection, task: TaskRow) -> dict[str, Any] | None:
    """The refusal of `task.complete` while the task has open to-dos (the kept count), None without one."""
    count = _count(connection, task)
    if count == 0:
        return None
    return {"error": PARAMS_INVALID, "reason": "open_todos", "open_todos": count}
