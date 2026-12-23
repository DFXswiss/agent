-- 20261223225500_merge_freeze_revision_restore: a backup restore keeps the exported revision of a merge freeze (ADR-2363 point 5)
-- requires: 20261223215905_merge_freeze_revision
--
-- The trigger `merge_freeze_revision` moved the revision forward on every insert, also on the insert of a backup
-- restore (`agent_hub.backup.restore`, which sets `agent_hub.restoring` and inserts every exported column by name), so a
-- restored freeze came back one revision above its export. During a restore the function now leaves the row as it was
-- exported, in the form of the hub's other restore-aware triggers (`20261223094944_task_counts_kept`); every other
-- insert and update moves the revision as before. The trigger itself stays; only its function is replaced.
--
-- A restored decision never names a newer freeze revision than its restored freeze: an organization's export reads
-- both tables in one snapshot, a decision is stored only while its freeze revision is the current one, and the revision
-- only moves forward, so a restored `hub.core_pull_decision.freeze_revision` is at most the restored
-- `hub.merge_freeze.revision` (0 without a freeze row) or NULL.
--
-- Additive: no column changes, and the previous hub code runs on this schema unchanged.

CREATE OR REPLACE FUNCTION hub.merge_freeze_revision() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
  IF current_setting('agent_hub.restoring', true) IS NOT DISTINCT FROM 'on' THEN
    RETURN NEW;  -- a restore writes the row as it was exported
  END IF;
  IF TG_OP = 'INSERT' THEN
    NEW.revision := NEW.revision + 1;
  ELSE
    NEW.revision := GREATEST(OLD.revision, NEW.revision) + 1;
  END IF;
  RETURN NEW;
END
$$;
REVOKE ALL ON FUNCTION hub.merge_freeze_revision() FROM PUBLIC;
