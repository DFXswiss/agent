"""The store of a review record with the to-dos of its findings (docs/platform/pull-request-records.md, "What a review
does with the list"; ADR-2294), the one function the registration of a review record calls
(`agent_hub.operations.review_records.record`), and the decision of what its findings open, which the registration
takes before it holds the pull request's row (check H3f, `agent_hub.operations.review_records`).

- Switches `finding_classes` and `task_todos` both on (`classes`): a `task_todo` finding goes to the task responsible
  for the pull request, the task the
  database keeps for it in `hub.core_pull.responsible_task` from its rows of `hub.core_pull_task` (the rule of
  ADR-1137 section 6, `agent_hub.pulls.tasks.responsible`; migration `20261222190503_core_pull_responsible_task`). A
  finding that names a done to-do of that task opens it again (`store.Finding.reopens`); every other `task_todo`
  finding opens a new one. Outside the core repositories (switch `pull_records_all_repositories`) the task responsible
  is the task of the pull request's row of `hub.pull_record_pull` (`RESPONSIBLE_OUTSIDE`), on the same path. A pull
  request without a responsible task opens none: its findings stay in the record without a to-do, and one that names a
  to-do to open again is refused (`params_invalid`, reason `finding`), because no task is there to hold it.
- Either switch off: the record is stored without a task for to-dos (`todo_task` None) and without the `reopens` of
  its findings, so it opens none and nothing is read first; the statements are those of before the switch.

The registration decides before it writes. Where it holds the session's task, under the audit lock it took first
(`agent_hub.operations.register`), it reads the responsible task without a lock (`responsible_of`) and holds both task
rows in one statement in the order of their IDs (`held_tasks`, `agent_hub.sessions.taskstate.lock_tasks`), the order
of every writer that holds several tasks; the pull request's row comes after them, the lock order of every writer of
`hub.task` and `hub.core_pull`. The decision then reads the held task's count of open to-dos (`OPEN_TODOS`)
and how many of the named to-dos are done to-dos of it (`DONE`), and refuses what the storage would refuse - a to-do to
open again without a responsible task, of another task or not done (`finding`), a list that would pass
`lists.MAX_OPEN_TODOS` (`open_todos_limit`) - so an accepted registration never meets a refusal of the storage. It then
passes the task it held to `store_review` (`todo_task`), which reads nothing again. The decisions that need no
database are pure functions of the given facts (`classes`, `held_tasks`, `given`, `opens`, `todo_refusal`,
`todo_task_of`), tested without PostgreSQL (`tests/platform/hub/records/test_review_plan.py`).

Either way the storage checks the record (`store.insert_record`): a merge blocker without its harm is refused with
`params_invalid` and the reason `harm_missing`, the limit of five complete passes (`lists.MAX_PASSES`) holds, and
nothing stays written after a refusal.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from typing import Any, Final, LiteralString
from uuid import UUID

from agent_hub.features import FINDING_CLASSES, TASK_TODOS, Switches
from agent_hub.records import contained, lists, store

RESPONSIBLE: LiteralString = (
    "SELECT responsible_task FROM hub.core_pull WHERE repo_id = %s AND number = %s AND org_id = %s"
)
"""The task responsible for the pull request of the organization, by the pull request's key (module docstring)."""
RESPONSIBLE_OF: LiteralString = (
    "SELECT p.responsible_task FROM hub.core_repo r"
    " JOIN hub.core_pull p ON p.repo_id = r.id AND p.org_id = r.org_id AND p.number = %(number)s"
    " JOIN hub.task t ON t.id = p.responsible_task AND t.org_id = p.org_id"
    " WHERE r.org_id = %(org)s AND r.full_name = lower(%(repo)s) AND r.unlisted_at IS NULL AND r.coordinated"
)
"""The task of the organization responsible for the pull request `owner/name#number` of a listed coordinated core
repository, read without a lock before the registration holds any task row (`responsible_of`): one probe of
`core_repo_listed_name`, one of `core_pull_repo_id_number_key` and one of the task's primary key. No row: no such
repository or pull request, or none responsible."""
RESPONSIBLE_LISTED: LiteralString = (
    "SELECT r.coordinated, t.id FROM hub.core_repo r"
    " LEFT JOIN hub.core_pull p ON p.repo_id = r.id AND p.org_id = r.org_id AND p.number = %(number)s AND r.coordinated"
    " LEFT JOIN hub.task t ON t.id = p.responsible_task AND t.org_id = p.org_id"
    " WHERE r.org_id = %(org)s AND r.full_name = lower(%(repo)s) AND r.unlisted_at IS NULL"
)
"""`RESPONSIBLE_OF` while `pull_records_all_repositories` is on, read in its place and with the same probes: a row for
every listed repository (whether it is coordinated, and the task `RESPONSIBLE_OF` answers, NULL where it answers no
row), so no row means a repository the organization does not list at all."""
RESPONSIBLE_OUTSIDE: LiteralString = (
    "SELECT p.task_id FROM hub.pull_record_pull p JOIN hub.task t ON t.id = p.task_id AND t.org_id = p.org_id"
    " WHERE p.org_id = %(org)s AND p.repo = lower(%(repo)s) AND p.number = %(number)s"
)
"""The task of the row of `hub.pull_record_pull` of the pull request `owner/name#number` outside the core repositories
(switch `pull_records_all_repositories`), the task responsible for it there, read without a lock, only after
`RESPONSIBLE_LISTED` named no repository: one probe of `pull_record_pull_key` and one of the task's primary key."""
OPEN_TODOS: LiteralString = "SELECT open_todos FROM hub.task WHERE id = %(task)s AND org_id = %(org)s"
"""The count of open to-dos of the responsible task, whose row the registration holds already (primary key)."""
DONE: LiteralString = (
    "SELECT count(*) FROM hub.task_todo_item WHERE id = ANY(%(ids)s) AND task_id = %(task)s AND org_id = %(org)s"
    " AND state = 'done'"
)
"""How many of the to-dos findings name to open again are done to-dos of the task of the organization (primary key, at
most `lists.MAX_FINDINGS` probes), read while the task's row is held, so no writer of the to-dos changes them before
the record is stored."""


