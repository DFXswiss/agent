"""What of a task still waits, read from what is pending and never from the task's stored state (KONZEPT E-106: a wait is
not an end). The rules that close a task from the hub's own facts read it - `agent_hub.tasks.delivered` and
`agent_hub.tasks.obligations._HUB_CLEAN` -, and so does the wake for open to-dos (`agent_hub.supervision.todos`).

`pending_sql` answers the first of these words that holds, NULL when nothing waits:

- `operation`: an operation of the task is `accepted` or `executing`: a test run that waits for its VM or runs, a
  subagent that was ordered and has no session yet, a wait for checks, one GitHub's quota holds. One of an ended
  session counts too: nothing says that its machine stopped;
- `model_provider`: the last turn of a live session, subagents included, was refused by the model provider and no turn
  followed (`agent_hub.sessions.derive.model_stop_sql`): a retry is due, or a person has to act;
- `quota`: a live session waits for model quota or is held by the urgency rule (`hub.session.wait_until`).

`silent_sql` says that the device of a live session is offline or retired, as `agent_hub.sessions.derive.works_sql`
reads it: whether something still runs there is unknown.

The sessions that run or start are `agent_hub.tasks.completion.RUNNING`, which each caller reads itself, and a wait for a
person is the attention record's (`agent_hub.attention.derive`).
"""

from __future__ import annotations

from agent_hub.sessions.derive import FINAL, RUNNING_OPERATIONS, model_stop_sql

OPERATION, MODEL_PROVIDER, QUOTA, SILENT = "operation", "model_provider", "quota", "device_silent"
_ENDED = ", ".join(f"'{state}'" for state in sorted(FINAL))
_RUNS = ", ".join(f"'{state}'" for state in RUNNING_OPERATIONS)


def pending_sql(task: str) -> str:
    """SQL, a word or NULL (module docstring), for the task whose ID is the SQL expression `task`: lookups by the task in
    the caller's statement. The operation is one row in the order of the partial index `operation_task_running`, whose
    predicate names the same literal states, as `works_sql` reads it."""
    return (
        f"CASE WHEN (SELECT true FROM hub.operation po WHERE po.task_id = {task} AND po.state IN ({_RUNS})"
        f" ORDER BY po.created_at DESC, po.id DESC LIMIT 1) IS NOT NULL THEN '{OPERATION}'"
        f" WHEN EXISTS (SELECT 1 FROM {model_stop_sql(task)} ps) THEN '{MODEL_PROVIDER}'"
        f" WHEN EXISTS (SELECT 1 FROM hub.session pq WHERE pq.task_id = {task} AND pq.state NOT IN ({_ENDED})"
        f" AND pq.wait_until IS NOT NULL) THEN '{QUOTA}' END"
    )


def silent_sql(task: str, *, retired: bool = True) -> str:
    """SQL, a boolean: the device of a live session of the task is offline or, with `retired`, retired (module
    docstring). Without `retired` only a device that may come back counts."""
    away = (
        "(pd.offline_since IS NOT NULL OR pd.retired_at IS NOT NULL)"
        if retired
        else "pd.offline_since IS NOT NULL AND pd.retired_at IS NULL"
    )
    return (
        "EXISTS (SELECT 1 FROM hub.session pl JOIN hub.device pd ON pd.id = pl.device_id"
        f" WHERE pl.task_id = {task} AND pl.state NOT IN ({_ENDED}) AND {away})"
    )
