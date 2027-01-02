"""The session operations of the to-do list of a task (docs/platform/pull-request-records.md, "The to-do list of a
task"; switch `task_todos`): the hub does their work when it accepts the registration, like the milestone operations
(`agent_hub.milestones.operations`).

The parameters stay sealed in the operation's `operation.params` event - for `task.todo_add` that holds the to-do's
text, and the to-do's ID is the operation's ID, so the text is the event whose `ref` is the to-do. The device writes the
clear fields the hub needs into the registration (`agent_hub.operations.register`), `task_todo`:

| Type | `task_todo` | Answer (`todo`) |
|---|---|---|
| `task.todo_list` | `{after?, texts?}` | `{todos, next_after, open_todos, review_texts?}`, a page of 50 by position |
| `task.todo_add` | `{}` | `{todo, open_todos}`, origin `session` |
| `task.todo_done` | `{todo_id, repo, number, head_sha}` | `{todo, open_todos}` |
| `task.todo_drop` | `{todo_id}` | none: a session never drops a to-do (`denied` `rights_denied`, H4b) |
| `task.complete` | `{}` | `{error: params_invalid, reason: open_todos, open_todos}` while a to-do is open, else none |

With `texts` (a device that opens the texts itself, only toward a hub of `limits.api` 22) the list also names in
`review_texts` the `review.verdict` whose sealed parameters hold the words of each review record's to-dos
(`agent_hub.records.store.review_texts`); an older device, which returns the answer as the result, never gets it.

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

The work runs before the operation's audit row `operation.accepted`, which keeps the digest of the field
(`fingerprint`) and whether the work was refused (`refused`). A repeated registration (`replayed`) writes nothing:
`task.todo_list` reads again, `task.todo_add` answers the to-do of the operation as it stands now, `task.todo_done` the
to-do it names as it stands now when this operation's work was done (`not_found` when there is none), else the refusal
of the hub's facts, or `first_refused` when they hold now; `task.complete` the count as of now. A repetition reads
nothing while the switch `task_todos` is off, one whose field does not fit its type is refused `params_invalid`
(`replay_refusal`; `agent_hub.operations.register`), and one whose field differs from the first registration's is
`409 id_conflict`.

A done to-do names a pull request of the task, or a merged one of another task in the repository of the to-do's pull
request of origin, at the head the hub keeps for it (`todos.done_pull`): another pull request is `not_found` (reason
`pull`), another head `params_invalid` (reason `head`).
"""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass
from datetime import datetime
from typing import Annotated, Any, Literal
from uuid import UUID

import psycopg
from pydantic import Field

from agent_hub.auth.fields import Strict, Uuid7
from agent_hub.errors import HubError
from agent_hub.records import lists, store, todos
from agent_hub.repo_names import present
from agent_hub.sessions.taskstate import Actor, TaskRow

Connection = psycopg.Connection[Any]
LIST, ADD, DONE, DROP = "task.todo_list", "task.todo_add", "task.todo_done", "task.todo_drop"
COMPLETE = "task.complete"
TYPES = frozenset({LIST, ADD, DONE, DROP})
WORK = frozenset({LIST, ADD, DONE})
"""The types whose work the hub does in the registration; `task.todo_drop` is denied before (module docstring)."""
PARAMS_INVALID = "params_invalid"
FIRST_REFUSED = "first_refused"
"""The reason of a repeated `task.todo_done` whose first work was refused for facts that changed since (`replayed`)."""
REPO_RE = r"^[A-Za-z0-9][A-Za-z0-9-]{0,38}/[A-Za-z0-9._-]{1,100}$"
SHA_RE = r"^([0-9a-f]{40}|[0-9a-f]{64})$"


class TaskTodo(Strict):
    """`task_todo` of a registration (module docstring)."""

    after: Annotated[int, Field(ge=0, le=2**31 - 1)] | None = None
    texts: Literal[True] | None = None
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
        LIST: named <= {"after", "texts"},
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


