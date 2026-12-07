"""The rows of the user's hosted orchestrators in SQL (ADR-432 section 7; migration
0088_hosted_orchestrator_tasks), without imports, so the key
resolution (`agents.keys`) uses them as well as `agents.hosted`.

`hub.hosted_orchestrator_task` holds one row per hosted orchestrator with its number (one per user since ADR-763;
users who got several before keep them). The table of 0053
(`hub.hosted_orchestrator`, one row per user) names the user's hosted orchestrator for the hub code of the previous
release; a row there that is missing in the new table was written by that code during the rollout and counts as well:
it is a hosted orchestrator of the user (so `hosted.check_new` refuses another one), without a number (`hosted.view`
names it with the number 1).
"""

ROWS = (
    "(SELECT task_id, user_id, created_at, number FROM hub.hosted_orchestrator_task"
    " UNION ALL SELECT o.task_id, o.user_id, o.created_at, NULL::integer FROM hub.hosted_orchestrator o"
    " WHERE NOT EXISTS (SELECT 1 FROM hub.hosted_orchestrator_task n WHERE n.task_id = o.task_id))"
)
"""`(task_id, user_id, created_at, number)` of every hosted orchestrator; `number` null for a row of the rollout."""
