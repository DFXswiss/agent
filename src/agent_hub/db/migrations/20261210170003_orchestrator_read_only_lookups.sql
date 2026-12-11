-- 20261210170003_orchestrator_read_only_lookups: the built-in orchestrator profile gets its read-only lookups (ADR-912)
-- requires: 0092_orchestrator_profile_hosted_only
-- requires: 20261210092540_row_history
--
-- The owner's decision of 2026-12-10, verbatim: „Du musst zwingend auch selber code lesen können oder eine gezielte
-- website aufrufen und lesen können oder so." A profile is stored as a snapshot when it is assigned (ADR-094), so the
-- stored profiles are brought to the new rules here, in two steps:
--
-- 1. The new right `browser.input` (`agent_hub.profiles.model.RIGHTS`): the browser tools that act in a page (click,
--    hover, type, select, press, evaluate, upload, download, dialog) need it next to `browser.open` from now on
--    (`contracts/ops/classes.json` `tools`). Every stored profile that allows `browser.open` - the snapshots of tasks
--    and sessions and the definitions of organizations and workgroups (`hub.agent_profile`) - gets it, so no session
--    and no definition loses a tool it had; the built-in roles get it by its class `run`. The snapshots of the
--    built-in `orchestrator` are left out: it opens and reads pages only.
-- 2. Every task and session whose snapshot is the old built-in `orchestrator` (the name and no operation type) gets the
--    read-only lookups of the new built-in profile (`ORCHESTRATOR_OPERATIONS`) and keeps its read reach. Since
--    0092_orchestrator_profile_hosted_only only a task created as a hosted orchestrator carries that name, and its
--    profile is locked (ADR-320 section 3). A session's effective profile stays the intersection along its chain
--    (ADR-094 section 1). A snapshot of that name with other operation types is left as it is.
--
-- Operation lists stay sorted (`Profile.as_json`, byte order). No row is deleted (E-66), and every old value is kept in
-- `hub.row_history` (20261210092540_row_history): the trigger of `hub.agent_profile` keeps the definitions itself, while
-- the triggers of `hub.task` and `hub.session` watch other columns, so the old `agent_profile` of every task and session
-- row this migration changes is written there first, as those triggers write a row (`row_key` the ID, `old_values` the
-- changed column, `sel_kind` `task` or `session` with its ID). No audit row is written here: the audit hash chain cannot
-- be written from SQL; the change is recorded in ADR-912.

INSERT INTO hub.row_history (table_name, op, row_key, old_values, sel_kind, sel_id)
  SELECT 'task', 'update', jsonb_build_object('id', id), jsonb_build_object('agent_profile', agent_profile), 'task', id
    FROM hub.task
   WHERE (agent_profile->'operations' @> '["browser.open"]'::jsonb
          AND NOT agent_profile->'operations' @> '["browser.input"]'::jsonb
          AND agent_profile->>'name' IS DISTINCT FROM 'orchestrator')
      OR (agent_profile->>'name' = 'orchestrator' AND agent_profile->'operations' = '[]'::jsonb);

INSERT INTO hub.row_history (table_name, op, row_key, old_values, sel_kind, sel_id)
  SELECT 'session', 'update', jsonb_build_object('id', id), jsonb_build_object('agent_profile', agent_profile),
         'session', id
    FROM hub.session
   WHERE (agent_profile->'operations' @> '["browser.open"]'::jsonb
          AND NOT agent_profile->'operations' @> '["browser.input"]'::jsonb
          AND agent_profile->>'name' IS DISTINCT FROM 'orchestrator')
      OR (agent_profile->>'name' = 'orchestrator' AND agent_profile->'operations' = '[]'::jsonb);

UPDATE hub.task
   SET agent_profile = jsonb_set(agent_profile, '{{operations}}', (
         SELECT jsonb_agg(item ORDER BY item COLLATE "C")
           FROM (SELECT jsonb_array_elements_text(agent_profile->'operations') UNION SELECT 'browser.input') AS i (item)))
 WHERE agent_profile->'operations' @> '["browser.open"]'::jsonb
   AND NOT agent_profile->'operations' @> '["browser.input"]'::jsonb
   AND agent_profile->>'name' IS DISTINCT FROM 'orchestrator';

UPDATE hub.session
   SET agent_profile = jsonb_set(agent_profile, '{{operations}}', (
         SELECT jsonb_agg(item ORDER BY item COLLATE "C")
           FROM (SELECT jsonb_array_elements_text(agent_profile->'operations') UNION SELECT 'browser.input') AS i (item)))
 WHERE agent_profile->'operations' @> '["browser.open"]'::jsonb
   AND NOT agent_profile->'operations' @> '["browser.input"]'::jsonb
   AND agent_profile->>'name' IS DISTINCT FROM 'orchestrator';

UPDATE hub.agent_profile
   SET operations = ARRAY(SELECT item FROM unnest(operations || 'browser.input'::text) AS item ORDER BY item COLLATE "C")
 WHERE 'browser.open' = ANY (operations)
   AND NOT 'browser.input' = ANY (operations);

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
