"""The to-do list of a task as the Agent API and the session operations show and change it
(docs/platform/pull-request-records.md, "The to-do list of a task"; switch `task_todos`).

The storage is `agent_hub.records.store`; this module adds what both ways around it need:

- `shown`: the to-dos of an answer in the shape of the concept ("Shapes"), the repositories named by `owner/name`
  (`pull.repo`, `done.repo`) instead of their IDs - one statement on the primary key of `hub.core_repo` for every
  repository of the page (at most `lists.PAGE` rows, so at most twice as many keys).
- `listed_repo`: the repository a done to-do names, `owner/name` of a listed and coordinated core repository of the
  organization (one statement on the unique partial index `core_repo_listed_name`); another repository - also one the
  hub reads only for the overview (ADR-1516 section 2) - is `not_found`: the to-do table names only core repositories
  (its foreign keys).
- `add`, `done`, `drop`: a person's writes (the routes), each the store's one transaction and one audit row of the
  task (`task.todo_add`, `task.todo_done`, `task.todo_drop`), the audit lock last. The caller checked `task:write`
  without the task's row lock (`agent_hub.tasks.service.writable`); the store takes the task's row first.

The text of a to-do is a sealed event of the task's workgroup whose `ref` is the to-do's ID: kind `task.todo` for a
person's to-do (the client stores it through the event routes), the `operation.params` of the `task.todo_add` of a
session (the to-do's ID is the operation's ID). Nothing here reads one.
"""

from __future__ import annotations

from collections.abc import Sequence
from datetime import datetime
from typing import Any
from uuid import UUID

import psycopg

from agent_hub.errors import HubError
from agent_hub.records import store
from agent_hub.sessions.taskstate import Actor, TaskRow, audit

Connection = psycopg.Connection[Any]

REPO_NAMES = "SELECT id, full_name FROM hub.core_repo WHERE id = ANY(%s)"
LISTED_REPO = (
    "SELECT id FROM hub.core_repo WHERE org_id = %s AND full_name = %s AND unlisted_at IS NULL AND coordinated"
)
"""A coordinated core repository by its name (`core_repo_listed_name`, one probe): a repository the hub reads only for
the overview is what an unlisted one is (ADR-1516 section 2)."""
ADD, DONE, DROP = "task.todo_add", "task.todo_done", "task.todo_drop"


def repo_names(connection: Connection, repos: Sequence[UUID]) -> dict[UUID, str | None]:
    """`owner/name` of each repository of `repos` (one statement; none for an empty list)."""
    if not repos:
        return {}
    rows = connection.execute(REPO_NAMES, (list(set(repos)),)).fetchall()
    return {row[0]: row[1] for row in rows}


def shown(connection: Connection, todos: Sequence[store.Todo]) -> list[dict[str, Any]]:
    """The to-dos in the shape of an answer (module docstring)."""
    repos = [repo for todo in todos for repo in (todo.repo, todo.done_repo) if repo is not None]
    names = repo_names(connection, repos)
    answer = []
    for todo in todos:
        item = todo.api()
        for part, repo in (("pull", todo.repo), ("done", todo.done_repo)):
            found = item[part]
            if found is not None:
                found.pop("repo_id")
                item[part] = {"repo": names.get(repo) if repo is not None else None, **found}
        answer.append(item)
    return answer


def listed_repo(connection: Connection, org: UUID, full_name: str) -> UUID:
    """The listed and coordinated core repository `owner/name` of the organization; `not_found` with the reason `repo`
    otherwise."""
    row = connection.execute(LISTED_REPO, (org, full_name.lower())).fetchone()
    if row is None:
        raise HubError("not_found", detail={"reason": "repo"})
    found: UUID = row[0]
    return found


def _count(connection: Connection, task: TaskRow) -> int:
    return store.open_todos(connection, task.org_id, task.id) or 0


def record(
    connection: Connection,
    action: str,
    task: TaskRow,
    actor: Actor,
    todo: store.Todo,
    *,
    now: datetime,
    session: UUID | None = None,
    on_behalf_of: UUID | None = None,
) -> None:
    """The audit row of a write: the to-do, its position and new state, the pull request and head of a done one."""
    detail: dict[str, Any] = {"todo_id": str(todo.id), "position": todo.position, "state": todo.state}
    if todo.state == "done":
        detail.update(number=todo.done_number, head_sha=todo.done_head)
    audit(connection, actor, action, task, now, detail=detail, session_id=session, on_behalf_of=on_behalf_of)


def _audit(connection: Connection, action: str, task: TaskRow, user: UUID, todo: store.Todo, *, now: datetime) -> None:
    record(connection, action, task, Actor("user", user), todo, now=now)


def add(connection: Connection, task: TaskRow, user: UUID, todo_id: UUID, *, now: datetime) -> dict[str, Any]:
    """A person's new to-do at the end of the task's list (`POST /v1/tasks/{task}/todos`)."""
    todo = store.add_todo(connection, task.org_id, task.id, origin="person", now=now, by=user, todo_id=todo_id)
    _audit(connection, ADD, task, user, todo, now=now)
    return {"todo": shown(connection, [todo])[0], "open_todos": _count(connection, task)}


def done(
    connection: Connection,
    task: TaskRow,
    user: UUID,
    todo_id: UUID,
    *,
    repo: str,
    number: int,
    head: str,
    now: datetime,
) -> dict[str, Any]:
    """A person marks an open to-do done by a pull request and its head (`POST .../todos/{todo}/done`)."""
    repo_id = listed_repo(connection, task.org_id, repo)
    todo = store.finish_todo(
        connection, task.org_id, task.id, todo_id, repo=repo_id, number=number, head=head, now=now, by=user
    )
    _audit(connection, DONE, task, user, todo, now=now)
    return {"todo": shown(connection, [todo])[0], "open_todos": _count(connection, task)}


def drop(connection: Connection, task: TaskRow, user: UUID, todo_id: UUID, *, now: datetime) -> dict[str, Any]:
    """A person drops an open to-do, named as the one who dropped it (`POST .../todos/{todo}/drop`)."""
    todo = store.drop_todo(connection, task.org_id, task.id, todo_id, by=user, now=now)
    _audit(connection, DROP, task, user, todo, now=now)
    return {"todo": shown(connection, [todo])[0], "open_todos": _count(connection, task)}
