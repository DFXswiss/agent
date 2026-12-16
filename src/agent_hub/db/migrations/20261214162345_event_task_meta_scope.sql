-- 20261214162345_event_task_meta_scope: the first task.meta of a task in its workgroup found by one index scan (the responsible person of the cost monitoring and the AI value overview)
-- requires: 20261211110549_task_meta_newest
--
-- The responsible person of a task without an assignee (`agent_hub.costs.attribution.FIRST_META`, ADR-1010 section 3)
-- is the author of the task's first `task.meta` event in the task's workgroup (`task_id`, `scope_id`, `kind`, ordered
-- by `scope_seq`). With the statistics of a large workgroup the planner answered that lookup with a BitmapAnd of
-- `event_task_meta (task_id, scope_seq DESC)` and `event_pkey (scope_id, scope_seq)`, which reads every event of the
-- workgroup each time: about 5 ms per task, 1.2 s per statement of `GET /v1/orgs/{{org}}/costs/value` on the volume
-- data set (183 000 events, 117 such lookups per statement, ADR-1164). This index holds all three conditions and the
-- order, so the lookup is one probe per task (the whole answer 36 ms instead of 3.5 s on the same data).

CREATE INDEX event_task_meta_scope ON hub.event (task_id, scope_id, scope_seq) WHERE kind = 'task.meta';
