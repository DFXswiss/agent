"""The store of a review record with the to-dos of its findings (docs/platform/pull-request-records.md, "What a review
does with the list"; ADR-2294), the one function the registration of a review record calls
(`agent_hub.operations.review_records.record`), and the decision of what its findings open, which the registration
takes before it holds the pull request's row (check H3f, `agent_hub.operations.review_records`).

- Switch `finding_classes` on: a `task_todo` finding goes to the task responsible for the pull request, the task the
  database keeps for it in `hub.core_pull.responsible_task` from its rows of `hub.core_pull_task` (the rule of
  ADR-1137 section 6, `agent_hub.pulls.tasks.responsible`; migration `20261222190503_core_pull_responsible_task`). A
  finding that names a done to-do of that task opens it again (`store.Finding.reopens`); every other `task_todo`
  finding opens a new one. A pull request without a responsible task, and a pull request outside the core repositories,
  opens none: its findings stay in the record without a to-do, and one that names a to-do to open again is refused
  (`params_invalid`, reason `finding`), because no task is there to hold it.
- Switch off: the record is stored without a task for to-dos (`todo_task` None) and without the `reopens` of its
  findings, so it opens none and nothing is read first; the statements are those of before the switch.

The registration decides before it writes (`todo_facts`, `todo_refusal`): it reads the responsible task by the pull
request's key and holds that task's row (`RESPONSIBLE_HELD`, before the pull request's row, the lock order of every
writer of `hub.task` and `hub.core_pull`), reads how many of the named to-dos are done to-dos of that task (`DONE`), and
refuses what the storage would refuse - a to-do to open again without a responsible task, of another task or not done
(`finding`), a list that would pass `lists.MAX_OPEN_TODOS` (`open_todos_limit`) - so an accepted registration never
meets a refusal of the storage. It then passes the task it held to `store_review` (`todo_task`), which reads nothing
again. The decisions that need no database are pure functions of the given facts (`given`, `opens`, `todo_refusal`,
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

from agent_hub.features import FINDING_CLASSES, Switches
from agent_hub.records import lists, store

RESPONSIBLE: LiteralString = (
    "SELECT responsible_task FROM hub.core_pull WHERE repo_id = %s AND number = %s AND org_id = %s"
)
"""The task responsible for the pull request of the organization, by the pull request's key (module docstring)."""
RESPONSIBLE_HELD: LiteralString = (
    "SELECT t.id, t.open_todos FROM hub.core_pull p"
    " JOIN hub.task t ON t.id = p.responsible_task AND t.org_id = p.org_id"
    " WHERE p.repo_id = %(repo)s AND p.number = %(number)s AND p.org_id = %(org)s FOR NO KEY UPDATE OF t"
)
"""The task responsible for the pull request of the organization and its count of open to-dos, the task's row held to
the end of the registration (`FOR NO KEY UPDATE`, the row lock of every writer of a task,
`agent_hub.sessions.taskstate.ROW_LOCK`); the pull request's row is read without a lock (key
`core_pull_repo_id_number_key`, then the task's primary key). No row: no pull request, or none responsible."""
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
"""The facts of a pull request without a responsible task, or outside the core repositories."""


def classes(switches: Switches) -> bool:
    """Whether findings open to-dos (switch `finding_classes`)."""
    return switches.enabled(FINDING_CLASSES)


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


def todo_facts(connection: Any, findings: Sequence[store.Finding], *, org: UUID, repo: UUID, number: int) -> TodoFacts:
    """The facts of `todo_refusal` for a pull request of a listed core repository, read before its row is held (module
    docstring): one statement by key that holds the responsible task's row (`RESPONSIBLE_HELD`) and, only when a
    finding names a to-do to open again, one by the to-dos' keys (`DONE`); nothing when no finding opens a to-do."""
    if not opens(findings):
        return NO_TASK
    row = connection.execute(RESPONSIBLE_HELD, {"repo": repo, "number": number, "org": org}).fetchone()
    if row is None:
        return NO_TASK
    task, count = UUID(str(row[0])), int(row[1])
    again = reopened(findings)
    if not again:
        return TodoFacts(task, count)
    done = connection.execute(DONE, {"ids": again, "task": task, "org": org}).fetchone()
    return TodoFacts(task, count, int(done[0]))


def responsible(connection: Any, new: store.NewRecord) -> UUID | None:
    """The task responsible for the pull request of `new` (module docstring), None without one or without the pull
    request (the storage then refuses the record with `not_found`)."""
    row = connection.execute(RESPONSIBLE, (new.repo, new.number, new.org)).fetchone()
    return None if row is None or row[0] is None else UUID(str(row[0]))


def store_review(
    connection: Any, new: store.NewRecord, *, switches: Switches, todo_task: UUID | None | _Read = READ
) -> store.Stored:
    """Store the review record `new` with the to-dos of its findings (module docstring). `todo_task` is the task the
    registration decided and holds (`todo_task_of`); without it the task is read here (`RESPONSIBLE`). Off, no task is
    given and nothing is read."""
    if not classes(switches):
        return store.insert_record(connection, new, todo_task=None)
    task = responsible(connection, new) if isinstance(todo_task, _Read) else todo_task
    return store.insert_record(connection, new, todo_task=task)
