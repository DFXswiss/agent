-- 20261223215905_merge_freeze_revision: the freeze's revision, moved by every change, and the revision a stored decision was computed on (ADR-2363 point 5)
-- requires: 20261218170000_merge_requests
-- requires: 20261222132748_e93_pull_decision
--
-- `hub.merge_freeze.revision` counts the writes of an organization's freeze: the trigger `merge_freeze_revision` sets it
-- before every insert (one above the inserted value, 0 by default, so a first freeze has 1 and no row stands for 0) and
-- every update (one above the higher of the old and the new value), so it only moves forward and the freeze route's
-- statements (`agent_hub.merging.freeze.put`) stay as they are and run no statement more. The database keeps it in every
-- switch state; only the stored decision reads it, and only while the switch `records_decide` is on.
--
-- `hub.core_pull_decision.freeze_revision` is the revision the stored decision was computed on, NULL for a decision
-- written with the switch off (`agent_hub.evaluation.decide._WRITE`, unchanged). With the switch on the guarded write
-- (`decide._WRITE_GUARDED`) stores a decision only while the freeze's revision is still the one it read and no stored
-- decision was computed on a newer one, so a decision of an older freeze state is never written after one of a newer
-- state, and the freeze route never waits for a decision.
--
-- Additive: the previous hub code starts on this schema; its inserts name neither column, the default and the trigger
-- give the revision, and its decisions keep NULL. The hub deletes nothing (E-66): the row history keeps the old values
-- as before.

ALTER TABLE hub.merge_freeze ADD COLUMN revision bigint NOT NULL DEFAULT 0;
ALTER TABLE hub.core_pull_decision ADD COLUMN freeze_revision bigint;

CREATE FUNCTION hub.merge_freeze_revision() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
  IF TG_OP = 'INSERT' THEN
    NEW.revision := NEW.revision + 1;
  ELSE
    NEW.revision := GREATEST(OLD.revision, NEW.revision) + 1;
  END IF;
  RETURN NEW;
END
$$;
REVOKE ALL ON FUNCTION hub.merge_freeze_revision() FROM PUBLIC;
CREATE TRIGGER merge_freeze_revision BEFORE INSERT OR UPDATE ON hub.merge_freeze
  FOR EACH ROW EXECUTE FUNCTION hub.merge_freeze_revision();
