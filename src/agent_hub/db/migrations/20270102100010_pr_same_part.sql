-- 20270102100010_pr_same_part: the tags devices named as one pull request, and the tasks that took part under any of them with their newest time and their number
-- requires: 0019_session_context
-- requires: 0081_pr_involvement
-- requires: 20270102011538_pr_task_part
--
-- A pull request has a tag under each key epoch of a workgroup. `pr_task_part` and `pr_part_total` hold its tasks per
-- tag, so a request that names several tags still put them in order and counted them while the hub answered, which
-- KONZEPT E-101 forbids. Devices name the tags that are one pull request with each link and each involvement row
-- (`aliases`, `agent_hub.contexts.same`). `pr_same_tag` keeps what they named, whether a link stands under the tag or
-- not: each tag with the one tag that stands for all of them. `pr_same_part` and `pr_same_total` hold under that tag
-- what `pr_task_part` and `pr_part_total` hold under a single one.
--
-- The hub writes `pr_same_tag` under the workgroup's lock of `agent_hub.contexts.same`. It writes the row of the tag
-- that stands for all last, and that row fires the trigger that derives the pull request again. A change of a part
-- derives the one task again. Both triggers run at the commit (deferred), as those of `pr_task_part` do, because a
-- request holds other locks before.
--
-- Locks: a part is written under the lock of its place's number, held to the commit, and the trigger of `pr_task_part`
-- runs after every trigger of the links and rows. So each transaction holds its places before it locks a pull request.
-- A naming locks the numbers of all its places in one order. Of a naming and a part that come at once, the second one
-- therefore sees what the first stored.
--
-- The functions run as their owner: no other code writes the two derived tables. Additive: the previous hub code starts
-- on this schema and names none of the three. What links are already marked as one pull request is taken over here.

LOCK TABLE hub.pr_link, hub.pr_involvement IN SHARE ROW EXCLUSIVE MODE;

CREATE TABLE hub.pr_same_tag (
  wg_id      uuid    NOT NULL,
  epoch      integer NOT NULL,
  tag        text    NOT NULL,
  same_epoch integer NOT NULL,  -- the tag that stands for all tags of the pull request, itself among them
  same_tag   text    NOT NULL,
  PRIMARY KEY (wg_id, epoch, tag)
);
CREATE INDEX pr_same_tag_root ON hub.pr_same_tag (wg_id, same_epoch, same_tag);
REVOKE ALL ON hub.pr_same_tag FROM PUBLIC;
GRANT SELECT, INSERT, UPDATE ON hub.pr_same_tag TO {writer};

CREATE TABLE hub.pr_same_part (
  wg_id   uuid        NOT NULL,
  epoch   integer     NOT NULL,  -- with `tag` the one that stands for all
  tag     text        NOT NULL,
  task_id uuid        NOT NULL,
  at      timestamptz NOT NULL,  -- when the task last took part under any of the tags
  PRIMARY KEY (wg_id, epoch, tag, task_id)
);
CREATE INDEX pr_same_part_order ON hub.pr_same_part (wg_id, epoch, tag, at, task_id);
REVOKE ALL ON hub.pr_same_part FROM PUBLIC;
GRANT SELECT ON hub.pr_same_part TO {writer};

CREATE TABLE hub.pr_same_total (
  wg_id uuid    NOT NULL,
  epoch integer NOT NULL,
  tag   text    NOT NULL,
  tasks integer NOT NULL CHECK (tasks >= 0),  -- 0 only inside a transaction
  PRIMARY KEY (wg_id, epoch, tag)
);
REVOKE ALL ON hub.pr_same_total FROM PUBLIC;
GRANT SELECT ON hub.pr_same_total TO {writer};

INSERT INTO hub.pr_same_tag (wg_id, epoch, tag, same_epoch, same_tag)
  SELECT l.wg_id, l.epoch, l.tag, coalesce(l.same_epoch, l.epoch), coalesce(l.same_tag, l.tag)
    FROM hub.pr_link l
    WHERE l.same_tag IS NOT NULL OR EXISTS (
      SELECT 1 FROM hub.pr_link m WHERE m.wg_id = l.wg_id AND m.same_epoch = l.epoch AND m.same_tag = l.tag);
