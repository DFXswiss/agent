-- 20270102011538_pr_task_part: the tasks that took part in a pull request with their newest time and their number, kept with every change so that no request counts them
-- requires: 0019_session_context
-- requires: 0081_pr_involvement
--
-- KONZEPT E-101 wants what a page shows kept in the hub's database before a page asks for it. The list of the tasks that
-- took part in a pull request (`agent_hub.contexts.took_part`) was put in order and counted while the hub answered.
-- `pr_task_part` holds one row per place (a workgroup, a key epoch and a tag) and task with the time the task last took
-- part, its newest involvement row or its link, and `pr_part_total` the number of these tasks per place.
--
-- The triggers of the two sources keep both with every change, removals included, whoever makes it. They run at the
-- commit (deferred): a registration stores its rows before it waits for the audit lock, and a row of a place locked
-- from then on would make two registrations of one place wait for each other. The row of the place's number is locked
-- first and the sources are read in a later statement, so of two commits for one place the second sees what the first
-- stored. A part is derived from the sources again and never counted up, so a change told twice counts once.
--
-- The functions run as their owner: no other code writes the two tables. The triggers are enabled always, so a restore,
-- which carries the sources alone, fills both again. Additive: the previous hub code starts on this schema, names
-- neither table, and its writes keep them through the triggers. No foreign key: the rows of a deleted task go with its
-- sources.

LOCK TABLE hub.pr_link, hub.pr_involvement IN SHARE ROW EXCLUSIVE MODE;

CREATE TABLE hub.pr_task_part (
  wg_id   uuid        NOT NULL,
  epoch   integer     NOT NULL,
  tag     text        NOT NULL,
  task_id uuid        NOT NULL,
  at      timestamptz NOT NULL,  -- when the task last took part
  PRIMARY KEY (wg_id, epoch, tag, task_id)
);
CREATE INDEX pr_task_part_order ON hub.pr_task_part (wg_id, epoch, tag, at, task_id);
REVOKE ALL ON hub.pr_task_part FROM PUBLIC;
GRANT SELECT ON hub.pr_task_part TO {writer};

CREATE TABLE hub.pr_part_total (
  wg_id uuid    NOT NULL,
  epoch integer NOT NULL,
  tag   text    NOT NULL,
  tasks integer NOT NULL CHECK (tasks >= 0),  -- 0 only inside a transaction: a place without a task has no row
  PRIMARY KEY (wg_id, epoch, tag)
);
REVOKE ALL ON hub.pr_part_total FROM PUBLIC;
GRANT SELECT ON hub.pr_part_total TO {writer};

INSERT INTO hub.pr_task_part (wg_id, epoch, tag, task_id, at)
  SELECT s.wg_id, s.epoch, s.tag, s.task_id, max(s.at)
    FROM (SELECT wg_id, epoch, tag, task_id, at FROM hub.pr_involvement
          UNION ALL SELECT wg_id, epoch, tag, task_id, created_at FROM hub.pr_link) s
    GROUP BY s.wg_id, s.epoch, s.tag, s.task_id;
INSERT INTO hub.pr_part_total (wg_id, epoch, tag, tasks)
  SELECT wg_id, epoch, tag, count(*) FROM hub.pr_task_part GROUP BY wg_id, epoch, tag;

CREATE FUNCTION hub.pr_task_part_keep() RETURNS trigger
  LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, pg_temp AS $$
DECLARE
  k record;
  newest timestamptz;
BEGIN
  FOR k IN
    SELECT DISTINCT r.wg_id, r.epoch, r.tag, r.task_id
      FROM (VALUES (OLD.wg_id, OLD.epoch, OLD.tag, OLD.task_id), (NEW.wg_id, NEW.epoch, NEW.tag, NEW.task_id))
        AS r(wg_id, epoch, tag, task_id)
      WHERE r.wg_id IS NOT NULL
      ORDER BY r.wg_id, r.epoch, r.tag, r.task_id
  LOOP
    -- locked and not written: many rows of one place in one transaction leave one version of its number per new task
    LOOP
      PERFORM 1 FROM hub.pr_part_total t WHERE t.wg_id = k.wg_id AND t.epoch = k.epoch AND t.tag = k.tag FOR UPDATE;
      EXIT WHEN FOUND;
      INSERT INTO hub.pr_part_total (wg_id, epoch, tag, tasks) VALUES (k.wg_id, k.epoch, k.tag, 0)
        ON CONFLICT (wg_id, epoch, tag) DO NOTHING;
      EXIT WHEN FOUND;
    END LOOP;
    newest := greatest(
      (SELECT i.at FROM hub.pr_involvement i
         WHERE i.wg_id = k.wg_id AND i.epoch = k.epoch AND i.tag = k.tag AND i.task_id = k.task_id
         ORDER BY i.at DESC LIMIT 1),
      (SELECT l.created_at FROM hub.pr_link l
         WHERE l.wg_id = k.wg_id AND l.epoch = k.epoch AND l.tag = k.tag AND l.task_id = k.task_id));
    IF newest IS NULL THEN
      DELETE FROM hub.pr_task_part p
        WHERE p.wg_id = k.wg_id AND p.epoch = k.epoch AND p.tag = k.tag AND p.task_id = k.task_id;
      IF FOUND THEN
        UPDATE hub.pr_part_total t SET tasks = t.tasks - 1
          WHERE t.wg_id = k.wg_id AND t.epoch = k.epoch AND t.tag = k.tag;
      END IF;
      DELETE FROM hub.pr_part_total t
        WHERE t.wg_id = k.wg_id AND t.epoch = k.epoch AND t.tag = k.tag AND t.tasks = 0;
    ELSE
      INSERT INTO hub.pr_task_part (wg_id, epoch, tag, task_id, at)
        VALUES (k.wg_id, k.epoch, k.tag, k.task_id, newest) ON CONFLICT (wg_id, epoch, tag, task_id) DO NOTHING;
      IF NOT FOUND THEN
        UPDATE hub.pr_task_part p SET at = newest
          WHERE p.wg_id = k.wg_id AND p.epoch = k.epoch AND p.tag = k.tag AND p.task_id = k.task_id
            AND p.at <> newest;
      ELSE
        UPDATE hub.pr_part_total t SET tasks = t.tasks + 1
          WHERE t.wg_id = k.wg_id AND t.epoch = k.epoch AND t.tag = k.tag;
      END IF;
    END IF;
  END LOOP;
  RETURN NULL;
END
$$;
REVOKE ALL ON FUNCTION hub.pr_task_part_keep() FROM PUBLIC;

CREATE CONSTRAINT TRIGGER pr_involvement_task_part
  AFTER INSERT OR DELETE OR UPDATE OF wg_id, epoch, tag, task_id, at ON hub.pr_involvement
  DEFERRABLE INITIALLY DEFERRED FOR EACH ROW EXECUTE FUNCTION hub.pr_task_part_keep();
CREATE CONSTRAINT TRIGGER pr_link_task_part
  AFTER INSERT OR DELETE OR UPDATE OF wg_id, epoch, tag, task_id, created_at ON hub.pr_link
  DEFERRABLE INITIALLY DEFERRED FOR EACH ROW EXECUTE FUNCTION hub.pr_task_part_keep();
ALTER TABLE hub.pr_involvement ENABLE ALWAYS TRIGGER pr_involvement_task_part;
ALTER TABLE hub.pr_link ENABLE ALWAYS TRIGGER pr_link_task_part;
