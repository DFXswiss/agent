-- 20261231140600_orchestrator_rules_release: the built-in orchestrator profile passes on a release of rules (ADR-4767)
-- requires: 20261226222000_orchestrator_notes
--
-- A profile is stored as a snapshot when it is assigned (ADR-094), so the stored profiles are brought to the new
-- built-in profile here: every task and session whose snapshot is the built-in `orchestrator` with exactly the types of
-- ADR-2925 gets `github.release_rules` as well (`agent_hub.profiles.model.ORCHESTRATOR_ONLY`) and keeps its read reach.
-- A snapshot of that name with other operation types and every other profile stay as they are.
--
-- The operation list stays sorted (`Profile.as_json`, byte order). No row is deleted (E-66): the triggers of `hub.task`
-- and `hub.session` watch other columns, so the old `agent_profile` of every row this migration changes is written to
-- `hub.row_history` first, as 20261226222000_orchestrator_notes did. No audit row is written here: the audit hash chain
-- cannot be written from SQL; the change is recorded in ADR-4767.
-- Additive: the previous hub code reads the wider snapshot unchanged.

INSERT INTO hub.row_history (table_name, op, row_key, old_values, sel_kind, sel_id)
  SELECT 'task', 'update', jsonb_build_object('id', id), jsonb_build_object('agent_profile', agent_profile), 'task', id
    FROM hub.task
   WHERE agent_profile->>'name' = 'orchestrator'
     AND agent_profile->'operations' = '["browser.close", "browser.open", "github.checkout", "github.comment", "github.create_issue", "github.get_checks", "github.get_issue", "github.get_job_logs", "github.get_pull_request", "github.list_commits", "github.list_issues", "github.list_pull_requests", "github.list_repositories", "github.list_reviews", "github.update_issue", "github.update_pull_request", "pull.note", "pull.note_list"]'::jsonb;

INSERT INTO hub.row_history (table_name, op, row_key, old_values, sel_kind, sel_id)
  SELECT 'session', 'update', jsonb_build_object('id', id), jsonb_build_object('agent_profile', agent_profile),
         'session', id
    FROM hub.session
   WHERE agent_profile->>'name' = 'orchestrator'
     AND agent_profile->'operations' = '["browser.close", "browser.open", "github.checkout", "github.comment", "github.create_issue", "github.get_checks", "github.get_issue", "github.get_job_logs", "github.get_pull_request", "github.list_commits", "github.list_issues", "github.list_pull_requests", "github.list_repositories", "github.list_reviews", "github.update_issue", "github.update_pull_request", "pull.note", "pull.note_list"]'::jsonb;

UPDATE hub.task
   SET agent_profile = jsonb_build_object(
         'name', 'orchestrator',
         'operations', '["browser.close", "browser.open", "github.checkout", "github.comment", "github.create_issue", "github.get_checks", "github.get_issue", "github.get_job_logs", "github.get_pull_request", "github.list_commits", "github.list_issues", "github.list_pull_requests", "github.list_repositories", "github.list_reviews", "github.release_rules", "github.update_issue", "github.update_pull_request", "pull.note", "pull.note_list"]'::jsonb,
         'reads', agent_profile->'reads')
 WHERE agent_profile->>'name' = 'orchestrator'
   AND agent_profile->'operations' = '["browser.close", "browser.open", "github.checkout", "github.comment", "github.create_issue", "github.get_checks", "github.get_issue", "github.get_job_logs", "github.get_pull_request", "github.list_commits", "github.list_issues", "github.list_pull_requests", "github.list_repositories", "github.list_reviews", "github.update_issue", "github.update_pull_request", "pull.note", "pull.note_list"]'::jsonb;

UPDATE hub.session
   SET agent_profile = jsonb_build_object(
         'name', 'orchestrator',
         'operations', '["browser.close", "browser.open", "github.checkout", "github.comment", "github.create_issue", "github.get_checks", "github.get_issue", "github.get_job_logs", "github.get_pull_request", "github.list_commits", "github.list_issues", "github.list_pull_requests", "github.list_repositories", "github.list_reviews", "github.release_rules", "github.update_issue", "github.update_pull_request", "pull.note", "pull.note_list"]'::jsonb,
         'reads', agent_profile->'reads')
 WHERE agent_profile->>'name' = 'orchestrator'
   AND agent_profile->'operations' = '["browser.close", "browser.open", "github.checkout", "github.comment", "github.create_issue", "github.get_checks", "github.get_issue", "github.get_job_logs", "github.get_pull_request", "github.list_commits", "github.list_issues", "github.list_pull_requests", "github.list_repositories", "github.list_reviews", "github.update_issue", "github.update_pull_request", "pull.note", "pull.note_list"]'::jsonb;