INSERT INTO hub.pr_same_part (wg_id, epoch, tag, task_id, at)
  SELECT s.wg_id, s.same_epoch, s.same_tag, p.task_id, max(p.at)
    FROM hub.pr_same_tag s
    JOIN hub.pr_task_part p ON p.wg_id = s.wg_id AND p.epoch = s.epoch AND p.tag = s.tag
    GROUP BY s.wg_id, s.same_epoch, s.same_tag, p.task_id;
INSERT INTO hub.pr_same_total (wg_id, epoch, tag, tasks)
  SELECT wg_id, epoch, tag, count(*) FROM hub.pr_same_part GROUP BY wg_id, epoch, tag;

-- A naming: the whole pull request again, from the parts of its tags.
CREATE FUNCTION hub.pr_same_settle() RETURNS trigger
  LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, pg_temp AS $$
DECLARE
  k record;
BEGIN
  FOR k IN
    SELECT s.epoch, s.tag FROM hub.pr_same_tag s
      WHERE s.wg_id = NEW.wg_id AND s.same_epoch = NEW.epoch AND s.same_tag = NEW.tag
      ORDER BY s.epoch, s.tag
  LOOP
    LOOP
      PERFORM 1 FROM hub.pr_part_total t WHERE t.wg_id = NEW.wg_id AND t.epoch = k.epoch AND t.tag = k.tag FOR UPDATE;
      EXIT WHEN FOUND;
      INSERT INTO hub.pr_part_total (wg_id, epoch, tag, tasks) VALUES (NEW.wg_id, k.epoch, k.tag, 0)
        ON CONFLICT (wg_id, epoch, tag) DO NOTHING;
      EXIT WHEN FOUND;
    END LOOP;
  END LOOP;
  -- a tag that stood for a part of them until now is one of them
  DELETE FROM hub.pr_same_part p USING hub.pr_same_tag s
    WHERE s.wg_id = NEW.wg_id AND s.same_epoch = NEW.epoch AND s.same_tag = NEW.tag
      AND p.wg_id = s.wg_id AND p.epoch = s.epoch AND p.tag = s.tag;
  DELETE FROM hub.pr_same_total t USING hub.pr_same_tag s
    WHERE s.wg_id = NEW.wg_id AND s.same_epoch = NEW.epoch AND s.same_tag = NEW.tag
      AND t.wg_id = s.wg_id AND t.epoch = s.epoch AND t.tag = s.tag;
  INSERT INTO hub.pr_same_part (wg_id, epoch, tag, task_id, at)
    SELECT NEW.wg_id, NEW.epoch, NEW.tag, p.task_id, max(p.at)
      FROM hub.pr_same_tag s
      JOIN hub.pr_task_part p ON p.wg_id = s.wg_id AND p.epoch = s.epoch AND p.tag = s.tag
      WHERE s.wg_id = NEW.wg_id AND s.same_epoch = NEW.epoch AND s.same_tag = NEW.tag
      GROUP BY p.task_id;
  INSERT INTO hub.pr_same_total (wg_id, epoch, tag, tasks)
    SELECT p.wg_id, p.epoch, p.tag, count(*) FROM hub.pr_same_part p
      WHERE p.wg_id = NEW.wg_id AND p.epoch = NEW.epoch AND p.tag = NEW.tag
      GROUP BY p.wg_id, p.epoch, p.tag;
  DELETE FROM hub.pr_part_total t USING hub.pr_same_tag s
    WHERE s.wg_id = NEW.wg_id AND s.same_epoch = NEW.epoch AND s.same_tag = NEW.tag
      AND t.wg_id = s.wg_id AND t.epoch = s.epoch AND t.tag = s.tag AND t.tasks = 0;
  RETURN NULL;
END
$$;
REVOKE ALL ON FUNCTION hub.pr_same_settle() FROM PUBLIC;

