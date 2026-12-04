-- 0077_orchestrator_profile_hosted_only: the built-in profile `orchestrator` belongs only to a task created as a hosted
-- orchestrator (ADR-320 section 3; 03-api.md section 4.13).
--
-- From this hub on, only the creation of a hosted orchestrator gives a task that snapshot, and the snapshot alone
-- decides the lock of the task's profile (`hosted.locked`) and the hub's limit of the agents of its sessions
-- (`keys.resolve_agent`). A previous hub let a writer assign the built-in `orchestrator` to any task. Such a task's
-- snapshot is renamed here to `orchestrator_assigned` with the same operation types (none) and the same read reach, so
-- the task is no wider than its writer chose, is neither locked nor read as a hosted orchestrator, and its writers can
-- change the profile through `PUT /v1/tasks/{{task}}/agent-profile` as for any other profile. A snapshot need not
-- resolve to a definition; the name is not reserved and matches the profile name rule.
--
-- A task counts as created as a hosted orchestrator when its `task.create` audit row carries `orchestrator: true`
-- (written in the creating transaction since 0053_hosted_orchestrator; the audit is never shortened, so this source
-- is complete, while `hub.hosted_orchestrator` keeps only each user's newest hosted task) or when it is named by
-- `hub.hosted_orchestrator`. Those tasks keep their snapshot.
--
-- No audit row is written here: migrations are plain SQL, and a row of the audit chain needs its hash over the
-- previous one, which only `agent_hub.audit.chain.append_audit` computes under its lock; a second implementation of
-- that hash in SQL would be a second mechanism for it. The rename keeps every right as it was, so no right changes.

UPDATE hub.task t
   SET agent_profile = jsonb_build_object('name', 'orchestrator_assigned', 'operations', t.agent_profile->'operations',
                                          'reads', t.agent_profile->'reads')
 WHERE t.agent_profile->>'name' = 'orchestrator'
   AND NOT EXISTS (SELECT 1 FROM hub.audit a
                    WHERE a.task_id = t.id AND a.action = 'task.create' AND a.result = 'ok'
                      AND a.detail->>'orchestrator' = 'true')
   AND NOT EXISTS (SELECT 1 FROM hub.hosted_orchestrator h WHERE h.task_id = t.id);
