"""The person responsible for a task's costs (ADR-1010 section 3), computed by the hub at read time.

Every task belongs to exactly one person, from stored data only (a change of the assignee moves the task's costs at
the next read; nothing is copied):

1. the assignee (`task.assignee_id`);
2. else the person who opened the task: for a task captured by `person.request` (`task.request_operation_id` set) its
   owner, for every other task the author of its first `task.meta` written by a user or an agent, in the receipt order
   of the task's own workgroup (`scope_seq`; the creator rule of ADR-715, `agent_hub.sessions.starts`);
3. else the task's owner (`task.owner_id`, never null) - so there is no group "unknown".

Each of the three is taken as the person it acts for (`acting`, `agent_hub.agents.store.acting_user`): an agent with
a person is that person; an account of an agent alone (ADR-071, no person behind it) stays that account. The real
charges without a task belong to no person (`agent_hub.costs.read`).
"""

from __future__ import annotations


def acting(principal: str) -> str:
    """SQL: the person the principal (an SQL expression of a user or agent ID, possibly null) acts for."""
    return f"coalesce((SELECT a.user_id FROM hub.agent a WHERE a.id = {principal}), {principal})"


FIRST_META = (
    "(SELECT e.author_id FROM hub.event e WHERE e.task_id = t.id AND e.scope_id = t.wg_id AND e.kind = 'task.meta'"
    " AND e.author_kind IN ('user', 'agent') ORDER BY e.scope_seq LIMIT 1)"
)
"""SQL over the task row `t`: the author of its first `task.meta` by a user or an agent (module docstring, rule 2)."""

RESPONSIBLE = (
    f"(SELECT {acting('p.id')} FROM (SELECT coalesce(t.assignee_id,"
    f" CASE WHEN t.request_operation_id IS NULL THEN {FIRST_META} END, t.owner_id) AS id OFFSET 0) p)"
)
"""SQL over the task row `t`: the responsible person (module docstring). The three rules name one principal, whose
person is looked up once per task; `OFFSET 0` keeps the planner from copying the rules into every place that reads
it."""
