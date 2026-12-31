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
  `working`; a task that starts or waits is not active, ADR-4759). The counts are the hub's over the whole table, never
  over a page of a list.
- `by_work_state` (contracts/changes/DFX-WORK-STATES.md): those open tasks per task state of the design DFX Work, read
  from their attention record with the mapping of `by_work_state` of the counters (`work_state_clause`, the records
  `agent_hub.attention.derive.work_state_of` gives each state); a task without a record yet counts in none, so they
  add up to `open` at most.
- Order: the most open tasks first, then the person's ID; at most `PEOPLE_MAX` people, `complete` false when there
  are more.
- `members` (only on `GET /v1/orgs/{org}/tasks/counts`, `agent_hub.events.chosen`): only the figures of these people,
  one entry for each, so a table that shows them counts nothing itself. A person without an open task in the counted
  workgroups has zeros, also an ID the hub does not know or that belongs to no member: the answer never tells which.
  They are counted from every person, never from the first `PEOPLE_MAX`, so `complete` is always true. Refused with a
  person, a topic, `mine`, a query or a group: those read every task, not the counts the hub keeps.
"""

from __future__ import annotations

from collections.abc import Sequence
from typing import Any
from uuid import UUID

import psycopg

from agent_hub.attention.derive import WORK_STATES
from agent_hub.attention.read import work_state_clause
from agent_hub.sessions.derive import WORKING
from agent_hub.tasks.fields import COMPLETED, STATUSES

Connection = psycopg.Connection[Any]
Condition = tuple[list[str], list[Any]]

OPEN_STATUSES = tuple(status for status in STATUSES if status != COMPLETED)
"""The statuses of an open task: `todo` and `inProgress`."""
ACTIVE_STATES = (WORKING,)
"""The states of a task whose agent works now; a start is a wait (ADR-4759)."""
PEOPLE_MAX = 200
"""The people one answer names at most (`complete` says whether those are all)."""
_SUBJECT = "coalesce(t.assignee_id, t.owner_id)"
PERSON_SQL = f"coalesce((SELECT g.user_id FROM hub.agent g WHERE g.id = {_SUBJECT}), {_SUBJECT})"
"""The responsible person of the task `t` (module docstring): its person, else its owner, an agent read as its user."""
_STATES = [work_state_clause(state, "w") for state in WORK_STATES]
_PER_STATE = "".join(f", count(*) FILTER (WHERE {condition}) AS c{i}" for i, (condition, _) in enumerate(_STATES))
_SUMS = "".join(f", sum(s.c{i})::bigint AS c{i}" for i in range(len(_STATES)))
_PER_PERSON = (
    "SELECT coalesce((SELECT g.user_id FROM hub.agent g WHERE g.id = s.subject), s.subject) AS person,"
    f" sum(s.n)::bigint AS n, sum(s.active)::bigint AS active{_SUMS} FROM (SELECT {_SUBJECT} AS subject, count(*) AS n,"
    f" count(*) FILTER (WHERE t.state = ANY(%s)) AS active{_PER_STATE}"
    " FROM hub.task t LEFT JOIN hub.task_attention w ON w.task_id = t.id WHERE {conditions} GROUP BY subject) s"
    " GROUP BY person"
)
PEOPLE_SQL = f"{_PER_PERSON} ORDER BY n DESC, person ASC LIMIT %s"
"""The statement of `count_people` (`{conditions}`: its conditions over `hub.task t`): the open tasks counted per
subject - the task's person, else its owner - with their attention record (alias `w`) per task state, then the
subjects summed per responsible person (`PERSON_SQL`'s rule: an agent read as its user). The agent is looked up once
per subject, not once per task: a lookup per task made the planner's estimate pass `jit_above_cost`, and the JIT
compilation and the per-task lookups doubled the statement's time at 100,000 tasks (inventory M56, ADR-1191)."""
_NAMED = ", ".join(("q.person", "q.n", "q.active", *(f"q.c{i}" for i in range(len(_STATES)))))
CHOSEN_SQL = f"SELECT {_NAMED} FROM ({_PER_PERSON}) q WHERE q.person = ANY(%s)"
"""The same counts of the people of `members` alone."""


def count_people(
    connection: Connection,
    wgs: list[UUID],
    *,
    state: str | None,
    clauses: Condition,
    where: Condition = ([], []),
    chosen: Sequence[UUID] | None = None,
) -> dict[str, Any]:
    """`people` of the counters over the workgroups `wgs` (the caller checked that it reads each): `clauses` are the
    conditions of the request's ticket filters (`agent_hub.tasks.read.TicketFilter.clauses`), `where` the condition
    of its query, `chosen` the people of `members` (module docstring)."""
    conditions = ["t.wg_id = ANY(%s)", "t.status = ANY(%s)", *where[0], *clauses[0]]
    params: list[Any] = [wgs, list(OPEN_STATUSES), *where[1], *clauses[1]]
    if state is not None:
        conditions.append("t.state = %s")
        params.append(state)
    found = connection.execute(
        (PEOPLE_SQL if chosen is None else CHOSEN_SQL).replace("{conditions}", " AND ".join(conditions)),
        [
            list(ACTIVE_STATES),
            *(value for _, values in _STATES for value in values),
            *params,
            PEOPLE_MAX + 1 if chosen is None else list(chosen),
        ],
    ).fetchall()
    rows = [(row[0], int(row[1]), int(row[2]), tuple(int(count) for count in row[3:])) for row in found]
    return answer(rows, chosen)


def answer(
    found: Sequence[tuple[Any, int, int, Sequence[int]]], chosen: Sequence[UUID] | None = None
) -> dict[str, Any]:
    """`people` of the answer from rows `(person, open, active, per task state)` in their order (module docstring):
    those of `count_people`, or of the counts the hub keeps (`agent_hub.tasks.kept.counted_people`), which hold every
    person and are cut here. With `chosen` (`members`) one entry for each of these people instead, in the same order,
    with zeros for one `found` does not hold."""
    if chosen is not None:
        held = {UUID(str(row[0])): row for row in found}
        none = (0, 0, (0,) * len(WORK_STATES))
        named = [(person, *(held[person][1:] if person in held else none)) for person in chosen]
        found = sorted(named, key=lambda row: (-row[1], str(row[0])))
    most = PEOPLE_MAX if chosen is None else len(found)
    return {
        "items": [
            {
                "person_id": str(row[0]),
                "open": int(row[1]),
                "active": int(row[2]),
                "by_work_state": {state: int(count) for state, count in zip(WORK_STATES, row[3], strict=True)},
            }
            for row in found[:most]
        ],
        "complete": len(found) <= most,
    }
