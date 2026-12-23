"""Review 2 falls back to the base's model whenever its preferred model cannot be used for a task (ADR-1882, amendment
of 2026-12-23; rule E-76, ADR-820).

The owner's decision of 2026-12-23, in his words: "wenn astra nicht verfügbar, egal welcher grund, dann auf fable
zurückfallen, zum beispiel wenn zu wenig freies abo kontingent, dann fable".

A base of the approval policy may name a preferred Review 2 model with its program beside its `review2_model`
(`agent_hub.automerge.rules.policy`). While the preferred model is in effect (`policy.in_effect`), a review subagent of
a task asks for it (`agent_hub.agents.review_child`); whenever the preferred model cannot be used for that task, the
hub decides the fallback (`reason`, `REASONS`), keeps it (`record`, `hub.review2_fallback`) and starts the reviewer on
the base's `review2_model` instead (`agent_hub.operations.register`). The reasons, in the order the hub checks them:

- `logs_read`: no longer decided. Until ADR-775 section 3 was amended on 2026-12-23 a task that had read production
  logs fell back for this reason; since the owner's decision of that day ("wir unterscheiden nicht zwischen claude und
  astra, ist exakt das selbe, da soll es keiunen unterschied in der behandlung geben") the second program's family runs
  for such a task like the first program's (`agent_hub.agents.combinations.LOG_PROVIDERS`). The value stays in
  `REASONS`, in the column's closed list (migration `20261223105019_review2_fallback`) and in the device state's
  contract, so the rows that name it are read as before and no older runner meets an unknown value;
- `credential`: neither the task's organization nor the task owner holds a record of the program's family;
- `quota`: every subscription of the family the access walk would take (the organization's, then the owner's own,
  `agent_hub.agents.review_child._access`) is used up by the access decision's own rule (`quota_used_up`): a limit the
  hub keeps of it (`limits.EXHAUSTED`, `limits.BLOCKED`, a `limits.REFUSED_MODEL` of the preferred model) or its newest
  reading (`quotas.subscription_state`) - and the owner holds no API key of the family;
- `start_failed`: a reviewer of the program for this task failed before it worked, within `start_window`
  (`START_FAILED_SQL`);
- `no_device`: no device takes the reviewer now - none announces the program's runtime and takes a remote child with
  room (`agent_hub.operations.placement.device_for` answers None for it), decided before the registration's checks
  judge the request; and a refused reviewer's next attempt that no device of the program takes now
  (`agent_hub.sessions.child_retry.start`) runs on the base's model as well.

A fallback counts: every gate that judges the model of a Review 2 - the merge executor's and auto-merge's facts
(`agent_hub.automerge.hubfacts`), the Ready rule, the hub's pull request rows (`agent_hub.pulls.store`), the
coordinator, the guard of open pull requests and the merge obligations - accepts a Review 2 of the base's
`review2_model` beside the preferred one for a pull request one of whose tasks has a fallback (`for_pulls`,
`FALLBACK_OF_PULLS`). The preferred model stays preferred: every new reviewer request is decided again, and the
reviewer runs the preferred model whenever none of the reasons holds.

Nothing is removed (E-66): a fallback is a row, written once with the `subagent.request` it was decided for; the
newest row of a task is its reason. The device state names the fallbacks of its tasks (`review2_fallbacks`,
`of_tasks`).
"""

from __future__ import annotations

from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any
from uuid import UUID

import psycopg

from agent_hub.crypto.ids import uuid7

Connection = psycopg.Connection[Any]

LOGS, CREDENTIAL, QUOTA = "logs_read", "credential", "quota"
START_FAILED, NO_DEVICE = "start_failed", "no_device"
REASONS = (LOGS, CREDENTIAL, QUOTA, START_FAILED, NO_DEVICE)
"""The reasons of a fallback (module docstring), in the order the hub checks them; the closed list of the column
`hub.review2_fallback.reason`. `LOGS` is only read (rows from before 2026-12-23), never decided again (`DECIDED`)."""
DECIDED = tuple(reason for reason in REASONS if reason != LOGS)
"""The reasons the hub decides (module docstring): every reason but `LOGS`, which ADR-775 section 3 as amended on
2026-12-23 no longer gives."""


def start_window() -> timedelta:
    """How long a reviewer of the program that failed before it worked keeps the task on the base's model
    (`START_FAILED_SQL`): the hub's existing window of sessions that failed before they worked
    (`agent_hub.scheduler.health.START_WINDOW_SECONDS`, 30 minutes), reused, not a second number."""
    from agent_hub.scheduler import health  # noqa: PLC0415 - the scheduler imports the agents package

    return timedelta(seconds=health.START_WINDOW_SECONDS)


FIELD = "review2_fallbacks"
"""The field of `GET /v1/device/state` that names the fallbacks of the device's tasks (`of_tasks`)."""


@dataclass(frozen=True)
class Fallback:
    """The hub's decision that a task's Review 2 runs on the base's `model` instead of `preferred` (module docstring),
    with its `reason` (`REASONS`)."""

    model: str
    preferred: str
    program: str
    reason: str


START_FAILED_SQL = (
    "SELECT EXISTS (SELECT 1 FROM hub.session s JOIN hub.session_combination sc ON sc.session_id = s.id"
    " WHERE s.task_id = %s AND s.created_at >= %s AND s.state = 'failed' AND s.first_working_at IS NULL"
    " AND sc.agent_program = %s)"
)
"""A reviewer of the program for the task failed before it worked, created within `start_window`: the task's sessions
of the window by the index `session_task` (task, creation), each probing `hub.session_combination` by its primary key
(only a review child of the second program has a row there, `agent_hub.agents.review_child.pin`)."""