def listed(
    connection: Connection,
    task: TaskRow,
    after: int,
    *,
    limit: int = lists.PAGE,
    route: bool = False,
    texts: bool = False,
) -> dict[str, Any]:
    """A page of at most `limit` of the task's to-dos by position, from after `after` (the answer of `task.todo_list`
    and of the route). With `route` (`contracts/api/task-todos.response.json`) also `review_runs`, the run of each
    review record the page's to-dos came from, by the record's ID, as the page's statement read it
    (`store.TODOS_OF_TASK`), and `total`, the to-dos over all pages (`store.todos_total`); the result of
    `task.todo_list` never carries either (its contract is the guest's, `contracts/ops/objects.json`). With `route` or
    `texts` it names in `review_texts` where the words of the page's review to-dos stand (`store.review_texts`)."""
    page = store.todos_of_task(connection, task.org_id, task.id, after, limit)
    answer: dict[str, Any] = {
        "todos": todos.shown(connection, page.rows),
        "next_after": page.next,
        "open_todos": _count(connection, task),
    }
    if route or texts:
        answer["review_texts"] = store.review_texts(connection, task.org_id, page.rows)
    if route:
        answer["review_runs"] = {
            str(todo.record): todo.run for todo in page.rows if todo.record is not None and todo.run is not None
        }
        answer["total"] = store.todos_total(connection, task.id)
    return answer


