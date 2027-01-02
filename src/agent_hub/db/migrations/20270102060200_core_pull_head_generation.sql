-- 20270102060200_core_pull_head_generation: every new head of a core pull request raises a number in its row (ADR-4767)
-- requires: 20261214110324_core_pulls
-- requires: 20261231140500_rules_release
--
-- `hub.core_pull.head_generation` tells two states of the same head apart: A before a push to B, and A after the push
-- back. A release of rules documents keeps the number it was given at (`hub.rules_release_scope`) and counts only while
-- the row still has it, so one equality by key decides it and nothing that grows with the pushes is read.
--
-- The database raises it, in the statement that writes another head, and not the writers: a push that a hub of the
-- release before handles during a rollout or after a rollback therefore ends a release as well. The trigger is enabled
-- always and changes nothing else; an insert, also one of a backup restore, keeps the value it brings.
--
-- Additive: the previous hub code neither reads nor writes the column, and every existing row begins at 0. A head the
-- column moves with is a kept change already, so the row's history (`hub.keep_row()`) stays as it is.
--
-- `core_pull` and `rules_release` are locked together first, as in 20270101235100_rules_release_scope and for its
-- reason. In one run with that migration the locks are held already, and this step waits for nobody.

DO $$
DECLARE
  last_try timestamptz := clock_timestamp() + interval '60 seconds';
BEGIN
  LOCK TABLE hub.core_pull, hub.rules_release IN SHARE UPDATE EXCLUSIVE MODE;
  LOOP
    BEGIN
      LOCK TABLE hub.core_pull IN ACCESS EXCLUSIVE MODE NOWAIT;
      LOCK TABLE hub.rules_release IN SHARE ROW EXCLUSIVE MODE NOWAIT;
      EXIT;
    EXCEPTION WHEN lock_not_available THEN
      IF clock_timestamp() > last_try THEN
        RAISE;
      END IF;
    END;
    PERFORM pg_sleep(0.02);
  END LOOP;
END
$$;

ALTER TABLE hub.core_pull ADD COLUMN head_generation integer NOT NULL DEFAULT 0;

CREATE FUNCTION hub.core_pull_head_generation() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
  NEW.head_generation := OLD.head_generation + 1;
  RETURN NEW;
END
$$;
REVOKE ALL ON FUNCTION hub.core_pull_head_generation() FROM PUBLIC;
CREATE TRIGGER core_pull_head_generation BEFORE UPDATE OF head_sha ON hub.core_pull
  FOR EACH ROW WHEN (NEW.head_sha IS DISTINCT FROM OLD.head_sha) EXECUTE FUNCTION hub.core_pull_head_generation();
ALTER TABLE hub.core_pull ENABLE ALWAYS TRIGGER core_pull_head_generation;
