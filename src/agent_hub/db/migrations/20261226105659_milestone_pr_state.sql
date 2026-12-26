-- 20261226105659_milestone_pr_state: A pull request of a milestone keeps its state, so the milestone list counts it without reading the link rows (ADR-1191)
-- requires: 20261212151830_milestones
-- requires: 0093_pr_watch
--
-- `milestone_pr.state` is the state of ADR-1049 section 3 (`agent_hub.milestones.state.pr_state`): `missing` when the
-- link row is gone, `merged` or `closed` by its outcome or its watch, else `open`. The milestone list needs the figures
-- of every open milestone of an organization, up to 500 with 100 pull requests each; reading their link and watch rows
-- took hundreds of milliseconds, counting this column takes a few.
--
-- The database keeps the column in the transaction of every write of its inputs, for the live rows:
--   1. a pull request linked to a milestone (`milestone_pr_state_new`): its own value;
--   2. a link row written, deleted or its outcome changed (`pr_link_milestones`, `pr_link_milestones_outcome`);
--   3. a watch row that names or named an end (`pr_link_watch_milestones`, `pr_link_watch_milestones_state`,
--      `pr_link_watch_milestones_gone`).
-- An ended row keeps the value it had.
--
-- No writer of a link row or its watch waits for a row of `milestone_pr`: it holds link rows then and asks for the
-- audit lock or for the next link afterwards, so a wait closes a circle with whoever holds the row (`unlink_pr`, or
-- another writer with the same pull requests in another order). `milestone_pr_state_kept` takes the rows that are free
-- (`FOR NO KEY UPDATE SKIP LOCKED`) and leaves a held one as it is.
--
-- `milestone_pr_check` names every row whose value can be wrong, so that a reader can trust all the others: a row a
-- trigger found held, and a row just linked, since a writer that began before does not see it and ends the pull request
-- without it. A mark is only inserted, never unique, so no writer waits for another one's mark. The job
-- `milestones.evaluate` corrects the marked rows in every pass and removes a mark after 10 minutes, longer than any
-- transaction of the hub lives (`agent_hub.milestones.service.recheck`). The list counts the marked rows of an ended
-- milestone from their link rows; the open ones it counts from this column, and the job compares them with their link
-- rows in every pass (`evaluate_open`). A milestone itself and its parts read the link rows. A backup carries no marks: a restore
-- (`agent_hub.restoring`) runs alone, so its triggers give every live row the right value and mark none.
--
-- The existing rows get their value last: creating the triggers waits for every open write of `pr_link` and
-- `pr_link_watch` and holds new ones back until this migration commits, so the fill sees every end and none falls
-- between the two; they need no mark.
--
-- A change of the column alone keeps no version (`agent_hub.storage.history`: only `ended_at` and `ended_by` are
-- watched). The previous hub code writes the same rows and names the column nowhere: its default and the triggers fill
-- it.

ALTER TABLE hub.milestone_pr ADD COLUMN state text NOT NULL DEFAULT 'open'
  CHECK (state IN ('merged', 'open', 'closed', 'missing'));

CREATE TABLE hub.milestone_pr_check (
  id           bigint      GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
  milestone_id uuid        NOT NULL,
  link_id      uuid        NOT NULL,  -- the row of hub.milestone_pr; no foreign key, whose check could wait for it
  marked_at    timestamptz NOT NULL DEFAULT clock_timestamp()
);
CREATE INDEX milestone_pr_check_milestone ON hub.milestone_pr_check (milestone_id);
GRANT SELECT, INSERT, DELETE ON hub.milestone_pr_check TO {writer};

CREATE FUNCTION hub.milestone_pr_state(wg uuid, key_epoch integer, link_tag text) RETURNS text
  LANGUAGE sql STABLE SET search_path = pg_catalog, pg_temp AS $$
  SELECT COALESCE((
    SELECT CASE WHEN 'merged' IN (l.outcome, w.state) THEN 'merged'
                WHEN 'closed' IN (l.outcome, w.state) THEN 'closed'
                ELSE 'open' END
      FROM hub.pr_link l
      LEFT JOIN hub.pr_link_watch w ON w.wg_id = l.wg_id AND w.epoch = l.epoch AND w.tag = l.tag
     WHERE l.wg_id = wg AND l.epoch = key_epoch AND l.tag = link_tag), 'missing')
