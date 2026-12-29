-- 20261229125830_decision_blockers_total: how many blockers a stored decision holds, kept in its row by a trigger
-- requires: 20261222132748_e93_pull_decision
-- requires: 20261212095639_row_history_bumps
--
-- The page of a pull request shows the first ten blockers of its stored decision and says how many there are
-- (contracts/changes/LISTS-BLOCKERS.md). KONZEPT E-101 wants the figures of a page kept, not counted on asking.
-- `blockers_total` is the number of the entries of `blockers`. The trigger counts them when the decision is written and
-- ignores what a writer sends for the column, so the number and the list never differ. A generated column cannot hold
-- it, as in `20261229050500_condition_totals`: a restore inserts every column of a backup by its name.
--
-- The existing rows get the number by an update the trigger computes. It must keep no history version: the report of
-- `agent_hub.evaluation.replay` takes the time of a version as the time the hub decided. So the history trigger counts
-- `blockers_total` among its bump columns; the number never changes without `blockers`, whose version keeps both.
--
-- The table has at most one row per pull request of a core repository, so the update is short. Additive: the previous
-- hub code starts on this schema, never names the column, and its writes keep it current through the trigger.

ALTER TABLE hub.core_pull_decision ADD COLUMN blockers_total integer;

CREATE FUNCTION hub.core_pull_decision_blockers_total() RETURNS trigger
  LANGUAGE plpgsql SET search_path = pg_catalog, pg_temp AS $$
BEGIN
  NEW.blockers_total := cardinality(NEW.blockers);
  RETURN NEW;
END
$$;
REVOKE ALL ON FUNCTION hub.core_pull_decision_blockers_total() FROM PUBLIC;

CREATE TRIGGER core_pull_decision_blockers_total BEFORE INSERT OR UPDATE OF blockers, blockers_total
  ON hub.core_pull_decision FOR EACH ROW EXECUTE FUNCTION hub.core_pull_decision_blockers_total();

DROP TRIGGER core_pull_decision_history ON hub.core_pull_decision;
CREATE TRIGGER core_pull_decision_history AFTER UPDATE OR DELETE ON hub.core_pull_decision
  FOR EACH ROW EXECUTE FUNCTION hub.keep_row('org', 'org_id', 'repo_id,number', '', '', '',
    'assessed_at,facts_built_at,source_changed_at,blockers_total');

UPDATE hub.core_pull_decision SET blockers_total = NULL;
ALTER TABLE hub.core_pull_decision ALTER COLUMN blockers_total SET NOT NULL;
