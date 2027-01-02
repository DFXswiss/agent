"""Who repairs an ignored entry of a repository's lists: the operation `task.capture` and its read (ADR-2778,
03-api.md sections 4.6 and 9).

A repository keeps a list of test results and one of response times; an entry a change did not break may be ignored for
a while. `hub.entry_repair` holds for such an entry - the core repository, the list and the entry's name, in the clear -
exactly one target: a task, or a pull request of the same repository. One operation assigns it. The registration carries
`task_capture` (`TaskCapture`): the entry and exactly one of

- `new`: a task the hub captures and assigns, its ID and its title and text as a `task.meta` the device sealed and
  signed. The hub captures it like the task of a `person.request` (`agent_hub.tasks.requests.create`): in the workgroup
  of the asking session's task, for that task's owner, without an assignee; nobody is asked, and the asking task never
  waits for it. The hub starts it at once (`CAPTURED_SIGNAL`, `agent_hub.tasks.repair_starts`, ADR-5456);
- `task_id`: an existing task, which the hub starts when it has no session an hour later and the entry is ignored;
- `number`: an existing pull request of the entry's repository.

The session that asks bounds what the hub starts for it: its profile and the owner of its task
(`agent_hub.tasks.repair_due.allowed`).

A target is open while its task is not `closed` or its pull request is `open`; the hub reads that from `hub.task` and
`hub.core_pull` and keeps no second state, and asks GitHub nothing. While the entry's target is open, every request
answers it (`existing`), captures no task and assigns nothing, whatever it names; once it is closed or merged the entry
counts as assigned to nobody and the next request takes the row over. All of it runs under the audit lock of the
registration, and the primary key of `hub.entry_repair` holds the one row of an entry.

A registration reads its entry once (`read`), and `refusal` and `assign` both judge that one read: a target closes
without the audit lock (a pull request by the background read of GitHub), and a second read that found it closed would
assign a target `refusal` never checked.

`refusal` decides before a task is captured or a target assigned: `params_invalid` without the field or with none or
several targets, `not_found` for a repository that is no listed and coordinated core repository of the organization and
for a named target that is no open task or pull request of the asking task's own workgroup (a pull request belongs to
the workgroup of its responsible task, `core_pull.responsible_task`), `limit_exceeded` for a new assignment while the
asking task's sessions made `MAX_OPEN` open ones among their newest `COUNTED`: rows are never deleted, and the count
runs under the audit lock, so it reads a bounded number of them (ADR-1191). A target older than those that is still
open, or opened again, no longer counts.

An entry's assignment holds for the whole organization, so its target may be a task of a workgroup the reader does not
read: the answer then says `task_id` null, as the list of pull requests hides such a task
(`agent_hub.pulls.every`, `task_hidden`).

`page` reads the open assignments of a repository for `GET /v1/orgs/{org}/repairs/{owner}/{name}`
(`agent_hub.records.routes`): one range of the primary key, at most `PAGE` rows, of which the open ones are answered.
"""

from __future__ import annotations

from collections.abc import Collection
from dataclasses import dataclass
from datetime import datetime
from typing import Annotated, Any, Literal, cast
from uuid import UUID

import psycopg
from pydantic import Field

from agent_hub.agents.combinations import Combination
from agent_hub.auth.fields import Strict, Uuid7
from agent_hub.crypto.encoding import format_time
from agent_hub.errors import HubError
from agent_hub.features import Switches
from agent_hub.measuring import told
from agent_hub.orgs import rights
from agent_hub.profiles import store as profiles
from agent_hub.records.todos import listed_repo
from agent_hub.sessions.effects import Effects
from agent_hub.sessions.taskstate import TaskRow
from agent_hub.tasks import requests

Connection = psycopg.Connection[Any]
MAX_OPEN = 50
"""The open ones among the newest `COUNTED` assignments of a task at which a new one is refused (module docstring)."""
COUNTED = 200
"""The newest assignments of a task among which its open ones are counted."""
PAGE = 200
"""The most rows a page of the read looks at."""
REPO_RE = r"^[A-Za-z0-9][A-Za-z0-9-]{0,38}/[A-Za-z0-9._-]{1,100}$"
ENTRY_RE = r"^[!-~]([ -~]{0,198}[!-~])?$"
LISTS = ("test-results", "response-times")
CAPTURED_SIGNAL = "task.repair_captured"
"""A registration captured the task that repairs an entry, and that is committed."""