class _Read:
    """The marker of `store_review` for a task it reads itself (`RESPONSIBLE`)."""


READ: Final = _Read()


@dataclass(frozen=True)
class TodoFacts:
    """What the registration read of the to-dos a review record's findings would open (`todo_facts`): the responsible
    task (None without one), its count of open to-dos and how many of the named to-dos are done to-dos of it."""

    responsible: UUID | None
    open_todos: int = 0
    done: int = 0


NO_TASK = TodoFacts(None)
"""The facts of a pull request without a responsible task."""


def classes(switches: Switches) -> bool:
    """Whether findings open to-dos: only while both `finding_classes` and `task_todos` are on (ADR-2294 point 6);
    with either off a review record is stored as before the switch."""
    return bool(switches.enabled(FINDING_CLASSES) and switches.enabled(TASK_TODOS))


def held_tasks(task: UUID, responsible: UUID | None) -> list[UUID]:
    """The task rows the registration of a review record holds in one statement, in the order of their IDs
    (`agent_hub.sessions.taskstate.try_lock_tasks`, without waiting): the session's task and the task responsible for
    the pull request when the record's findings open to-dos there (`responsible_of`), each once."""
    return sorted({task} if responsible is None else {task, responsible})


def given(findings: Sequence[store.Finding], *, on: bool) -> tuple[store.Finding, ...]:
    """The findings the record is stored with: with their `reopens` while `finding_classes` is on (`on`), without them
    while it is off, so the storage reads and writes what it did before the switch."""
    if on:
        return tuple(findings)
    return tuple(store.Finding(finding.cls, finding.harm) for finding in findings)


def opens(findings: Sequence[store.Finding]) -> bool:
    """Whether a finding could open a to-do (a `task_todo`): only then does the registration read anything for them."""
    return any(finding.cls == "task_todo" for finding in findings)


def reopened(findings: Sequence[store.Finding]) -> list[UUID]:
    """The to-dos findings name to open again, in their order."""
    return [finding.reopens for finding in findings if finding.reopens is not None]


def todo_refusal(findings: Sequence[store.Finding], facts: TodoFacts) -> str | None:
    """The reason the storage would refuse the to-dos of `findings` with `facts` (module docstring), None when it would
    store them: `finding` for a to-do to open again without a responsible task, of another task or not done (`done`
    counts only the done to-dos of the responsible task), `open_todos_limit` when the task's open to-dos would pass
    `lists.MAX_OPEN_TODOS` (a finding that opens a done to-do again counts as one more open, as `store.insert_record`
    counts it). The findings passed `store.check` before."""
    again = reopened(findings)
    if again and (facts.responsible is None or facts.done != len(again)):
        return "finding"
    if facts.responsible is None:
        return None
    todos = sum(1 for finding in findings if finding.cls == "task_todo")
    if todos and facts.open_todos + todos > lists.MAX_OPEN_TODOS:
        return "open_todos_limit"
    return None


