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
- `add`, `done`, `drop`, `reopen`: a person's writes (the routes), each the store's one transaction and one audit row
  of the task (`task.todo_add`, `task.todo_done`, `task.todo_drop`, `task.todo_reopen`). The caller checked
  `task:write` without the task's row lock (`agent_hub.tasks.service.writable`); each write then takes the global audit
  lock first and the store takes the task's row after it - the lock order of every writer of `hub.task`
  (02-data-model.md, `hub.core_pull`), which the registration of a session's operation keeps as well
  (`agent_hub.operations.register`: the audit lock, then the task).
- `done_pull`: the pull request a done to-do names, checked against the hub's own facts before anything is written
  (`listed_repo`, then one probe of the unique key of `hub.core_pull`): the task is its responsible task
  (`core_pull.responsible_task`, the rule of ADR-1137 section 6 that the database keeps from the task's links in
  `hub.core_pull_task`), or the pull request is merged and of the repository of the to-do's pull request of origin,
  whichever task it belongs to (two more probes, of the to-do and of the name of its repository; a to-do without a
  pull request of origin takes any repository the hub takes at all). Else `not_found` with the reason `pull`, also for
  a pull request the hub does not know; and the named head is the head the hub keeps for it (`core_pull.head_sha`),
  else `conflict` with the reason `head` - a head the hub has not read yet is refused until it has
  (pull-request-records.md, "How the to-do list is built"). While `pull_records_all_repositories` is on, a pull
  request of a repository the organization does not list at all names its row of `hub.pull_record_pull` instead
  (`task_todo_item.done_pull_id`): the row's task and whether it is merged (`OUTSIDE_PULL`) decide by the same rule
  and the named head is the row's head, with the same reasons.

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

from agent_hub.audit.chain import AUDIT_LOCK
from agent_hub.errors import HubError
from agent_hub.pulls.responsible import NOW
from agent_hub.records import outside, store
from agent_hub.sessions.taskstate import Actor, TaskRow, audit

Connection = psycopg.Connection[Any]

REPO_NAMES = "SELECT id, full_name FROM hub.core_repo WHERE id = ANY(%s)"
LISTED_REPO = (
    "SELECT id FROM hub.core_repo WHERE org_id = %s AND full_name = %s AND unlisted_at IS NULL AND coordinated"
)
"""A coordinated core repository by its name (`core_repo_listed_name`, one probe): a repository the hub reads only for
the overview is what an unlisted one is (ADR-1516 section 2)."""
ADD, DONE, DROP, REOPEN = "task.todo_add", "task.todo_done", "task.todo_drop", "task.todo_reopen"
PULL = f"SELECT p.head_sha, {NOW}, p.state FROM hub.core_pull p WHERE p.repo_id = %s AND p.number = %s"
"""The stored head, the responsible task and the state of a pull request (`done_pull`; the unique key
`(repo_id, number)` of `hub.core_pull`, one row)."""
OUTSIDE_PULL = (
    "SELECT p.id, p.head_sha, p.task_id, p.repo, coalesce(p.state = 'merged', false) OR EXISTS (SELECT 1"
    " FROM hub.pr_link_pull k WHERE k.repo = p.repo AND k.number = p.number AND k.org_id = p.org_id"
    " AND k.state = 'merged') OR EXISTS (SELECT 1 FROM hub.pr_involvement n"
    " JOIN hub.pr_link l ON l.wg_id = n.wg_id AND l.epoch = n.epoch AND l.tag = n.tag"
    " WHERE n.id = p.noted_by AND l.outcome = 'merged' AND (EXISTS (SELECT 1 FROM hub.audit a"
    " WHERE a.task_id = l.task_id AND a.target_id = l.tag AND a.action = 'pr.outcome' AND a.actor_kind = 'device'"
    " AND a.wg_id = l.wg_id AND (a.detail ->> 'epoch')::int = l.epoch AND a.detail ->> 'outcome' = 'merged')"
    " OR EXISTS (SELECT 1 FROM hub.merge_review f WHERE f.wg_id = l.wg_id AND f.epoch = l.epoch AND f.tag = l.tag"
    " AND (f.seq > 1 OR f.review1 IS NOT NULL))))"
    " FROM hub.pull_record_pull p WHERE p.org_id = %s AND p.repo = %s AND p.number = %s"
)
"""The row of a pull request outside the core repositories by its key (`pull_record_pull_key`): its ID, head, task and
repository, and whether it is merged, all of one snapshot (`_outside_pull`). It is merged when a read of the hub says
so: that of the row (only while the hub acts outside the core repositories), or that of the pull request by its name
for the links it keeps by name (`hub.pr_link_pull.state`, one range of `pr_link_pull_number`), whoever named them and
whatever key epoch of the workgroup they have. Else when its link has the outcome `merged` and a device reported that
merge: the link carries the opaque tag of the row's newest registration (`noted_by`), each read by primary key. The
hub books an outcome also from its read of the pull request a link is named by and from the links marked as the same
pull request, and a member may name, mark and remove links; such a booking stays when the name or the mark is gone. So
the outcome alone says nothing here, nor does the link's watch, which those reads settle as well. A device's report
does, whatever a member did to the link: its audit row (`pr.outcome` with the device as actor, one range of
`audit_link_outcome`) or, when the hub had booked the merge before the report, a row of `hub.merge_review` (by its key)
that only a device's report writes: one with the review facts it read, or any after the first
(`agent_hub.tasks.obligations.confirmed`; the hub's own booking writes only a first row without words)."""
MERGED = "merged"
LOCK_AUDIT = "SELECT pg_advisory_xact_lock(%s)"
"""The global audit lock (`AUDIT_LOCK`), taken first by a person's write (module docstring)."""


