-- 20261231183000_pull_record_pull_hold: why the hub does not merge a pull request outside the core repositories, kept in
-- its row as the page shows it (KONZEPT E-101) and marked when it changes, so the change is pushed (KONZEPT E-105)
-- requires: 20261229161742_pull_record_pull_head_read
--
-- - `hold`, `hold_at`, `hold_by`: the hold the page shows, since when, and who can merge (`person` or `hub`); all null
--   without one. The trigger `pull_record_pull_shown` derives them in the very write that changes what they follow
--   from, for every writer, and ignores what a writer sends for them. A read of the page only selects them.
-- - `merge_by`: who can merge the head of the build `merge_failure` holds, judged when the hub holds the build.
-- - `refused_by`: the same after a write GitHub or the hub's writer refused, judged when the refusal is kept.
-- - `hold_moved_at`: the start of the transaction that changed `hold`, `hold_at` or `hold_by` last. A writer finds the
--   rows its own transaction moved by it (index `pull_record_pull_hold_moved`) and announces them after its commit.
--
-- What counts: only the facts of a read that names exactly the head the row keeps. A refused Ready holds while that
-- read names a draft, a refused start of the light checks while it names no green checks, a build's hold while it names
-- the base of the build. A read that failed, or that names another head, says nothing: the hold shown before stays while
-- its own cause stands at the same head, and none appears.
--
-- The builds held before this migration name nobody who can merge. The first update lets them be built again, which
-- names it; the switch `pull_records_outside_hub` was off until now, so there are few. Additive: the previous hub code
-- starts on this schema and never names the columns. A hold it keeps has no `merge_by` and counts as one a person
-- merges.

ALTER TABLE hub.pull_record_pull
  ADD COLUMN hold text NULL,
  ADD COLUMN hold_at timestamptz NULL,
  ADD COLUMN hold_by text NULL CONSTRAINT pull_record_pull_hold_by CHECK (hold_by IN ('person', 'hub')),
  ADD COLUMN merge_by text NULL CONSTRAINT pull_record_pull_merge_by CHECK (merge_by IN ('person', 'hub')),
  ADD COLUMN refused_by text NULL CONSTRAINT pull_record_pull_refused_by CHECK (refused_by IN ('person', 'hub')),
  ADD COLUMN hold_moved_at timestamptz NULL;

CREATE FUNCTION hub.pull_record_pull_shown() RETURNS trigger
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
REVOKE ALL ON FUNCTION hub.pull_record_pull_shown() FROM PUBLIC;

-- the triggers of one row run in the order of their names, so this one sees what the others wrote
CREATE TRIGGER pull_record_pull_shown BEFORE INSERT OR UPDATE ON hub.pull_record_pull
  FOR EACH ROW EXECUTE FUNCTION hub.pull_record_pull_shown();

DROP TRIGGER pull_record_pull_history ON hub.pull_record_pull;
CREATE TRIGGER pull_record_pull_history AFTER UPDATE OR DELETE ON hub.pull_record_pull
  FOR EACH ROW EXECUTE FUNCTION hub.keep_row('org', 'org_id', 'id', '', '', '',
    'updated_at,read_at,read_due_at,merge_head,merge_base,merge_facts,merge_failure,merge_built_at,merge_asked,head_read_at,head_confirmed_at,hold,hold_at,hold_by,merge_by,refused_by,hold_moved_at');

UPDATE hub.pull_record_pull SET merge_built_at = NULL, merge_failure = NULL
  WHERE state = 'open' AND merge_head = head_sha AND starts_with(merge_failure, 'held:');
UPDATE hub.pull_record_pull SET hold = NULL
  WHERE state = 'open' AND (starts_with(ready_outcome, 'refused:') OR starts_with(light_outcome, 'refused:'));

CREATE INDEX pull_record_pull_hold_moved ON hub.pull_record_pull (hold_moved_at) WHERE hold_moved_at IS NOT NULL;
