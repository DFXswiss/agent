"""The store of a review record with the to-dos of its findings (docs/platform/pull-request-records.md, "What a review
does with the list"; ADR-2294), the one function the registration of a review record calls.

- Switch `finding_classes` on: a `task_todo` finding goes to the task responsible for the pull request, the task the
  database keeps for it in `hub.core_pull.responsible_task` from its rows of `hub.core_pull_task` (the rule of
  ADR-1137 section 6, `agent_hub.pulls.tasks.responsible`; migration `20261222190503_core_pull_responsible_task`), read
  by the pull request's key (`RESPONSIBLE`, key `core_pull_repo_id_number_key`) before the record is stored. A finding
  that names a done to-do of that task opens it again (`store.Finding.reopens`); every other `task_todo` finding opens a
  new one. A pull request without a responsible task opens none: its findings stay in the record without a to-do, and
  one that names a to-do to open again is refused (`params_invalid`, reason `finding`), because no task is there to
  hold it.
- Switch off: the record is stored without a task for to-dos (`todo_task` None), so it opens none and nothing is read
  first; a finding that names a to-do to open again is refused as the storage refuses it.

Either way the storage checks the record (`store.insert_record`): a merge blocker without its harm is refused with
`params_invalid` and the reason `harm_missing`, the limit of five complete passes (`lists.MAX_PASSES`) holds, and
nothing stays written after a refusal.
"""

from __future__ import annotations

from typing import Any, LiteralString
from uuid import UUID

from agent_hub.features import FINDING_CLASSES, Switches
from agent_hub.records import contained, store

RESPONSIBLE: LiteralString = (
    "SELECT responsible_task FROM hub.core_pull WHERE repo_id = %s AND number = %s AND org_id = %s"
)
"""The task responsible for the pull request of the organization, by the pull request's key (module docstring)."""


def responsible(connection: Any, new: store.NewRecord) -> UUID | None:
    """The task responsible for the pull request of `new` (module docstring), None without one or without the pull
    request (the storage then refuses the record with `not_found`)."""
    row = connection.execute(RESPONSIBLE, (new.repo, new.number, new.org)).fetchone()
    return None if row is None or row[0] is None else UUID(str(row[0]))


def store_review(connection: Any, new: store.NewRecord, *, switches: Switches) -> store.Stored:
    """Store the review record `new` with the to-dos of its findings (module docstring); while `task_todos` is on, a
    record that opens or reopens to-dos queues the count of the releases (`agent_hub.records.contained`)."""
    todo_task = responsible(connection, new) if switches.enabled(FINDING_CLASSES) else None
    return store.insert_record(connection, new, todo_task=todo_task, count_contained=contained.on(switches))
