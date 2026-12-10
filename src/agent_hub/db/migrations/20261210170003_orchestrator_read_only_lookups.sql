-- 20261210170003_orchestrator_read_only_lookups: the built-in orchestrator profile gets its read-only lookups (ADR-912)
--
-- The owner's decision of 2026-12-10, verbatim: „Du musst zwingend auch selber code lesen können oder eine gezielte
-- website aufrufen und lesen können oder so." The built-in profile `orchestrator` (`agent_hub.profiles.model.BUILTIN`)
-- now allows the read-only types of `ORCHESTRATOR_OPERATIONS` instead of none. A profile is stored as a snapshot when
-- it is assigned (ADR-094), so the hosted orchestrators that exist keep the empty set until their snapshots are
-- brought to the new built-in profile here:
--
-- * every task whose snapshot is the old built-in `orchestrator` (the name and no operation type) gets the new one;
--   since `0092_orchestrator_profile_hosted_only` only a task created as a hosted orchestrator carries that name, and
--   its profile is locked (ADR-320 section 3);
-- * every session of such a snapshot (the main session of a hosted orchestrator; the profile starts no subagent) gets
--   the same operation types. A session's effective profile stays the intersection along its chain (ADR-094 section
--   1), so no session gains more than its task's snapshot.
--
-- A snapshot of the name with any other operation types is left as it is. The runner and the guest still refuse the
-- browser input tools to this profile (ADR-912). No row is deleted (E-66); the row history keeps the old snapshots. No
-- audit row is written here: the audit hash chain cannot be written from SQL; the change is recorded in ADR-912.

UPDATE hub.task
   SET agent_profile = jsonb_build_object(
         'name', 'orchestrator',
         'operations', '["browser.close", "browser.open", "github.checkout", "github.get_checks", "github.get_issue", "github.get_job_logs", "github.get_pull_request", "github.list_commits", "github.list_issues", "github.list_pull_requests", "github.list_repositories", "github.list_reviews"]'::jsonb,
         'reads', agent_profile->'reads')
 WHERE agent_profile->>'name' = 'orchestrator'
   AND agent_profile->'operations' = '[]'::jsonb;

UPDATE hub.session
   SET agent_profile = jsonb_build_object(
         'name', 'orchestrator',
         'operations', '["browser.close", "browser.open", "github.checkout", "github.get_checks", "github.get_issue", "github.get_job_logs", "github.get_pull_request", "github.list_commits", "github.list_issues", "github.list_pull_requests", "github.list_repositories", "github.list_reviews"]'::jsonb,
         'reads', agent_profile->'reads')
 WHERE agent_profile->>'name' = 'orchestrator'
   AND agent_profile->'operations' = '[]'::jsonb;