_COLUMNS = (
    "r.list, r.entry, r.task_id, r.number, r.operation_id, r.assigned_at, t.wg_id,"
    " COALESCE(CASE WHEN r.task_id IS NULL THEN p.state = 'open' ELSE t.state <> 'closed' END, false)"
)
_TARGETS = (
    " LEFT JOIN hub.task t ON t.id = r.task_id"
    " LEFT JOIN hub.core_pull p ON p.repo_id = r.repo_id AND p.number = r.number"
)
ENTRY = f"SELECT {_COLUMNS} FROM hub.entry_repair r{_TARGETS} WHERE r.repo_id = %s AND r.list = %s AND r.entry = %s"
"""The entry's row with its target's state: three rows by key."""
REPLAYED = (
    f"SELECT {_COLUMNS} FROM hub.core_repo c JOIN hub.entry_repair r ON r.repo_id = c.id{_TARGETS}"
    " WHERE c.org_id = %s AND c.full_name = %s AND r.list = %s AND r.entry = %s"
    " ORDER BY r.operation_id = %s DESC, (c.unlisted_at IS NULL AND c.coordinated) DESC, r.assigned_at DESC LIMIT 1"
)
"""The entry's row whether its repository is still listed or not, for a repetition (`replayed`). A name has a row of
`hub.core_repo` for each alias it was listed under, and one listed again under an earlier alias gets that row back
(`agent_hub.pulls.sync`): the row the operation wrote comes first, then the one a new request reads (`listed_repo`),
else the newest."""
OPEN_OF_TASK = (
    "SELECT count(*) FROM (SELECT * FROM hub.entry_repair WHERE asking_task_id = %s"
    f" ORDER BY assigned_at DESC LIMIT %s) r{_TARGETS}"
    " WHERE CASE WHEN r.task_id IS NULL THEN p.state = 'open' ELSE t.state <> 'closed' END"
)
"""The open ones among the newest assignments of a task: one range of `entry_repair_asking_newest`, then two rows by key
for each."""
ASSIGN = (
    "INSERT INTO hub.entry_repair (org_id, repo_id, list, entry, task_id, number, asking_task_id, operation_id,"
    " assigned_at) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s) ON CONFLICT (repo_id, list, entry) DO UPDATE SET"
    " task_id = EXCLUDED.task_id, number = EXCLUDED.number, asking_task_id = EXCLUDED.asking_task_id,"
    " operation_id = EXCLUDED.operation_id, assigned_at = EXCLUDED.assigned_at"
)
OWN_TASK = "SELECT 1 FROM hub.task WHERE id = %s AND wg_id = %s AND state <> 'closed'"
OWN_PULL = (
    "SELECT 1 FROM hub.core_pull p JOIN hub.task t ON t.id = p.responsible_task"
    " WHERE p.repo_id = %s AND p.number = %s AND p.state = 'open' AND t.wg_id = %s"
)
ROWS = (
    f"SELECT {_COLUMNS} FROM (SELECT * FROM hub.entry_repair WHERE repo_id = %s AND (list, entry) > (%s, %s)"
    f" ORDER BY list, entry LIMIT %s) r{_TARGETS} ORDER BY r.list, r.entry"
)
"""One page of a repository's rows with their targets' states: one range of the primary key, then two rows by key for
each. The limit holds the rows read, not the open ones."""


class TaskCapture(Strict):
    """`task_capture` of `POST /v1/device/operations` (`contracts/api/device-operations.request.json`)."""

    repo: Annotated[str, Field(pattern=REPO_RE, max_length=140)]
    list: Literal["test-results", "response-times"]
    entry: Annotated[str, Field(pattern=ENTRY_RE, max_length=200)]
    new: requests.NewTask | None = None
    task_id: Uuid7 | None = None
    number: Annotated[int, Field(ge=1, le=2**31 - 1)] | None = None

    def one_target(self) -> bool:
        return sum(part is not None for part in (self.new, self.task_id, self.number)) == 1


@dataclass(frozen=True)
class Assignment:
    """A row of `hub.entry_repair` with the state of its target as of now."""

    list: str
    entry: str
    task_id: UUID | None
    number: int | None
    operation_id: UUID
    assigned_at: datetime
    wg_id: UUID | None
    """The workgroup of a target task, None for a pull request."""
    open: bool

    def target(self, repo: str, readable: Collection[UUID]) -> dict[str, Any]:
        """The target in the shape of an answer; a task of a workgroup outside `readable` without its ID."""
        if self.number is not None:
            return {"kind": "pull", "repo": repo, "number": self.number}
        return {"kind": "task", "task_id": str(self.task_id) if self.wg_id in readable else None}


@dataclass(frozen=True)
class Entry:
    """The entry a registration names, as `read` found it: its listed repository and its row, if it has one."""

    repo: UUID
    row: Assignment | None

    @property
    def held(self) -> Assignment | None:
        """The assignment whose target was open at the read."""
        return self.row if self.row is not None and self.row.open else None


def read(connection: Connection, request: TaskCapture | None, task: TaskRow) -> Entry | None:
    """The entry of a `task.capture`, read once per registration (module docstring); None without the field and for a
    repository that is no listed and coordinated core repository of the organization."""
    if request is None:
        return None
    try:
        repo = listed_repo(connection, task.org_id, request.repo)
    except HubError:
        return None
    row = connection.execute(ENTRY, (repo, request.list, request.entry)).fetchone()
    return Entry(repo, None if row is None else Assignment(*row))


