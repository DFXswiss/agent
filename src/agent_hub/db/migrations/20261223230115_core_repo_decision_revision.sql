-- 20261223230115_core_repo_decision_revision: The revision of a core repository's row that the stored decision reads, moved by every change of a column it reads, and the revision a stored decision was computed on (#2383)
-- requires: 20261214110324_core_pulls
-- requires: 20261222132748_e93_pull_decision
-- requires: 20261223215905_merge_freeze_revision
--
-- The stored decision of a pull request (`agent_hub.evaluation.decide`) reads columns of its repository's row: the
-- reader's state, read error and failed read (`reader`, `read_error`, `read_failure`, which decide whether the kept
-- facts may be decided on, `agent_hub.automerge.hubfacts.fresh`), the default branch, the name, the organization and
-- the scope (`unlisted_at`, `coordinated`). A change of any of them moves neither `hub.core_pull.changed_at` nor
-- `hub.core_pull_facts.built_at`: `agent_hub.pulls.store.set_read_error` commits a read error alone, for example. So
-- the guarded write of a decision (`decide._WRITE_GUARDED`, switch `records_decide`) could not order them, and an older
-- computation could store `merge` after a newer one stored `unknown` (Review 2 of #2363).
--
-- `hub.core_repo.decision_revision` counts those changes: the trigger `core_repo_decision_revision` sets it before every
-- insert (one above the inserted value, 0 by default) and before every update that changes one of those columns (one
-- above the higher of the old and the new value); an update that changes none of them keeps the higher of the two, so
-- it only moves forward, and the reader's statements stay as they are and run no statement more. During a backup
-- restore (`agent_hub.restoring`) the trigger writes the row as exported. The database keeps it in every switch state;
-- only the stored decision reads it, and only while the switch `records_decide` is on.
--
-- `hub.core_pull_decision.repo_revision` is the revision the stored decision was computed on. The guarded write stores
-- a decision only while the repository's revision is still the one it read and no stored decision was computed on a
-- newer one. A write with the switch off (`decide._WRITE`, unchanged) names neither `repo_revision` nor
-- `freeze_revision` (migration `20261223215905_merge_freeze_revision`): it inserts both NULL and leaves both of an
-- existing row as they are, so they do not describe a decision written with the switch off, and a later guarded write
-- compares with them only as bounds, which every current revision meets, since revisions only move forward.
--
-- Additive: the previous hub code starts on this schema; its inserts name neither column, the default and the trigger
-- give the revision, and its decisions keep NULL. The hub deletes nothing (E-66): the row history keeps the old values
-- as before.

ALTER TABLE hub.core_repo ADD COLUMN decision_revision bigint NOT NULL DEFAULT 0;
ALTER TABLE hub.core_pull_decision ADD COLUMN repo_revision bigint;

CREATE FUNCTION hub.core_repo_decision_revision() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
  IF current_setting('agent_hub.restoring', true) IS NOT DISTINCT FROM 'on' THEN
    RETURN NEW;  -- a restore writes the revision as it was exported
  END IF;
  IF TG_OP = 'INSERT' THEN
    NEW.decision_revision := NEW.decision_revision + 1;
  ELSIF (NEW.org_id, NEW.full_name, NEW.default_branch, NEW.unlisted_at, NEW.coordinated, NEW.reader, NEW.read_error,
         NEW.read_failure)
      IS DISTINCT FROM
      (OLD.org_id, OLD.full_name, OLD.default_branch, OLD.unlisted_at, OLD.coordinated, OLD.reader, OLD.read_error,
       OLD.read_failure) THEN
    NEW.decision_revision := GREATEST(OLD.decision_revision, NEW.decision_revision) + 1;
  ELSE
    NEW.decision_revision := GREATEST(OLD.decision_revision, NEW.decision_revision);
  END IF;
  RETURN NEW;
END
$$;
REVOKE ALL ON FUNCTION hub.core_repo_decision_revision() FROM PUBLIC;
CREATE TRIGGER core_repo_decision_revision BEFORE INSERT OR UPDATE ON hub.core_repo
  FOR EACH ROW EXECUTE FUNCTION hub.core_repo_decision_revision();
