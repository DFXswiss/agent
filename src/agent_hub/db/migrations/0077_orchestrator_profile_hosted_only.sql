-- 0077_orchestrator_profile_hosted_only: the built-in profile `orchestrator` belongs only to a task created as a hosted
-- orchestrator (ADR-320 section 3; 03-api.md section 4.13).
--
-- From this hub on, only the creation of a hosted orchestrator gives a task that snapshot, and the snapshot alone
-- decides the lock of the task's profile (`hosted.locked`) and the hub's limit of the agents of its sessions
-- (`keys.resolve_agent`). A previous hub let a writer assign the built-in `orchestrator` to any task. Such a task's
-- snapshot is renamed here to `orchestrator_assigned` (decision of this change, ADR-320 section 3). A snapshot need not
-- resolve to a definition; the name is not reserved and matches the profile name rule.
--
-- What the rename keeps: the operation types of the snapshot (none) and its read reach.
-- What it lifts, because these limits are bound to the name `orchestrator` alone: the lock of the task's profile (its
-- writers change it through `PUT /v1/tasks/{{task}}/agent-profile` as any other profile); the hub's limit of its
-- session agents to `ORCHESTRATION_WRITES`; the runner relay's limit to the orchestration writes
-- (`agent_runner.orchestrator.scope`); and in the guest the withheld tools of the orchestrator (`Read`, `Glob`,
-- `Grep`, `Edit`, `Write`, `NotebookEdit`, `AskUserQuestion`), the withheld web search, the reduced platform reads
-- (`agent_guest.profiles`) and the harness block of the hosted orchestrator. Such a task's sessions are therefore
-- wider than under the old snapshot in these points, while they still may request no operation type.
--
-- A task counts as created as a hosted orchestrator when its `task.create` audit row carries `orchestrator: true`
-- (written in the creating transaction since 0053_hosted_orchestrator; the audit is never shortened, so this source
-- is complete, while `hub.hosted_orchestrator` keeps only each user's newest hosted task) or when it is named by
-- `hub.hosted_orchestrator`. Those tasks keep their snapshot.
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
   AND NOT EXISTS (SELECT 1 FROM hub.hosted_orchestrator h WHERE h.task_id = t.id);
