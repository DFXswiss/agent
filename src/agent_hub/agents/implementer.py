"""The agent program of the implementer of a task, which its Review 1 runs too (KONZEPT E-104, ADR-4487).

The implementer and Review 1 of a pull request always run the same agent program. A `subagent.request` with the rights
profile `review` that names no model is a Review 1: Review 2 always names its model (ADR-1882). Its child runs the
program of the implementer and takes no part in the choice among the programs (`agent_hub.agents.choice.for_child`),
which could give it the other one.

- **Only a task whose program the hub chose** can have an implementer on another program than its own: every subagent of
  a task whose program was named runs that program (ADR-1027 section 5), so its reviewer does as well.
- **The implementer** (`program_of`) is the session of the task that pushed last (`github.push`): the operations of the
  task say it at once, while the involvement of a pull request is reported later. A reviewer never pushes, its rights
  profile refuses it. Without a push among the newest `NEWEST` operations it is the requesting session itself.
- **The hub cannot tell which pull request a review is for**: a registration names no parameters. In a task whose
  implementers run both programs, the last push decides for all of them. A named model is no way around it: check H4b
  judges it by the task's program and refuses one of the other.
- **The child** runs its task's program (`TASKS`) or gets a combination of its own with the other program and the access
  kind of the task (`agent_hub.agents.choice.on_program`). It waits for a device of that program instead of changing to
  the other one, and so does its next attempt (`agent_hub.sessions.child_retry`).
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any
from uuid import UUID

import psycopg

from agent_hub.agents.review_child import PROFILE

Connection = psycopg.Connection[Any]
NEWEST = 1000
"""How many of a task's newest operations are read for its last push: the index `operation_task` gives them in their
order, so the statement stays bounded in a task of any age (ADR-1191)."""
PROGRAM_SQL = (
    "SELECT COALESCE(sc.agent_program, tc.agent_program) FROM hub.session s"
    " JOIN hub.task_combination tc ON tc.task_id = s.task_id"
    " LEFT JOIN hub.session_combination sc ON sc.session_id = s.id"
    " WHERE s.id = COALESCE((SELECT o.session_id FROM (SELECT session_id, type, state, created_at, id"
    " FROM hub.operation WHERE task_id = %(task)s ORDER BY created_at DESC, id DESC LIMIT %(newest)s) o"
    " WHERE o.type = 'github.push' AND o.state IN ('accepted', 'executing', 'succeeded')"
    " ORDER BY o.created_at DESC, o.id DESC LIMIT 1), %(asking)s)"
)
"""The program of the session that pushed last, else of the requesting one: its own combination before the task's."""


@dataclass(frozen=True)
class OnTask:
    """The Review 1 runs its task's own program: nothing is stored for it, and the hub chooses no other one."""


TASKS = OnTask()


def names_none(profile: str | None, model: object) -> bool:
    """The request is a Review 1 without a model (module docstring)."""
    return profile == PROFILE and model is None


def program_of(connection: Connection, task: UUID, asking: UUID) -> str:
    """The agent program of the implementer of the pinned task `task` for a request of its session `asking`."""
    values = {"task": task, "newest": NEWEST, "asking": asking}
    row = connection.execute(PROGRAM_SQL, values).fetchone()
    assert row is not None  # both sessions are of the task, and the caller read its pin
    return str(row[0])
