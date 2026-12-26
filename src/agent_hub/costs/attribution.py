"""The person responsible for a task's costs (ADR-1010 section 3), computed by the hub at read time.

Every task belongs to exactly one person, from stored data only (a change of the assignee moves the task's costs at
the next read; nothing that can change is copied):

1. the assignee (`task.assignee_id`);
2. else the person who opened the task: for a task captured by `person.request` or `task.capture`
   (`task.request_operation_id` set) its owner, for every other task the author of its first `task.meta` written by a
   user or an agent, in the receipt order of the task's own workgroup (`scope_seq`; the creator rule of
   ADR-715, `agent_hub.sessions.starts`). That author never changes and is kept with the task (`task.opener_id`,
   migration `20261226141110_task_opener`): written when the task is created, for older tasks by the job
   `costs.openers` (`agent_hub.costs.openers`). A task without it has its event looked up;
3. else the task's owner (`task.owner_id`, never null) - so there is no group "unknown".

Each of the three is taken as the person it acts for (`responsible`, `agent_hub.agents.store.acting_user`): an agent
with a person is that person; an account of an agent alone (ADR-071, no person behind it) stays that account. The real
charges without a task belong to no person (`agent_hub.costs.read`).
"""

from __future__ import annotations


def first_meta(task: str, wg: str) -> str:
    """SQL: the author of the first `task.meta` by a user or an agent of the task `task` in its workgroup `wg` (both
    SQL, module docstring, rule 2); null without one."""
    return (
        f"(SELECT e.author_id FROM hub.event e WHERE e.task_id = {task} AND e.scope_id = {wg} AND e.kind = 'task.meta'"
        " AND e.author_kind IN ('user', 'agent') ORDER BY e.scope_seq LIMIT 1)"
    )


PRINCIPAL = (
    "coalesce(t.assignee_id, CASE WHEN t.request_operation_id IS NULL THEN"
    f" coalesce(t.opener_id, {first_meta('t.id', 't.wg_id')}) END, t.owner_id)"
)
"""SQL over the task row `t`: the user or agent the three rules name (module docstring)."""


def responsible(tasks: str, columns: str) -> str:
    """SQL, a subquery in parentheses: the rows of `tasks` (a FROM item with the task row `t`, possibly with a
    condition) with `columns` and the responsible person `user_id` (module docstring). The principal is computed once
    per row (`OFFSET 0` keeps the planner from copying the rules into every place that reads it), and its person is
    joined, not looked up per row: a subquery per task took 10 ms more for 18 400 tasks."""
    return (
        f"(SELECT p.*, coalesce(a.user_id, p.principal) AS user_id FROM (SELECT {columns}, {PRINCIPAL} AS principal"
        f" FROM {tasks} OFFSET 0) p LEFT JOIN hub.agent a ON a.id = p.principal)"
    )
