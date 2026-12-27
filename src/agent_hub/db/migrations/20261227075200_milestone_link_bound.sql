-- 20261227075200_milestone_link_bound: a write of a link row corrects a bounded number of milestone rows (ADR-1191)
-- requires: 20261226105659_milestone_pr_state
--
-- `hub.milestone_pr_state_kept` corrected and marked every live row of `hub.milestone_pr` that names the written link.
-- One pull request can be in any number of ended milestones, so one write could take longer than 100 ms. Now a write
-- corrects at most 100 of these rows. When there are more, it sets one mark for the whole link in
-- `hub.milestone_pr_check`: its `milestone_id` is the nil UUID, which no milestone has, and its `link_id` is one of the
-- rows, which names the link (`wg_id`, `epoch`, `tag`).
--
-- Until such a mark is gone, the list reads every pull request of that link in an ended milestone from its link rows,
-- as it reads a marked row (`agent_hub.milestones.service.ended_counts`). The job `milestones.evaluate` corrects the
-- rows of the link page by page and removes the mark with the last page (`recheck`), so an open milestone is behind
-- for one pass of the job at most, as with a row that was held.
--
-- Nothing else changes: no writer waits for a row of `hub.milestone_pr`, the state is read after the lock, and a
-- restore (`agent_hub.restoring`), which runs alone and answers no request, gives every live row its value. The
-- triggers keep calling the function by its name. The previous hub code corrects the row such a mark names and removes
-- the mark after 10 minutes.

CREATE OR REPLACE FUNCTION hub.milestone_pr_state_kept() RETURNS trigger
  LANGUAGE plpgsql SET search_path = pg_catalog, pg_temp AS $$
DECLARE
  most    CONSTANT integer := 100;
  link    record := CASE WHEN TG_OP = 'DELETE' THEN OLD ELSE NEW END;
  bounded boolean := current_setting('agent_hub.restoring', true) IS DISTINCT FROM 'on';
  linked  uuid[];
  free    uuid[];
  kept    text;
BEGIN
  linked := ARRAY(SELECT m.id FROM hub.milestone_pr m
    WHERE m.wg_id = link.wg_id AND m.epoch = link.epoch AND m.tag = link.tag AND m.ended_at IS NULL
    LIMIT CASE WHEN bounded THEN most + 1 END);
  IF cardinality(linked) = 0 THEN
    RETURN NULL;
  END IF;
  IF bounded AND cardinality(linked) > most THEN
    INSERT INTO hub.milestone_pr_check (milestone_id, link_id)
      VALUES ('00000000-0000-0000-0000-000000000000', linked[1]);
    linked := linked[1:most];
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
