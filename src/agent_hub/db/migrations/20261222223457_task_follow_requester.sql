-- 20261222223457_task_follow_requester: A follow a rule's action caused names the hub as its requester, with the rule and the run (WM-14)
-- requires: 20261222125420_task_follow
--
-- A move of a parent to another topic records the follow of its sub-tasks (`hub.task_follow`), and the job
-- `workitems.follow` writes the sub-tasks' audit rows under the requester of that follow. A person's move names the
-- person (`requested_by`). An automation rule's action moves a parent through the same write
-- (`agent_hub.automation.engine`, ADR-906 section 8): its rows name the hub as the actor and the rule and the run in
-- their detail, never a person - a rule is no person, and the person who saved it did not act then. So a follow may now
-- name the hub as its requester:
--
-- - `requested_kind`: who moved the parent, `user` (a person, `requested_by`) or `hub` (a rule's action);
-- - `requested_by`: the person, set exactly when the kind is `user` (CHECK `task_follow_requester`);
-- - `rule_id` and `run_id`: the rule and the run whose action moved the parent, both set or both null, and set only for
--   the kind `hub` (CHECK `task_follow_rule`); the job writes them into the sub-tasks' rows as the engine writes them
--   into its own.
--
-- Additive only: no row is rewritten, no lock beyond the ALTERs' brief one on a table of a few rows per moved parent. A
-- row written by the previous hub code during a rollout names a person and takes the default kind `user`, which is
-- true of it; that code never reads the new columns. IDs and codes only.

ALTER TABLE hub.task_follow
  ALTER COLUMN requested_by DROP NOT NULL,
  ADD COLUMN requested_kind text NOT NULL DEFAULT 'user' CHECK (requested_kind IN ('user', 'hub')),
  ADD COLUMN rule_id uuid NULL,
  ADD COLUMN run_id uuid NULL,
  ADD CONSTRAINT task_follow_requester CHECK ((requested_kind = 'user') = (requested_by IS NOT NULL)),
  ADD CONSTRAINT task_follow_rule CHECK ((rule_id IS NULL) = (run_id IS NULL)
    AND (rule_id IS NULL OR requested_kind = 'hub'));
