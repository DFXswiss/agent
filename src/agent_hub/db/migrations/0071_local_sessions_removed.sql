-- 0071_local_sessions_removed: the local session of KONZEPT E-47 is removed (ADR-484; 02-data-model.md section 2.4).
--
-- The hub no longer takes a local session: no `POST /v1/tasks` with `local_session`, no
-- `POST /v1/sessions/<session>/local` or `/input`, no job `localsessions.unreachable`. A local session that is still
-- live here would wait forever, so it ends `failed` with the reason `local_session_removed` (a transition of the hub),
-- which the task, the browser and the agent tool name in words. Its task fails with the same reason when that session
-- is its newest main session and nothing else works in it; a prompt starts the task again on the platform.
--
-- The ended local sessions keep their rows, transitions and events: the columns `local_session`, `local_seen_at` and
-- `local_control` of 0050_local_sessions and 0065_local_sessions_without_device stay as history (nothing writes them
-- any more), so the previous hub code also runs on this schema during the rollout.

INSERT INTO hub.session_transition (session_id, seq, state, reason, at, received_at, reported_by)
SELECT s.id, (SELECT COALESCE(MAX(t.seq), 0) + 1 FROM hub.session_transition t WHERE t.session_id = s.id), 'failed',
       'local_session_removed', now(), now(), NULL
  FROM hub.session s
 WHERE s.local_session AND s.state NOT IN ('stopped', 'failed');

UPDATE hub.session SET state = 'failed', state_reason = 'local_session_removed', ended_at = now(), local_control = NULL
 WHERE local_session AND state NOT IN ('stopped', 'failed');

-- Their tasks: a task that is not closed, whose newest main session is such a session and in which nothing else
-- works is `failed` with the session's reason, as the hub derives it (`agent_hub.sessions.derive.task_state`).
INSERT INTO hub.task_transition (task_id, seq, state, reason, at, by_id)
SELECT t.id, (SELECT COALESCE(MAX(x.seq), 0) + 1 FROM hub.task_transition x WHERE x.task_id = t.id), 'failed',
       'local_session_removed', now(), NULL
  FROM hub.task t
 WHERE t.state NOT IN ('failed', 'closed')
   AND EXISTS (SELECT 1 FROM hub.session m
                WHERE m.id = (SELECT n.id FROM hub.session n WHERE n.task_id = t.id AND n.depth = 0
                               ORDER BY n.created_at DESC, n.id DESC LIMIT 1)
                  AND m.local_session AND m.state_reason = 'local_session_removed')
   AND NOT EXISTS (SELECT 1 FROM hub.session w WHERE w.task_id = t.id AND w.state = 'working');

UPDATE hub.task t SET state = 'failed', state_reason = 'local_session_removed', state_at = now()
 WHERE t.state NOT IN ('failed', 'closed')
   AND EXISTS (SELECT 1 FROM hub.session m
                WHERE m.id = (SELECT n.id FROM hub.session n WHERE n.task_id = t.id AND n.depth = 0
                               ORDER BY n.created_at DESC, n.id DESC LIMIT 1)
                  AND m.local_session AND m.state_reason = 'local_session_removed')
   AND NOT EXISTS (SELECT 1 FROM hub.session w WHERE w.task_id = t.id AND w.state = 'working');

-- The attention record of every task with such a session is derived again by the job `attention.backfill`
-- (`agent_hub.attention.jobs`), which derives the record of every task that has none.
DELETE FROM hub.task_attention a
 WHERE EXISTS (SELECT 1 FROM hub.session s
                WHERE s.task_id = a.task_id AND s.local_session AND s.state_reason = 'local_session_removed');
