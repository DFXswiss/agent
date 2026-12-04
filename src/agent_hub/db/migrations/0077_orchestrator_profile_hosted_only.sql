-- 0077_orchestrator_profile_hosted_only: the built-in profile `orchestrator` belongs only to a task created as a hosted
-- orchestrator (ADR-320 section 3; 03-api.md section 4.13).
--
-- From this hub on, only the creation of a hosted orchestrator gives a task that snapshot, and the snapshot alone
-- decides the lock of the task's profile (`hosted.locked`) and the hub's limit of the agents of its sessions
-- (`keys.resolve_agent`). A previous hub let a writer assign the built-in `orchestrator` to any task. Such a task's
-- snapshot is cleared here (no profile: every right, the state before that assignment), so it is neither locked nor
-- read as a hosted orchestrator; its writers can choose another profile.
--
-- A task counts as created as a hosted orchestrator when its `task.create` audit row carries `orchestrator: true`
-- (written in the creating transaction since 0053_hosted_orchestrator; the audit is never shortened, so this source
-- is complete, while `hub.hosted_orchestrator` keeps only each user's newest hosted task) or when it is named by
-- `hub.hosted_orchestrator`. Those tasks keep their snapshot.

UPDATE hub.task t SET agent_profile = NULL
 WHERE t.agent_profile->>'name' = 'orchestrator'
   AND NOT EXISTS (SELECT 1 FROM hub.audit a
                    WHERE a.task_id = t.id AND a.action = 'task.create' AND a.result = 'ok'
                      AND a.detail->>'orchestrator' = 'true')
   AND NOT EXISTS (SELECT 1 FROM hub.hosted_orchestrator h WHERE h.task_id = t.id);
