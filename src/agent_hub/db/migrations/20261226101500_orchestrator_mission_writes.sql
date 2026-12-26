-- 20261226101500_orchestrator_mission_writes: the built-in orchestrator profile gets the coordinating GitHub writes of its mission (ADR-2807)
-- requires: 20261210170003_orchestrator_read_only_lookups
--
-- A profile is stored as a snapshot when it is assigned (ADR-094), so the stored profiles are brought to the new
-- built-in profile here: every task and session whose snapshot is the built-in `orchestrator` with exactly the
-- read-only lookups of ADR-912 gets the four coordinating writes as well (`agent_hub.profiles.model.ORCHESTRATOR_WRITES`:
-- `github.comment`, `github.create_issue`, `github.update_issue`, `github.update_pull_request`) and keeps its read
-- reach. Only a task created as a hosted orchestrator carries that name, and its profile is locked (ADR-320 section 3).
-- A snapshot of that name with other operation types and every other profile stay as they are.
--
-- The operation list stays sorted (`Profile.as_json`, byte order). No row is deleted (E-66): the triggers of `hub.task`
-- and `hub.session` watch other columns, so the old `agent_profile` of every row this migration changes is written to
-- `hub.row_history` first, as those triggers write a row and as 20261210170003_orchestrator_read_only_lookups did. No
-- audit row is written here: the audit hash chain cannot be written from SQL; the change is recorded in ADR-2807.
-- Additive: the previous hub code reads the wider snapshot unchanged.

INSERT INTO hub.row_history (table_name, op, row_key, old_values, sel_kind, sel_id)
  SELECT 'task', 'update', jsonb_build_object('id', id), jsonb_build_object('agent_profile', agent_profile), 'task', id
    FROM hub.task
   WHERE agent_profile->>'name' = 'orchestrator'
     AND agent_profile->'operations' = '["browser.close", "browser.open", "github.checkout", "github.get_checks", "github.get_issue", "github.get_job_logs", "github.get_pull_request", "github.list_commits", "github.list_issues", "github.list_pull_requests", "github.list_repositories", "github.list_reviews"]'::jsonb;

INSERT INTO hub.row_history (table_name, op, row_key, old_values, sel_kind, sel_id)
  SELECT 'session', 'update', jsonb_build_object('id', id), jsonb_build_object('agent_profile', agent_profile),
         'session', id
    FROM hub.session
   WHERE agent_profile->>'name' = 'orchestrator'
     AND agent_profile->'operations' = '["browser.close", "browser.open", "github.checkout", "github.get_checks", "github.get_issue", "github.get_job_logs", "github.get_pull_request", "github.list_commits", "github.list_issues", "github.list_pull_requests", "github.list_repositories", "github.list_reviews"]'::jsonb;

UPDATE hub.task
   SET agent_profile = jsonb_build_object(
         'name', 'orchestrator',
         'operations', '["browser.close", "browser.open", "github.checkout", "github.comment", "github.create_issue", "github.get_checks", "github.get_issue", "github.get_job_logs", "github.get_pull_request", "github.list_commits", "github.list_issues", "github.list_pull_requests", "github.list_repositories", "github.list_reviews", "github.update_issue", "github.update_pull_request"]'::jsonb,
         'reads', agent_profile->'reads')
 WHERE agent_profile->>'name' = 'orchestrator'
   AND agent_profile->'operations' = '["browser.close", "browser.open", "github.checkout", "github.get_checks", "github.get_issue", "github.get_job_logs", "github.get_pull_request", "github.list_commits", "github.list_issues", "github.list_pull_requests", "github.list_repositories", "github.list_reviews"]'::jsonb;

UPDATE hub.session
   SET agent_profile = jsonb_build_object(
         'name', 'orchestrator',
         'operations', '["browser.close", "browser.open", "github.checkout", "github.comment", "github.create_issue", "github.get_checks", "github.get_issue", "github.get_job_logs", "github.get_pull_request", "github.list_commits", "github.list_issues", "github.list_pull_requests", "github.list_repositories", "github.list_reviews", "github.update_issue", "github.update_pull_request"]'::jsonb,
         'reads', agent_profile->'reads')
 WHERE agent_profile->>'name' = 'orchestrator'
   AND agent_profile->'operations' = '["browser.close", "browser.open", "github.checkout", "github.get_checks", "github.get_issue", "github.get_job_logs", "github.get_pull_request", "github.list_commits", "github.list_issues", "github.list_pull_requests", "github.list_repositories", "github.list_reviews"]'::jsonb;