def todo_task_of(findings: Sequence[store.Finding], facts: TodoFacts) -> UUID | None:
    """The task `store.insert_record` opens the to-dos of `findings` in: the responsible task when a finding opens one,
    else None (nothing is opened, and the storage reads no task)."""
    return facts.responsible if opens(findings) else None


def responsible_of(
    connection: Any,
    findings: Sequence[store.Finding],
    *,
    switches: Switches,
    org: UUID,
    repo: str,
    number: int,
    beyond: bool = False,
) -> UUID | None:
    """The task responsible for the pull request `repo#number` whose row the registration holds beside the session's
    task (`held_tasks`, module docstring), read before any task row is held: only while findings open to-dos
    (`classes`) and one of `findings` could open one (`opens`), else None without a statement. A pull request without a
    responsible task, or of a repository the organization does not coordinate, has none (`RESPONSIBLE_OF`). `beyond`
    (switch `pull_records_all_repositories` on) reads `RESPONSIBLE_LISTED` in its place (`_responsible_beyond`)."""
    if not classes(switches) or not opens(findings):
        return None
    if beyond:
        return _responsible_beyond(connection, org=org, repo=repo, number=number)
    row = connection.execute(RESPONSIBLE_OF, {"org": org, "repo": repo, "number": number}).fetchone()
    return None if row is None or row[0] is None else UUID(str(row[0]))


def _responsible_beyond(connection: Any, *, org: UUID, repo: str, number: int) -> UUID | None:
    """The responsible task while `pull_records_all_repositories` is on: `RESPONSIBLE_LISTED` in the place of
    `RESPONSIBLE_OF`, with the same answer for a listed repository, and only for a repository the organization does not
    list at all the task of the pull request's row of `hub.pull_record_pull` after it (`RESPONSIBLE_OUTSIDE`)."""
    params = {"org": org, "repo": repo, "number": number}
    listed = connection.execute(RESPONSIBLE_LISTED, params).fetchone()
    if listed is not None:
        return None if listed[1] is None else UUID(str(listed[1]))
    row = connection.execute(RESPONSIBLE_OUTSIDE, params).fetchone()
    return None if row is None or row[0] is None else UUID(str(row[0]))


def todo_facts(connection: Any, findings: Sequence[store.Finding], *, org: UUID, responsible: UUID | None) -> TodoFacts:
    """The facts of `todo_refusal` for the task `responsible` the registration holds already (`held_tasks`, module
    docstring), read before the pull request's row is held: its count of open to-dos (`OPEN_TODOS`, primary key) and,
    only when a finding names a to-do to open again, how many of them are done to-dos of it (`DONE`); nothing without a
    responsible task or when no finding opens a to-do. No statement takes a lock."""
    if responsible is None or not opens(findings):
        return NO_TASK
    row = connection.execute(OPEN_TODOS, {"task": responsible, "org": org}).fetchone()
    if row is None:
        return NO_TASK
    count = int(row[0])
    again = reopened(findings)
    if not again:
        return TodoFacts(responsible, count)
    done = connection.execute(DONE, {"ids": again, "task": responsible, "org": org}).fetchone()
    return TodoFacts(responsible, count, 0 if done is None else int(done[0]))


def responsible(connection: Any, new: store.NewRecord) -> UUID | None:
    """The task responsible for the pull request of `new` (module docstring), None without one or without the pull
    request (the storage then refuses the record with `not_found`)."""
    row = connection.execute(RESPONSIBLE, (new.repo, new.number, new.org)).fetchone()
    return None if row is None or row[0] is None else UUID(str(row[0]))


def store_review(
    connection: Any, new: store.NewRecord, *, switches: Switches, todo_task: UUID | _Read | None = READ
) -> store.Stored:
    """Store the review record `new` with the to-dos of its findings (module docstring). `todo_task` is the task the
    registration decided and holds (`todo_task_of`); without it the task is read here (`RESPONSIBLE`). Off, no task is
    given and nothing is read. A record that opens or reopens to-dos queues the count of the releases
    (`agent_hub.records.contained`)."""
    if not classes(switches):
        return store.insert_record(connection, new, todo_task=None)
    task = responsible(connection, new) if isinstance(todo_task, _Read) else todo_task
    return store.insert_record(connection, new, todo_task=task, count_contained=contained.on(switches))
