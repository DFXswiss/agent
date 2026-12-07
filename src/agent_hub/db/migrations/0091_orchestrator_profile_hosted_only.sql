-- 0091_orchestrator_profile_hosted_only: the built-in profile `orchestrator` belongs exactly to the tasks created as a
-- hosted orchestrator (ADR-320 section 3; 03-api.md section 4.13).
--
-- From this hub on, only the creation of a hosted orchestrator gives a task that snapshot, and the snapshot alone
-- decides the lock of the task's profile (`hosted.locked`) and the hub's limit of the agents of its sessions
-- (`keys.resolve_agent`). This migration brings the stored snapshots in line with that rule in two steps (decision of
-- this change, ADR-320 section 3):
--
-- 1. A task not created as a hosted orchestrator with the snapshot `orchestrator`, and a child session of such a task
--    with that snapshot (`hub.session.agent_profile`), gets it renamed to `orchestrator_assigned`. A snapshot need not
--    resolve to a definition; the name is not reserved and matches the profile name rule. What the rename keeps: the
--    operation types of the snapshot (none) and its read reach. What it lifts, because these limits are bound to the
--    name `orchestrator` alone: the lock of the task's profile (its writers change it through
--    `PUT /v1/tasks/{{task}}/agent-profile` as any other profile); the hub's limit of its session agents to
--    `ORCHESTRATION_WRITES`; the runner relay's limit to the orchestration writes (`agent_runner.orchestrator.scope`);
--    and in the guest the withheld tools of the orchestrator (`Read`, `Glob`, `Grep`, `Edit`, `Write`, `NotebookEdit`,
--    `AskUserQuestion`), the withheld web search, the reduced platform reads (`agent_guest.profiles`) and the harness
--    block of the hosted orchestrator. Such a task's sessions are therefore wider than under the old snapshot in these
--    points, while they still may request no operation type.
-- 2. A task created as a hosted orchestrator whose snapshot differs from the built-in `orchestrator` gets it
--    (`profiles.model.BUILTIN`: no operation type, read reach `all`), so the lock and every limit above apply to it.
--    A hosted task that has the snapshot `orchestrator` keeps it unchanged. A child session of such a task whose
--    snapshot has another name gets the name `orchestrator` with its own operation types and read reach, as
--    `profiles.store.for_task` names a new child of that task, so the marker holds along the whole chain of sessions;
--    a session without a snapshot keeps none.
--
-- A task counts as created as a hosted orchestrator when its `task.create` audit row carries `orchestrator: true`
-- (written in the creating transaction since 0053_hosted_orchestrator; the audit is never shortened, so this source
-- is complete) or when it is named by `hub.hosted_orchestrator` or `hub.hosted_orchestrator_task`.
--
-- No audit row is written here: the audit hash chain cannot be written from SQL (a row needs its hash over the
-- previous one, which only `agent_hub.audit.chain.append_audit` computes under its lock), and migrations are plain
-- SQL. The change and its scope are recorded in ADR-320 section 3.

UPDATE hub.task t
   SET agent_profile = jsonb_build_object('name', 'orchestrator_assigned', 'operations', t.agent_profile->'operations',
                                          'reads', t.agent_profile->'reads')
 WHERE t.agent_profile->>'name' = 'orchestrator'
   AND NOT EXISTS (SELECT 1 FROM hub.audit a
                    WHERE a.task_id = t.id AND a.action = 'task.create' AND a.result = 'ok'
                      AND a.detail->>'orchestrator' = 'true')
   AND NOT EXISTS (SELECT 1 FROM hub.hosted_orchestrator h WHERE h.task_id = t.id)
   AND NOT EXISTS (SELECT 1 FROM hub.hosted_orchestrator_task h WHERE h.task_id = t.id);

UPDATE hub.session s
   SET agent_profile = jsonb_build_object('name', 'orchestrator_assigned', 'operations', s.agent_profile->'operations',
                                          'reads', s.agent_profile->'reads')
 WHERE s.agent_profile->>'name' = 'orchestrator'
   AND NOT EXISTS (SELECT 1 FROM hub.audit a
                    WHERE a.task_id = s.task_id AND a.action = 'task.create' AND a.result = 'ok'
                      AND a.detail->>'orchestrator' = 'true')
   AND NOT EXISTS (SELECT 1 FROM hub.hosted_orchestrator h WHERE h.task_id = s.task_id)
   AND NOT EXISTS (SELECT 1 FROM hub.hosted_orchestrator_task h WHERE h.task_id = s.task_id);

UPDATE hub.task t
   SET agent_profile = jsonb_build_object('name', 'orchestrator', 'operations', '[]'::jsonb, 'reads', 'all')
 WHERE t.agent_profile->>'name' IS DISTINCT FROM 'orchestrator'
   AND (EXISTS (SELECT 1 FROM hub.audit a
                 WHERE a.task_id = t.id AND a.action = 'task.create' AND a.result = 'ok'
                   AND a.detail->>'orchestrator' = 'true')
        OR EXISTS (SELECT 1 FROM hub.hosted_orchestrator h WHERE h.task_id = t.id)
        OR EXISTS (SELECT 1 FROM hub.hosted_orchestrator_task h WHERE h.task_id = t.id));

UPDATE hub.session s
   SET agent_profile = jsonb_build_object('name', 'orchestrator', 'operations', s.agent_profile->'operations',
                                          'reads', s.agent_profile->'reads')
 WHERE s.agent_profile IS NOT NULL
   AND s.agent_profile->>'name' IS DISTINCT FROM 'orchestrator'
   AND (EXISTS (SELECT 1 FROM hub.audit a
                 WHERE a.task_id = s.task_id AND a.action = 'task.create' AND a.result = 'ok'
                   AND a.detail->>'orchestrator' = 'true')
        OR EXISTS (SELECT 1 FROM hub.hosted_orchestrator h WHERE h.task_id = s.task_id)
        OR EXISTS (SELECT 1 FROM hub.hosted_orchestrator_task h WHERE h.task_id = s.task_id));