def pull_rows(connection: Connection, org: UUID, full_name: str, number: int, *, switches: Any) -> tuple[UUID, bool]:
    """The rows of the to-dos of a pull request (`GET /v1/orgs/{org}/pulls/{owner}/{name}/{number}/todos`): its listed
    and coordinated core repository (`listed_repo`), or, while `pull_records_all_repositories` is on and for a
    repository the organization does not list, its row of `hub.pull_record_pull` (`store.outside_of`, one row by key),
    with True; `not_found` with the reason `repo` otherwise."""
    try:
        return listed_repo(connection, org, full_name), False
    except HubError:
        if not outside.on(switches) or outside.listed(connection, org, full_name) is not None:
            raise
    found = store.outside_of(connection, org, full_name.lower(), number)
    if found is None:
        raise HubError("not_found", detail={"reason": "repo"})
    return found.id, True


def repo_names(connection: Connection, repos: Sequence[UUID]) -> dict[UUID, str | None]:
    """`owner/name` of each repository of `repos` (one statement; none for an empty list)."""
    if not repos:
        return {}
    rows = connection.execute(REPO_NAMES, (list(set(repos)),)).fetchall()
    return {row[0]: row[1] for row in rows}


def shown(connection: Connection, todos: Sequence[store.Todo]) -> list[dict[str, Any]]:
    """The to-dos in the shape of an answer (module docstring). A pull request outside the core repositories a to-do
    was left or done by (`Todo.pull`, `Todo.done_pull`, switch `pull_records_all_repositories`) is named by its row of
    `hub.pull_record_pull`: one more statement on that primary key, only when the page holds such a to-do."""
    repos = [repo for todo in todos for repo in (todo.repo, todo.done_repo) if repo is not None]
    names = repo_names(connection, repos)
    rows = [row for todo in todos for row in (todo.pull, todo.done_pull) if row is not None]
    pulls = store.outside_names(connection, rows)
    answer = []
    for todo in todos:
        item = todo.api()
        origin = names.get(todo.repo) if todo.repo is not None else pulls.get(todo.pull) if todo.pull else None
        done_by = names.get(todo.done_repo) if todo.done_repo else pulls.get(todo.done_pull) if todo.done_pull else None
        for part, name in (("pull", origin), ("done", done_by)):
            found = item[part]
            if found is not None:
                found.pop("repo_id")
                item[part] = {"repo": name, **found}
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


def done_pull(
    connection: Connection, task: TaskRow, todo_id: UUID, *, repo: str, number: int, head: str, beyond: bool = False
) -> tuple[UUID | None, UUID | None]:
    """The pull request `repo#number` at `head` that the to-do `todo_id` of `task` is done by, checked against the hub's
    facts (module docstring), before anything is written: `(repository, None)` of a core repository, two statements,
    and two more for a merged pull request of another task (`_same_repo`). With `beyond` (switch
    `pull_records_all_repositories` on) a repository the organization does not list at all names its row of
    `hub.pull_record_pull` instead, `(None, row)` (`_outside_pull`). Whether the to-do exists, is one of the task and is
    open the store's write decides."""
    try:
        repo_id = listed_repo(connection, task.org_id, repo)
    except HubError:
        if not beyond or outside.listed(connection, task.org_id, repo) is not None:
            raise
        return None, _outside_pull(connection, task, todo_id, repo=repo, number=number, head=head)
    row = connection.execute(PULL, (repo_id, number)).fetchone()
    if row is None or not (
        row[1] == task.id or (row[2] == MERGED and _same_repo(connection, task, todo_id, repo.lower()))
    ):
        raise HubError("not_found", detail={"reason": "pull"})
    if row[0] != head:
        raise HubError("conflict", detail={"reason": "head"})
    return repo_id, None


