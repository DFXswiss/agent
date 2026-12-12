"""The open tasks of the task dashboard per responsible person (06-web.md section 5.1a): `people` of the answer of
`GET /v1/orgs/{org}/tasks/counts` and `GET /v1/me/tasks/counts` to a request with `people=1` (only while the feature
`work_management` is on, `agent_hub.tasks.routes.COUNT_PARAMETERS`).

- The responsible person of a task is its person (`assignee_id`) when it has one, else the person who opened it
  (`owner_id`: the user of the request of `POST /v1/tasks` or of the person request that captured it - a request of an
  agent acts as its user, `agent_hub.agents.keys`). An ID that names an agent of `hub.agent` counts for that agent's
  user (`PERSON_SQL`), as "My tasks" of the task list does (`agent_hub.tasks.read.MINE_SQL`). A task always has
  an owner, so every task has a responsible person: there is no group without one. The hub never reads who signed the
  task's `task.meta`: a task a person request captured (only a device signed its `task.meta`) counts for its owner once
  its person is cleared, and the web client attributes such a row to the same owner.
- `open`: the tasks of the person among the counted workgroups that match every filter of the request (state, status,
  urgency, person, topic, overview or situation, "My tasks" and the query) and whose status is `todo` or
  `inProgress` - the open tasks, as `by_status` counts them; `active`: those of them whose agent works now (state
  `starting` or `working`). The counts are the hub's over the whole table, never over a page of a list.
- Order: the most open tasks first, then the person's ID; at most `PEOPLE_MAX` people, `complete` false when there
  are more.
"""

from __future__ import annotations

from typing import Any
from uuid import UUID

import psycopg

from agent_hub.sessions.derive import STARTING, WORKING
from agent_hub.tasks.fields import COMPLETED, STATUSES

Connection = psycopg.Connection[Any]
Condition = tuple[list[str], list[Any]]

OPEN_STATUSES = tuple(status for status in STATUSES if status != COMPLETED)
"""The statuses of an open task: `todo` and `inProgress`."""
ACTIVE_STATES = (STARTING, WORKING)
"""The states of a task whose agent works now."""
PEOPLE_MAX = 200
"""The people one answer names at most (`complete` says whether those are all)."""
_SUBJECT = "coalesce(t.assignee_id, t.owner_id)"
PERSON_SQL = f"coalesce((SELECT g.user_id FROM hub.agent g WHERE g.id = {_SUBJECT}), {_SUBJECT})"
"""The responsible person of the task `t` (module docstring): its person, else its owner, an agent read as its user."""


def count_people(
    connection: Connection,
    wgs: list[UUID],
    *,
    state: str | None,
    clauses: Condition,
    where: Condition = ([], []),
) -> dict[str, Any]:
    """`people` of the counters over the workgroups `wgs` (the caller checked that it reads each): `clauses` are the
    conditions of the request's ticket filters (`agent_hub.tasks.read.TicketFilter.clauses`), `where` the condition
    of its query (module docstring)."""
    conditions = ["t.wg_id = ANY(%s)", "t.status = ANY(%s)", *where[0], *clauses[0]]
    params: list[Any] = [wgs, list(OPEN_STATUSES), *where[1], *clauses[1]]
    if state is not None:
        conditions.append("t.state = %s")
        params.append(state)
    found = connection.execute(
        f"SELECT {PERSON_SQL} AS person, count(*) AS n, count(*) FILTER (WHERE t.state = ANY(%s))"
        f" FROM hub.task t WHERE {' AND '.join(conditions)} GROUP BY person ORDER BY n DESC, person ASC LIMIT %s",
        [list(ACTIVE_STATES), *params, PEOPLE_MAX + 1],
    ).fetchall()
    return {
        "items": [
            {"person_id": str(person), "open": int(count), "active": int(active)}
            for person, count, active in found[:PEOPLE_MAX]
        ],
        "complete": len(found) <= PEOPLE_MAX,
    }