def refusal(
    connection: Connection, request: TaskCapture | None, entry: Entry | None, task: TaskRow
) -> tuple[str, str] | None:
    """The refusal of a `task.capture` (module docstring), None for one the hub accepts: a request for an entry whose
    target is open is answered also at the bound and whatever target it names."""
    if request is None or not request.one_target():
        return "rejected", "params_invalid"
    if entry is None:
        return "rejected", "not_found"
    if entry.held is not None:
        return None
    named: tuple[Any, ...] | None = (1,)
    if request.task_id is not None:
        named = connection.execute(OWN_TASK, (request.task_id, task.wg_id)).fetchone()
    elif request.number is not None:
        named = connection.execute(OWN_PULL, (entry.repo, request.number, task.wg_id)).fetchone()
    if named is None:
        return "rejected", "not_found"
    count = cast(tuple[int], connection.execute(OPEN_OF_TASK, (task.id, COUNTED)).fetchone())[0]
    return None if count < MAX_OPEN else ("denied", "limit_exceeded")


def assign(
    connection: Connection,
    task: TaskRow,
    request: TaskCapture,
    entry: Entry,
    *,
    operation: UUID,
    session: UUID,
    device: UUID,
    owner: UUID,
    now: datetime,
    effects: Effects,
    switches: Switches,
    depth: int,
    chosen: tuple[Combination | None, str | None] = (None, None),
) -> dict[str, Any]:
    """The answer of an accepted `task.capture` (module docstring; `refusal` passed `entry`): the entry's open
    target with `existing`, else the target it assigns, captured before when the request names none; `chosen`: what a
    captured task runs (`requests.combination`). A captured task takes the profile of the asking session, without the
    one the hub computes for an orchestrator session, as a subagent does (`agent_hub.tasks.repair_due`)."""
    if entry.held is not None:
        return {"target": _shown(connection, entry.held, request, task, owner), "existing": True}
    target = None if request.task_id is None else UUID(request.task_id)
    if request.new is not None:
        target = requests.create(
            connection,
            task,
            request.new,
            operation=operation,
            session=session,
            device=device,
            owner=owner,
            now=now,
            effects=effects,
            switches=switches,
            depth=depth,
            chosen=chosen,
            profile=profiles.effective(connection, session, computed=False),
        )
        effects.signal(CAPTURED_SIGNAL)
    connection.execute(
        ASSIGN,
        (task.org_id, entry.repo, request.list, request.entry, target, request.number, task.id, operation, now),
    )
    if request.number is not None:  # no measuring run renews a row an open pull request repairs
        told.rows(effects, task.org_id)
    made = Assignment(request.list, request.entry, target, request.number, operation, now, task.wg_id, open=True)
    return {"target": made.target(request.repo.lower(), {task.wg_id})}


def replayed(
    connection: Connection, task: TaskRow, request: TaskCapture, *, operation: UUID, owner: UUID
) -> dict[str, Any]:
    """The answer of a repeated registration of an accepted `task.capture`, writing nothing: the task this operation
    captured - also for a repetition that names another entry, since the operation ID alone finds it - or the target it
    assigned, else the entry's target as of now with `existing`. An accepted request leaves a row for its entry and no
    row is deleted, so the answer stays the same once the repository is no longer listed (`REPLAYED`)."""
    captured = requests.request_task(connection, operation)
    if captured is not None:
        return {"target": {"kind": "task", "task_id": str(captured)}}
    values = (task.org_id, request.repo.lower(), request.list, request.entry, operation)
    row = connection.execute(REPLAYED, values).fetchone()
    if row is None:
        raise HubError("id_conflict")  # another entry than the one the first registration named
    found = Assignment(*row)
    target = {"target": _shown(connection, found, request, task, owner)}
    return target if found.operation_id == operation else {**target, "existing": True}


def _shown(
    connection: Connection, found: Assignment, request: TaskCapture, task: TaskRow, owner: UUID
) -> dict[str, Any]:
    """The target of `found` as the task's owner may see it."""
    readable = {task.wg_id}
    if found.wg_id not in {None, task.wg_id} and rights.can(connection, owner, rights.WG_READ, wg_id=found.wg_id):
        readable.add(found.wg_id)
    return found.target(request.repo.lower(), readable)


def page(
    connection: Connection, org: UUID, full_name: str, after: tuple[str, str], readable: Collection[UUID]
) -> dict[str, Any]:
    """`{repairs, next}`: the open assignments among the next `PAGE` rows of the repository after `after` (list, entry),
    by list and entry; `next` names the last row read while there are more. `not_found` for a repository that is no
    listed and coordinated core repository of the organization."""
    repo = listed_repo(connection, org, full_name)
    rows = [Assignment(*row) for row in connection.execute(ROWS, (repo, *after, PAGE + 1)).fetchall()]
    read = rows[:PAGE]
    return {
        "repairs": [
            {
                "list": row.list,
                "entry": row.entry,
                "target": row.target(full_name.lower(), readable),
                "assigned_at": format_time(row.assigned_at),
            }
            for row in read
            if row.open
        ],
        "next": f"{read[-1].list},{read[-1].entry}" if len(rows) > PAGE else None,
    }
