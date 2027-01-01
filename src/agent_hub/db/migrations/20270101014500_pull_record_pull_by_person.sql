-- 20270101014500_pull_record_pull_by_person: who can merge a held pull request outside the core repositories follows the
-- settings of its links and the roles of its persons, and the holds an earlier migration cleared come back
-- requires: 20261231183000_pull_record_pull_hold
--
-- - `by_person`: a link of the pull request is set `off`, or no admin's task created it, so a person merges it whatever
--   the build says. The hub writes it with each hold and again in every write that changes the one or the other
--   (`agent_hub.records.outside_follow.FOLLOW`). `merge_by` and `refused_by` hold the rest of that judgement, which only a
--   new build or another refused write changes.
-- - `hold_by` is `person` while `by_person` is true. So the function of the trigger `pull_record_pull_shown` is made
--   anew, equal but for the three lines that derive it.
-- - Index `pull_record_pull_hub_merges`: the shown holds after which the hub may merge, the only ones a setting or a role
--   changes.
--
-- The holds: 20261231183000_pull_record_pull_hold cleared every held build so that the next build names who can merge
-- it. A pull request that is not ready gets no build, so its reason and time were gone. Such a row has a build of its head
-- without a time, which nothing else leaves; its newest audited hold is the one that was cleared, because every hold of a
-- new head is audited. Both come back from there. Then every held row counts as changed, so it is judged again once it is
-- ready, and shows its reason until then.
--
-- Additive: the previous hub code starts on this schema, writes `merge_by` and `refused_by` as before and never names the
-- new column, which is then false.

ALTER TABLE hub.pull_record_pull ADD COLUMN by_person boolean NOT NULL DEFAULT false;

CREATE OR REPLACE FUNCTION hub.pull_record_pull_shown() RETURNS trigger
  LANGUAGE plpgsql SET search_path = pg_catalog, pg_temp AS $$
DECLARE
  known boolean := COALESCE(NEW.facts ->> 'head_sha' = NEW.head_sha, false);
  before text := NULL;
BEGIN
  IF TG_OP = 'UPDATE' THEN
    IF OLD.head_sha = NEW.head_sha THEN
      before := OLD.hold;
    END IF;
  END IF;
  NEW.hold := NULL;
  NEW.hold_at := NULL;
  NEW.hold_by := NULL;
  IF NEW.state = 'open' THEN
    -- a refused way back to draft (`refused:revert_...`) is no refused Ready; each CASE stands in brackets, because the
    -- condition of an IF ends at its first THEN outside of them
    IF NEW.ready_head = NEW.head_sha AND starts_with(NEW.ready_outcome, 'refused:')
      AND NOT starts_with(NEW.ready_outcome, 'refused:revert_')
      AND (CASE WHEN known THEN NEW.facts ->> 'draft' = 'true' ELSE before = 'held:ready_refused' END) THEN
      NEW.hold := 'held:ready_refused';
      NEW.hold_at := NEW.ready_at;
      NEW.hold_by := COALESCE(NEW.refused_by, 'person');
    ELSIF NEW.light_head = NEW.head_sha AND starts_with(NEW.light_outcome, 'refused:')
      AND (CASE WHEN known THEN NEW.facts ->> 'checks' IS DISTINCT FROM 'success'
        ELSE before = 'held:light_refused' END) THEN
      NEW.hold := 'held:light_refused';
      NEW.hold_at := NEW.light_at;
      NEW.hold_by := COALESCE(NEW.refused_by, 'person');
    ELSIF NEW.merge_head = NEW.head_sha AND starts_with(NEW.merge_failure, 'held:')
      AND (CASE WHEN known THEN NEW.merge_base = NEW.facts ->> 'base_ref' ELSE before = NEW.merge_failure END) THEN
      NEW.hold := NEW.merge_failure;
      NEW.hold_at := NEW.merge_built_at;
      NEW.hold_by := COALESCE(NEW.merge_by, 'person');
    END IF;
    IF NEW.hold IS NOT NULL AND NEW.by_person THEN
      NEW.hold_by := 'person';
    END IF;
  END IF;
  IF TG_OP = 'INSERT' THEN
    NEW.hold_moved_at := NULL;
  ELSIF (NEW.hold, NEW.hold_at, NEW.hold_by) IS DISTINCT FROM (OLD.hold, OLD.hold_at, OLD.hold_by) THEN
    NEW.hold_moved_at := transaction_timestamp();
  ELSE
    NEW.hold_moved_at := OLD.hold_moved_at;
  END IF;
  RETURN NEW;
END
$$;

DROP TRIGGER pull_record_pull_history ON hub.pull_record_pull;
CREATE TRIGGER pull_record_pull_history AFTER UPDATE OR DELETE ON hub.pull_record_pull
  FOR EACH ROW EXECUTE FUNCTION hub.keep_row('org', 'org_id', 'id', '', '', '',
    'updated_at,read_at,read_due_at,merge_head,merge_base,merge_facts,merge_failure,merge_built_at,merge_asked,head_read_at,head_confirmed_at,hold,hold_at,hold_by,merge_by,refused_by,hold_moved_at,by_person');

UPDATE hub.pull_record_pull p SET merge_failure = 'held:' || found.reason, merge_built_at = found.at
  FROM (
    SELECT c.id, a.at, a.reason FROM hub.pull_record_pull c CROSS JOIN LATERAL (
      SELECT x.at, x.detail ->> 'reason' AS reason FROM hub.audit x
        WHERE x.org_id = c.org_id AND x.target_id = c.id::text AND x.action = 'pr.merge_held'
          AND strpos(x.detail ->> 'reason', ':') = 0  -- that of a refused write has a code behind a colon
        ORDER BY (- x.seq) LIMIT 1
    ) a
    WHERE c.state = 'open' AND c.merge_head = c.head_sha AND c.merge_failure IS NULL AND c.merge_built_at IS NULL
  ) found
  WHERE p.id = found.id;
UPDATE hub.pull_record_pull SET updated_at = now()
  WHERE state = 'open' AND merge_head = head_sha AND starts_with(merge_failure, 'held:');

CREATE INDEX pull_record_pull_hub_merges ON hub.pull_record_pull (org_id, id)
  WHERE hold IS NOT NULL AND (merge_by = 'hub' OR refused_by = 'hub');
