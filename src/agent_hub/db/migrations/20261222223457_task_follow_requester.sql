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
-- The previous hub code writes into this schema during a rollout (ADR-906 section 12, invariant 6) and knows none of
-- the new columns: its insert names a person and takes the default kind `user`, and its overwrite of a parent's earlier
-- follow (`ON CONFLICT ... DO UPDATE`) sets `requested_by` alone - over a rule's follow (`hub`, rule and run set) that
-- would leave the kind `hub` beside a person and the CHECK would refuse the whole move. So the trigger
-- `task_follow_requester_kind` makes the requester whole from what the writer gave, before every insert and update: a
-- row that names a person is a person's (`user`, no rule, no run) - a person's act always wins over a rule's earlier
-- marker. A row without a person is left as written, so the CHECKs still refuse a kind `user` without a person and a
-- rule without its run. The new code names all four columns and passes unchanged.
--
-- Additive only: no row is rewritten, no lock beyond the ALTERs' brief one on a table of a few rows per moved parent.
-- IDs and codes only.

ALTER TABLE hub.task_follow
  ALTER COLUMN requested_by DROP NOT NULL,
  ADD COLUMN requested_kind text NOT NULL DEFAULT 'user' CHECK (requested_kind IN ('user', 'hub')),
  ADD COLUMN rule_id uuid NULL,
  ADD COLUMN run_id uuid NULL,
  ADD CONSTRAINT task_follow_requester CHECK ((requested_kind = 'user') = (requested_by IS NOT NULL)),
  ADD CONSTRAINT task_follow_rule CHECK ((rule_id IS NULL) = (run_id IS NULL)
    AND (rule_id IS NULL OR requested_kind = 'hub'));

CREATE FUNCTION hub.task_follow_requester_kind() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
  IF NEW.requested_by IS NOT NULL THEN
    -- a person moved the parent: the follow is the person's, whatever an earlier rule's follow left in the row
    NEW.requested_kind := 'user';
    NEW.rule_id := NULL;
    NEW.run_id := NULL;
  END IF;
  RETURN NEW;
END
$$;
REVOKE ALL ON FUNCTION hub.task_follow_requester_kind() FROM PUBLIC;
CREATE TRIGGER task_follow_requester_kind BEFORE INSERT OR UPDATE ON hub.task_follow
  FOR EACH ROW EXECUTE FUNCTION hub.task_follow_requester_kind();