$$;
REVOKE ALL ON FUNCTION hub.milestone_pr_state(uuid, integer, text) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION hub.milestone_pr_state(uuid, integer, text) TO {writer};

CREATE FUNCTION hub.milestone_pr_state_new() RETURNS trigger
  LANGUAGE plpgsql SET search_path = pg_catalog, pg_temp AS $$
BEGIN
  NEW.state := hub.milestone_pr_state(NEW.wg_id, NEW.epoch, NEW.tag);
  IF current_setting('agent_hub.restoring', true) IS DISTINCT FROM 'on' THEN
    INSERT INTO hub.milestone_pr_check (milestone_id, link_id) VALUES (NEW.milestone_id, NEW.id);
  END IF;
  RETURN NEW;
END
$$;
REVOKE ALL ON FUNCTION hub.milestone_pr_state_new() FROM PUBLIC;
CREATE TRIGGER milestone_pr_state_new BEFORE INSERT ON hub.milestone_pr
  FOR EACH ROW WHEN (NEW.ended_at IS NULL) EXECUTE FUNCTION hub.milestone_pr_state_new();

CREATE FUNCTION hub.milestone_pr_state_kept() RETURNS trigger
  LANGUAGE plpgsql SET search_path = pg_catalog, pg_temp AS $$
DECLARE
  link    record := CASE WHEN TG_OP = 'DELETE' THEN OLD ELSE NEW END;
  linked  uuid[];
  free    uuid[];
  kept    text;
BEGIN
  linked := ARRAY(SELECT m.id FROM hub.milestone_pr m
    WHERE m.wg_id = link.wg_id AND m.epoch = link.epoch AND m.tag = link.tag AND m.ended_at IS NULL);
  IF cardinality(linked) = 0 THEN
    RETURN NULL;
  END IF;
  free := ARRAY(SELECT m.id FROM hub.milestone_pr m WHERE m.id = ANY (linked) AND m.ended_at IS NULL
    FOR NO KEY UPDATE SKIP LOCKED);
  IF cardinality(free) > 0 THEN  -- read after the lock, so it sees what the holder before committed
    kept := hub.milestone_pr_state(link.wg_id, link.epoch, link.tag);
    UPDATE hub.milestone_pr m SET state = kept WHERE m.id = ANY (free) AND m.state <> kept;
  END IF;
  IF cardinality(free) < cardinality(linked) THEN
    INSERT INTO hub.milestone_pr_check (milestone_id, link_id)
      SELECT m.milestone_id, m.id FROM hub.milestone_pr m WHERE m.id = ANY (linked) AND m.id <> ALL (free);
  END IF;
  RETURN NULL;
END
$$;
REVOKE ALL ON FUNCTION hub.milestone_pr_state_kept() FROM PUBLIC;
CREATE TRIGGER pr_link_milestones AFTER INSERT OR DELETE ON hub.pr_link
  FOR EACH ROW EXECUTE FUNCTION hub.milestone_pr_state_kept();
CREATE TRIGGER pr_link_milestones_outcome AFTER UPDATE OF outcome ON hub.pr_link
  FOR EACH ROW WHEN (OLD.outcome IS DISTINCT FROM NEW.outcome) EXECUTE FUNCTION hub.milestone_pr_state_kept();
CREATE TRIGGER pr_link_watch_milestones AFTER INSERT ON hub.pr_link_watch
  FOR EACH ROW WHEN (NEW.state IN ('merged', 'closed')) EXECUTE FUNCTION hub.milestone_pr_state_kept();
CREATE TRIGGER pr_link_watch_milestones_state AFTER UPDATE OF state ON hub.pr_link_watch
  FOR EACH ROW WHEN (OLD.state <> NEW.state
    AND (OLD.state IN ('merged', 'closed') OR NEW.state IN ('merged', 'closed')))
  EXECUTE FUNCTION hub.milestone_pr_state_kept();
CREATE TRIGGER pr_link_watch_milestones_gone AFTER DELETE ON hub.pr_link_watch
  FOR EACH ROW WHEN (OLD.state IN ('merged', 'closed')) EXECUTE FUNCTION hub.milestone_pr_state_kept();

UPDATE hub.milestone_pr SET state = hub.milestone_pr_state(wg_id, epoch, tag);