def _same_repo(connection: Connection, task: TaskRow, todo_id: UUID, name: str) -> bool:
    """Whether the to-do's pull request of origin is of the repository `name` (`owner/name` in lower case), read by the
    to-do's key and the key of its origin. The name decides, not the row: a repository the organization listed or
    unlisted since then is the same one. True for a to-do without a pull request of origin, and alike for no such to-do
    and for one of another task, which the store's write refuses with one answer: nothing here may tell the two apart
    or say of which repository a to-do of another task is."""
    todo = store.todo(connection, task.org_id, todo_id)
    if todo is None or todo.task != task.id:
        return True
    if todo.repo is not None:
        return repo_names(connection, [todo.repo]).get(todo.repo) == name
    return todo.pull is None or store.outside_names(connection, [todo.pull]).get(todo.pull) == name


def _outside_pull(connection: Connection, task: TaskRow, todo_id: UUID, *, repo: str, number: int, head: str) -> UUID:
    """The row of a pull request outside the core repositories the to-do is done by (`OUTSIDE_PULL`, one statement): the
    row's task - the task that created or last pushed to it - is the to-do's task, or the pull request is merged and of
    the repository of the to-do's pull request of origin (`_same_repo`), else `not_found` with the reason `pull`, also
    without a row; the named head is the row's head, else `conflict` with the reason `head`."""
    row = connection.execute(OUTSIDE_PULL, (task.org_id, repo.lower(), number)).fetchone()
    if row is None or not (row[2] == task.id or (row[4] and _same_repo(connection, task, todo_id, row[3]))):
        raise HubError("not_found", detail={"reason": "pull"})
    if row[1] != head:
        raise HubError("conflict", detail={"reason": "head"})
    found: UUID = row[0]
    return found


def lock_audit(connection: Connection) -> None:
    """The global audit lock before the store's task row (module docstring), held to the end of the transaction."""
    connection.execute(LOCK_AUDIT, (AUDIT_LOCK,))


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


def add(
    connection: Connection, task: TaskRow, user: UUID, todo_id: UUID, *, now: datetime, count_contained: bool = False
) -> dict[str, Any]:
    """A person's new to-do at the end of the task's list (`POST /v1/tasks/{task}/todos`); `count_contained` as of
    `store.add_todo`."""
    lock_audit(connection)
    todo = store.add_todo(
        connection,
        task.org_id,
        task.id,
        origin="person",
        now=now,
        by=user,
        todo_id=todo_id,
        count_contained=count_contained,
    )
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
    beyond: bool = False,
    count_contained: bool = False,
) -> dict[str, Any]:
    """A person marks an open to-do done by a pull request of the task, or a merged one of another task, at its head
    (`POST .../todos/{todo}/done`); `beyond` as of `done_pull`, `count_contained` as of `store.finish_todo`."""
    lock_audit(connection)
    repo_id, pull_id = done_pull(connection, task, todo_id, repo=repo, number=number, head=head, beyond=beyond)
    todo = store.finish_todo(
        connection,
        task.org_id,
        task.id,
        todo_id,
        repo=repo_id,
        pull=pull_id,
        number=number,
        head=head,
        now=now,
        by=user,
        count_contained=count_contained,
    )
    _audit(connection, DONE, task, user, todo, now=now)
    return {"todo": shown(connection, [todo])[0], "open_todos": _count(connection, task)}


def drop(
    connection: Connection, task: TaskRow, user: UUID, todo_id: UUID, *, now: datetime, count_contained: bool = False
) -> dict[str, Any]:
    """A person drops an open to-do, named as the one who dropped it (`POST .../todos/{todo}/drop`); `count_contained`
    as of `store.drop_todo`."""
    lock_audit(connection)
    todo = store.drop_todo(connection, task.org_id, task.id, todo_id, by=user, now=now, count_contained=count_contained)
    _audit(connection, DROP, task, user, todo, now=now)
    return {"todo": shown(connection, [todo])[0], "open_todos": _count(connection, task)}


def reopen(
    connection: Connection, task: TaskRow, user: UUID, todo_id: UUID, *, now: datetime, count_contained: bool = False
) -> dict[str, Any]:
    """A person opens a done or dropped to-do again (`POST .../todos/{todo}/reopen`): the audit lock, then the store's
    `reopen_todo` (the task's row before the to-do's, within `lists.MAX_OPEN_TODOS`), then the audit row naming the
    person (`task.todo_reopen`); the to-do no longer names who did or dropped it. `count_contained` as of
    `store.reopen_todo`: with the switch `task_todos` on, the store queues the release count of every repository the
    task has a link in as its last statement (`agent_hub.records.contained.TASK`), as add, done and drop do."""
    lock_audit(connection)
    todo = store.reopen_todo(connection, task.org_id, task.id, todo_id, now=now, count_contained=count_contained)
    _audit(connection, REOPEN, task, user, todo, now=now)
    return {"todo": shown(connection, [todo])[0], "open_todos": _count(connection, task)}
