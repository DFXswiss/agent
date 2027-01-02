-- 20270102060500_core_pull_identity_seq: the database orders the deliveries and the reads that write GitHub's IDs of a pull request (ADR-1153)
-- requires: 20261231145500_core_pull_merge_state
-- requires: 20270101031900_core_pull_own_change
-- requires: 20270101234500_merge_release_identity
--
-- A read of GitHub may write its answer only while no delivery wrote the row since the read began. Two columns of
-- `hub.core_pull` say it without the clock of any process:
-- - `identity_seq`: a number that grows under the lock of the row with every `pull_request` delivery that writes it, also
--   one that leaves it without IDs again, and with every read that gives it other IDs. A read notes it before it asks
--   GitHub and writes only beside the same one (`agent_hub.pulls.store.write_pull`). `delivery_seq` does not serve: a
--   read sets it to NULL.
-- - `unidentified_since`: the database's time of the delivery that first left the row without a node ID, null while it
--   holds one. It dates an ID the event path did not bring back (`agent_hub.pulls.reader`).
--
-- Both are marks of a write, as `read_at` and `delivery_seq`, so a change of them alone keeps no version (bump columns of
-- `hub.keep_row()`) and moves no `changed_at`: `hub.core_pull_changed()` is the function of
-- `20270101031900_core_pull_own_change` with the two among the columns whose change alone moves nothing.
--
-- Additive: a row from before starts at 0 and without a time, which dates nothing, and the previous hub code runs on this
-- schema unchanged. No row is changed or deleted (E-66).

DROP TRIGGER core_pull_history ON hub.core_pull;

ALTER TABLE hub.core_pull
  ADD COLUMN identity_seq bigint NOT NULL DEFAULT 0
    CONSTRAINT core_pull_identity_seq_check CHECK (identity_seq >= 0),
  ADD COLUMN unidentified_since timestamptz;

CREATE OR REPLACE FUNCTION hub.core_pull_changed() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
  IF TG_OP = 'INSERT' THEN
    NEW.changed_at := COALESCE(NEW.changed_at, NEW.read_at);
  ELSIF NEW.changed_at > GREATEST(OLD.changed_at, NEW.read_at) THEN
    RETURN NEW;  -- the writer's own time, later than any the trigger would give
  ELSIF (to_jsonb(NEW) - ARRAY['read_at', 'written_by', 'delivery_seq', 'claimed', 'changed_at', 'ci', 'ci_counts',
        'class', 'merge_ready', 'responsible_task', 'decision_hold', 'merge_hold', 'shown_merge_ready', 'shown_class',
        'identity_seq', 'unidentified_since'])
      IS DISTINCT FROM
      (to_jsonb(OLD) - ARRAY['read_at', 'written_by', 'delivery_seq', 'claimed', 'changed_at', 'ci', 'ci_counts',
        'class', 'merge_ready', 'responsible_task', 'decision_hold', 'merge_hold', 'shown_merge_ready', 'shown_class',
        'identity_seq', 'unidentified_since']) THEN
    NEW.changed_at := GREATEST(OLD.changed_at, NEW.read_at);
  ELSE
    NEW.changed_at := GREATEST(OLD.changed_at, NEW.changed_at);  -- a check or review comment set it, never back
  END IF;
  RETURN NEW;
END
$$;

CREATE TRIGGER core_pull_history AFTER UPDATE OR DELETE ON hub.core_pull
  FOR EACH ROW EXECUTE FUNCTION hub.keep_row('org', 'org_id', 'id', '', '', '',
    'read_at,written_by,delivery_seq,claimed,changed_at,responsible_task,decision_hold,merge_hold,shown_merge_ready,shown_class,identity_seq,unidentified_since');