def perform(
    connection: Connection,
    kind: str,
    session: Session,
    field: TaskTodo,
    *,
    operation: UUID,
    now: datetime,
    beyond: bool = False,
    count_contained: bool = False,
) -> dict[str, Any]:
    """The work of an accepted to-do operation (module docstring; `refusal` passed before): the answer. `beyond`
    (switch `pull_records_all_repositories` on): a `task.todo_done` may name a pull request outside the core
    repositories (`todos.done_pull`). `count_contained` (switch `task_todos` on): the write queues the count of the
    release pull requests last (`agent_hub.records.store`)."""
    task = session.task
    try:
        with connection.transaction():  # a savepoint: a refused work writes nothing
            if kind == LIST:
                return listed(connection, task, field.after or 0, texts=field.texts is True)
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
                    count_contained=count_contained,
                )
                action = todos.ADD
            else:
                number, head, named = int(str(field.number)), str(field.head_sha), UUID(str(field.todo_id))
                repo, pull = todos.done_pull(
                    connection, task, named, repo=str(field.repo), number=number, head=head, beyond=beyond
                )
                todo = store.finish_todo(
                    connection,
                    task.org_id,
                    task.id,
                    named,
                    repo=repo,
                    pull=pull,
                    number=number,
                    head=head,
                    now=now,
                    session=session.session_id,
                    count_contained=count_contained,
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


def fingerprint(kind: str, field: TaskTodo | None) -> str | None:
    """The digest of the clear field of a to-do registration that does work (`WORK`), kept in the detail of its audit
    row `operation.accepted` (`task_todo`, `contracts/audit/operation.accepted.json`), so a repetition is checked
    against what the first registration carried: SHA-256 of its fields without null, keys sorted, compact JSON. None
    for every other type and without a field."""
    if kind not in WORK or field is None:
        return None
    text = json.dumps(field.model_dump(mode="json", exclude_none=True), sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(text.encode()).hexdigest()


def refused(answer: dict[str, Any] | None) -> bool | None:
    """Whether the work of an accepted to-do registration (`perform`) was refused: its answer names an error. The
    registration keeps it in the detail of its audit row `operation.accepted` (`task_todo_refused`), which it writes
    after the work, so a repetition answers what this operation did (`replayed`). None without work."""
    return None if answer is None else "error" in answer


def replay_refusal(kind: str, field: TaskTodo) -> HubError | None:
    """The refusal of a repetition whose clear field does not fit its type (`refusal`), as a protocol error of the
    registration (`400 params_invalid` naming `/task_todo`), so no repetition reaches the work with a field the first
    registration could not have had; None for a field that fits. A field of the right form that names another target
    is refused by `replayed`."""
    if refusal(kind, field) is None:
        return None
    return HubError("params_invalid", detail={"pointers": ["/task_todo"]})


def _bound(connection: Connection, todo: store.Todo, field: TaskTodo, session: UUID) -> bool:
    """For a registration written before `task_todo_refused`: whether its `task.todo_done` did the to-do as `field`
    names it, as far as the to-do tells - done by this session with this pull request and head (one read of the
    repository's name). It cannot tell two operations of the session with the same field apart; the kept outcome can."""
    if todo.state != "done" or todo.done_session != session or todo.done_repo is None:
        return False
    if (todo.done_number, todo.done_head) != (field.number, field.head_sha):
        return False
    return todos.repo_names(connection, [todo.done_repo]).get(todo.done_repo) == present(str(field.repo))


def replayed(
    connection: Connection,
    kind: str,
    task: TaskRow,
    field: TaskTodo,
    *,
    operation: UUID,
    session: UUID,
    first_refused: bool | None = None,
    beyond: bool = False,
) -> dict[str, Any] | None:
    """The answer of a repeated registration of an accepted type (module docstring), writing nothing; the caller
    checked the switch, the field's form (`replay_refusal`) and that the field is the one the first registration
    carried (its `fingerprint` in the audit row; another one is `409 id_conflict` before this). `first_refused` is
    what that audit row kept of this operation's own work (`refused`), None on a row written before. The repetition
    answers what this operation did: `task.todo_add` the to-do of the operation as it stands now, or when its work was
    refused that refusal as the facts give it now (`_replayed_add`); a `task.todo_done`
    whose work was done the to-do as it stands now (also when it was opened again since); one whose work was refused
    the refusal the hub's facts give now (`not_found`, `pull`, `head`, `todo_state`) - never another operation's
    success. When the facts give none - the to-do is open and they hold now -, the work was refused for facts that
    changed since (a push read, the pull request linked, the repository listed): `params_invalid` with the reason
    `first_refused` (the work stays undone; a new operation does it), never a conflict for an unchanged request. On a
    row written before, the to-do itself tells whether this session did it so (`_bound`); otherwise such a to-do is
    `409 id_conflict`, because the first outcome cannot be told. `beyond` as of `perform`."""
    if kind == LIST:
        return listed(connection, task, field.after or 0, texts=field.texts is True)
    if kind == COMPLETE:
        return held(connection, task)
    todo_id = operation if kind == ADD else UUID(str(field.todo_id))
    todo = store.todo(connection, task.org_id, todo_id)
    if kind == ADD:
        return _replayed_add(connection, task, todo, first_refused=first_refused)
    if todo is None or todo.task != task.id:
        return {"error": "not_found"}
    return _replayed_done(connection, task, todo, field, session=session, first_refused=first_refused, beyond=beyond)


def _replayed_add(
    connection: Connection, task: TaskRow, todo: store.Todo | None, *, first_refused: bool | None
) -> dict[str, Any]:
    """The answer of a repeated `task.todo_add`, whose to-do has the operation's ID (`replayed`). Its work done (or a
    row written before, which cannot tell): the to-do as it stands now, `not_found` when there is none of the task. Its
    work refused: never the row of that ID as its success - a to-do with the ID exists (a person's, which made the
    first work fail) is `todo_exists`, a task at the limit of open to-dos `open_todos_limit`, else `first_refused`."""
    if not first_refused:
        if todo is None or todo.task != task.id:
            return {"error": "not_found"}
        return _one(connection, task, todo)
    if todo is not None:
        return {"error": PARAMS_INVALID, "reason": "todo_exists"}
    if _count(connection, task) >= lists.MAX_OPEN_TODOS:
        return {"error": ERRORS["quota_exceeded"], "reason": "open_todos_limit"}
    return {"error": PARAMS_INVALID, "reason": FIRST_REFUSED}


def _replayed_done(
    connection: Connection,
    task: TaskRow,
    todo: store.Todo,
    field: TaskTodo,
    *,
    session: UUID,
    first_refused: bool | None,
    beyond: bool = False,
) -> dict[str, Any]:
    """The answer of a repeated `task.todo_done` whose to-do is one of the task (`replayed`, which documents it)."""
    if first_refused is False:
        return _one(connection, task, todo)
    if first_refused is None and _bound(connection, todo, field, session):
        return _one(connection, task, todo)
    try:
        number, head = int(str(field.number)), str(field.head_sha)
        todos.done_pull(connection, task, todo.id, repo=str(field.repo), number=number, head=head, beyond=beyond)
    except HubError as error:
        return _error(error)
    if todo.state != "open":
        return {"error": PARAMS_INVALID, "reason": "todo_state"}
    if first_refused:
        return {"error": PARAMS_INVALID, "reason": FIRST_REFUSED}
    raise HubError("id_conflict")


def held(connection: Connection, task: TaskRow) -> dict[str, Any] | None:
    """The refusal of `task.complete` while the task has open to-dos (the kept count), None without one."""
    count = _count(connection, task)
    if count == 0:
        return None
    return {"error": PARAMS_INVALID, "reason": "open_todos", "open_todos": count}