def start_failed(connection: Connection, task: UUID, program: str, now: datetime) -> bool:
    """Whether a reviewer of `program` for `task` failed before it worked within `start_window`
    (`START_FAILED_SQL`)."""
    row = connection.execute(START_FAILED_SQL, (task, now - start_window(), program)).fetchone()
    return bool(row is not None and row[0])


def quota_used_up(
    connection: Connection, *, owner_ref: UUID, keys: Sequence[str], family: str, model: str, now: datetime
) -> bool:
    """Whether the subscription of `family` that `owner_ref` holds (the organization or the task owner) is used up for
    `model` by the access decision's rule (`agent_hub.models.access._subscription_step`): a limit the hub keeps of it
    under `keys` that holds now - used up (`limits.EXHAUSTED`), refused by its provider (`limits.BLOCKED`) or refusing
    `model` (`limits.REFUSED_MODEL`) -, or its newest reading with a used-up window (`quotas.subscription_state`)."""
    from agent_hub.models import limits, quotas  # noqa: PLC0415 - the models package imports the agents package
    from agent_hub.subscriptions.store import family_reading  # noqa: PLC0415 - the same

    held = [limit for found in limits.active(connection, keys, now).values() for limit in found]
    if any(
        limit.kind in (limits.EXHAUSTED, limits.BLOCKED)
        or (limit.kind == limits.REFUSED_MODEL and limit.model == model)
        for limit in held
    ):
        return True
    reading = family_reading(connection, owner_ref, family)
    return reading is not None and quotas.subscription_state(reading["windows"], now) is not None


def record(
    connection: Connection, task: UUID, fallback: Fallback, now: datetime, operation: UUID | None = None
) -> None:
    """Keep the fallback of `task` (module docstring), once per decision; `operation` the `subagent.request` it was
    decided for."""
    connection.execute(
        "INSERT INTO hub.review2_fallback (id, task_id, program, preferred, model, reason, operation_id, created_at)"
        " VALUES (%s, %s, %s, %s, %s, %s, %s, %s)",
        (uuid7(), task, fallback.program, fallback.preferred, fallback.model, fallback.reason, operation, now),
    )


OF_TASKS = (
    "SELECT k.task_id::text, f.reason, f.model, f.preferred, f.created_at FROM unnest(%s::uuid[]) AS k(task_id)"
    " JOIN LATERAL (SELECT r.reason, r.model, r.preferred, r.created_at FROM hub.review2_fallback r"
    " WHERE r.task_id = k.task_id ORDER BY r.created_at DESC, r.id DESC LIMIT 1) f ON true"
)
"""The newest fallback of each of a set of tasks, one statement: per task one probe of the index
`review2_fallback_task` (task, newest first) that stops at its first row, whatever the length of the task's history
(ADR-1191)."""


def of_tasks(connection: Connection, tasks: Iterable[UUID | str]) -> dict[str, dict[str, str]]:
    """`review2_fallbacks` of the device state (module docstring): per task of `tasks` that has a fallback, its
    newest reason, the model Review 2 ran on instead and the preferred model; none for a task without one."""
    wanted = sorted({str(task) for task in tasks})
    if not wanted:
        return {}
    rows = connection.execute(OF_TASKS, (wanted,)).fetchall()
    return {
        str(row[0]): {"reason": str(row[1]), "model": str(row[2]), "preferred": str(row[3]), "at": row[4].isoformat()}
        for row in rows
    }


FALLBACK_OF_PULLS = (
    "SELECT DISTINCT ON (ct.repo_id, ct.number) ct.repo_id, ct.number, f.model FROM hub.core_pull_task ct"
    " JOIN unnest(%s::uuid[], %s::int[]) AS k(repo_id, number) ON ct.repo_id = k.repo_id AND ct.number = k.number"
    " JOIN LATERAL (SELECT r.model, r.created_at FROM hub.review2_fallback r WHERE r.task_id = ct.task_id"
    " ORDER BY r.created_at DESC, r.id DESC LIMIT 1) f ON true"
    " ORDER BY ct.repo_id, ct.number, f.created_at DESC"
)
"""The pull requests of a set one of whose tasks has a fallback, with the model of the newest one: the links of each
over the index `core_pull_task_pull` and the newest row of each linked task by `review2_fallback_task` (ADR-1191)."""


def models_of_pulls(connection: Connection, pulls: Iterable[tuple[UUID, int]]) -> dict[tuple[UUID, int], str]:
    """Per pull request of `pulls` (`(repo_id, number)`) one of whose tasks - any task linked to it, whichever reports
    or writes for it - has a fallback (module docstring), the model a Review 2 of it may name beside the preferred one:
    the model of the newest such fallback."""
    wanted = sorted({(UUID(str(repo)), int(number)) for repo, number in pulls})
    if not wanted:
        return {}
    rows = connection.execute(
        FALLBACK_OF_PULLS, ([repo for repo, _ in wanted], [number for _, number in wanted])
    ).fetchall()
    return {(UUID(str(row[0])), int(row[1])): str(row[2]) for row in rows}


def for_pulls(connection: Connection, pulls: Iterable[tuple[UUID, int]]) -> frozenset[tuple[UUID, int]]:
    """The pull requests of `pulls` (`(repo_id, number)`) one of whose tasks has a fallback (`models_of_pulls`): a
    Review 2 of the base's `review2_model` counts for them beside the preferred model."""
    return frozenset(models_of_pulls(connection, pulls))


def for_pull(connection: Connection, repo_id: UUID, number: int) -> bool:
    """Whether one of the tasks of the pull request has a fallback (`for_pulls` of one)."""
    return (repo_id, number) in for_pulls(connection, [(repo_id, number)])