-- A part that came, moved or went: its task again, in the pull request its tag belongs to, if one was named.
CREATE FUNCTION hub.pr_same_keep() RETURNS trigger
  LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, pg_temp AS $$
DECLARE
  k record;
  g record;
  newest timestamptz;
BEGIN
  IF TG_OP = 'DELETE' THEN
    k := OLD;
  ELSE
    k := NEW;
  END IF;
  SELECT s.same_epoch AS epoch, s.same_tag AS tag INTO g FROM hub.pr_same_tag s
    WHERE s.wg_id = k.wg_id AND s.epoch = k.epoch AND s.tag = k.tag;
  IF NOT FOUND THEN
    RETURN NULL;
  END IF;
  LOOP
    PERFORM 1 FROM hub.pr_same_total t WHERE t.wg_id = k.wg_id AND t.epoch = g.epoch AND t.tag = g.tag FOR UPDATE;
    EXIT WHEN FOUND;
    INSERT INTO hub.pr_same_total (wg_id, epoch, tag, tasks) VALUES (k.wg_id, g.epoch, g.tag, 0)
      ON CONFLICT (wg_id, epoch, tag) DO NOTHING;
    EXIT WHEN FOUND;
  END LOOP;
  newest := (SELECT max(p.at) FROM hub.pr_same_tag s
    JOIN hub.pr_task_part p ON p.wg_id = s.wg_id AND p.epoch = s.epoch AND p.tag = s.tag AND p.task_id = k.task_id
    WHERE s.wg_id = k.wg_id AND s.same_epoch = g.epoch AND s.same_tag = g.tag);
  IF newest IS NULL THEN
    DELETE FROM hub.pr_same_part p
      WHERE p.wg_id = k.wg_id AND p.epoch = g.epoch AND p.tag = g.tag AND p.task_id = k.task_id;
    IF FOUND THEN
      UPDATE hub.pr_same_total t SET tasks = t.tasks - 1
        WHERE t.wg_id = k.wg_id AND t.epoch = g.epoch AND t.tag = g.tag;
    END IF;
    DELETE FROM hub.pr_same_total t
      WHERE t.wg_id = k.wg_id AND t.epoch = g.epoch AND t.tag = g.tag AND t.tasks = 0;
  ELSE
    INSERT INTO hub.pr_same_part (wg_id, epoch, tag, task_id, at)
      VALUES (k.wg_id, g.epoch, g.tag, k.task_id, newest) ON CONFLICT (wg_id, epoch, tag, task_id) DO NOTHING;
    IF NOT FOUND THEN
      UPDATE hub.pr_same_part p SET at = newest
        WHERE p.wg_id = k.wg_id AND p.epoch = g.epoch AND p.tag = g.tag AND p.task_id = k.task_id AND p.at <> newest;
    ELSE
      UPDATE hub.pr_same_total t SET tasks = t.tasks + 1
        WHERE t.wg_id = k.wg_id AND t.epoch = g.epoch AND t.tag = g.tag;
    END IF;
  END IF;
  RETURN NULL;
END
$$;
REVOKE ALL ON FUNCTION hub.pr_same_keep() FROM PUBLIC;

CREATE CONSTRAINT TRIGGER pr_same_tag_settle
  AFTER INSERT OR UPDATE ON hub.pr_same_tag
  DEFERRABLE INITIALLY DEFERRED FOR EACH ROW WHEN (NEW.epoch = NEW.same_epoch AND NEW.tag = NEW.same_tag)
  EXECUTE FUNCTION hub.pr_same_settle();
CREATE CONSTRAINT TRIGGER pr_task_part_same
  AFTER INSERT OR DELETE OR UPDATE OF at ON hub.pr_task_part
  DEFERRABLE INITIALLY DEFERRED FOR EACH ROW EXECUTE FUNCTION hub.pr_same_keep();
ALTER TABLE hub.pr_same_tag ENABLE ALWAYS TRIGGER pr_same_tag_settle;
ALTER TABLE hub.pr_task_part ENABLE ALWAYS TRIGGER pr_task_part_same;
