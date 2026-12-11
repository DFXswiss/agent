-- 20261211110549_task_meta_newest: the newest task.meta event of a task through an index (ADR-930)
--
-- `GET /v1/me/pr-involvement` (`agent_hub.contexts.who`) sends each named task's newest `task.meta` event. Without
-- this index the newest one is found through `event_task (task_id, scope_seq)` by walking back over every later event
-- of the task, which grows with a long-running task; with it the lookup is one probe per task, like
-- `event_task_agent_name` of 0037_main_agents for the agent's name. The task rows' `meta_event_id`
-- (`agent_hub.sessions.rows.TASK_COLUMNS`) use it as well.

CREATE INDEX event_task_meta ON hub.event (task_id, scope_seq DESC) WHERE kind = 'task.meta';
