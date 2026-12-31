"""What of a task still waits, read from what is pending and never from the task's stored state (KONZEPT E-106: a wait is
not an end). Every rule that closes a task reads it with the undelivered prompts through
`agent_hub.tasks.completion.waits_sent`; `agent_hub.tasks.obligations._HUB_CLEAN` and the wake for open to-dos
(`agent_hub.supervision.todos`) read the two expressions in their own statements.

`pending_sql` answers the first of these words that holds, NULL when nothing waits:

- `operation`: an operation of the task is `accepted` or `executing`: a test run that waits for its VM or runs, a
  subagent that was ordered and has no session yet, a wait for checks, one GitHub's quota holds. One of an ended
  session counts too: nothing says that its machine stopped. Only the agent's own report that its task is done
  (`task.complete`) is none: it names the end, and no work follows it;
- `model_provider`: the last turn of a live session, subagents included, was refused by the model provider and no turn
  followed (`agent_hub.sessions.derive.model_stop_sql`): a retry is due, or a person has to act;
- `quota`: a live session waits for model quota or is held by the urgency rule (`hub.session.wait_until`).

`silent_sql` says that the device of a live session is offline or retired, as `agent_hub.sessions.derive.works_sql`
reads it: whether something still runs there is unknown.

Each part is a scalar subquery of one row and no `EXISTS`: in a statement over many tasks the planner may answer an
`EXISTS` from one scan of the whole table (ADR-1191), while a scalar one is looked up per task.

The sessions that run or start are `agent_hub.tasks.completion.RUNNING`, which each caller reads itself, and a wait for a
person is the attention record's (`agent_hub.attention.derive`).
"""

from __future__ import annotations

from agent_hub.sessions.derive import FINAL, RUNNING_OPERATIONS, model_stop_sql

OPERATION, MODEL_PROVIDER, QUOTA, SILENT = "operation", "model_provider", "quota", "device_silent"
REPORT = "task.complete"
"""The operation with which a main session books its own task as done (`agent_hub.tasks.completion.COMPLETE_TYPE`)."""
_ENDED = ", ".join(f"'{state}'" for state in sorted(FINAL))
_RUNS = ", ".join(f"'{state}'" for state in RUNNING_OPERATIONS)


def pending_sql(task: str) -> str:
    """SQL, a word or NULL (module docstring), for the task whose ID is the SQL expression `task`: lookups by the task in
    the caller's statement. The operation is one row in the order of the partial index `operation_task_running`, whose
    predicate names the same literal states, as `works_sql` reads it."""
    return (
        f"CASE WHEN (SELECT true FROM hub.operation po WHERE po.task_id = {task} AND po.state IN ({_RUNS})"
        f" AND po.type <> '{REPORT}' ORDER BY po.created_at DESC, po.id DESC LIMIT 1) IS NOT NULL THEN '{OPERATION}'"
        f" WHEN (SELECT true FROM {model_stop_sql(task)} ps LIMIT 1) IS NOT NULL THEN '{MODEL_PROVIDER}'"
        f" WHEN (SELECT true FROM hub.session pq WHERE pq.task_id = {task} AND pq.state NOT IN ({_ENDED})"
        f" AND pq.wait_until IS NOT NULL LIMIT 1) IS NOT NULL THEN '{QUOTA}' END"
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
        "((SELECT true FROM hub.session pl JOIN hub.device pd ON pd.id = pl.device_id"
        f" WHERE pl.task_id = {task} AND pl.state NOT IN ({_ENDED}) AND {away} LIMIT 1) IS NOT NULL)"
    )


def waits_sql(task: str) -> str:
    """SQL, a word or NULL: `pending_sql`, then `SILENT` for a silent device (`silent_sql`)."""
    return f"COALESCE({pending_sql(task)}, CASE WHEN {silent_sql(task)} THEN '{SILENT}' END)"
