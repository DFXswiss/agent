-- 20261222193551_pr_link_auto_merge_pull: the core pull request of a link's auto-merge setting, so an opt-out holds its pull request by one index probe (ADR-695 section 1)
-- requires: 20261211124936_auto_merge
-- requires: 20261214110324_core_pulls
-- requires: 0081_pr_involvement
--
-- ADR-695 section 1, amendment of 2026-12-22: an `off` of any link of a pull request holds for the pull request
-- (`agent_hub.merging.requests.off_at`). A link is a sealed tag (04-crypto.md section 4.11a); the hub ties it to a core
-- pull request by its newest involvement row with a task link among its 50 newest rows
-- (`agent_hub.merging.requests.NEWEST_ROW`, `NEWEST_ROWS`). Finding the links set `off` of one pull request that way
-- either built the set of every pull request held `off` in the hub or walked every involvement row of the pull request
-- (Review 2 of #2085 at 982bf3ce); this migration keeps the pull request on the setting row instead, so the check is one
-- probe of the partial index `pr_link_auto_merge_off`.
--
-- `repo_id`: the core repository (`hub.core_repo`) of the link's pull request, `number` its number; both or none,
-- none while the hub keeps no task link of the link's pull request (a repository it does not keep as core, another
-- organization) - as `hub.pr_link_watch` keeps them (20261221213001_pr_watch_pull, ADR-1137 section 8).
--
-- `hub.pr_link_auto_merge_pull()` keeps them current for every writer, also the previous hub code, which writes the
-- same rows without the two columns: before the insert of a setting row that names no pull request (a restore names
-- the exported one and keeps it) it sets them from the link's newest task link,
-- and after the insert of a task link (`hub.core_pull_task`) of an involvement row it sets them anew for that row's link
-- when the link has a setting row and its newest task link names another pull request. The previous hub code runs on
-- this schema unchanged. The row history of the table watches every column, so a changed pull request is kept like a
-- changed setting (rule E-66); the backfill below changes no setting.

ALTER TABLE hub.pr_link_auto_merge
  ADD COLUMN repo_id uuid NULL REFERENCES hub.core_repo (id),
  ADD COLUMN number integer NULL CHECK (number > 0),
  ADD CONSTRAINT pr_link_auto_merge_pull_both CHECK ((repo_id IS NULL) = (number IS NULL));

CREATE INDEX pr_link_auto_merge_off ON hub.pr_link_auto_merge (repo_id, number) WHERE setting = 'off';

CREATE FUNCTION hub.pr_link_auto_merge_pull() RETURNS trigger LANGUAGE plpgsql AS $$
DECLARE
  link_wg uuid;
  link_epoch integer;
  link_tag text;
  found_repo uuid;
  found_number integer;
BEGIN
  IF TG_TABLE_NAME = 'pr_link_auto_merge' THEN
    -- an insert that names the pull request keeps it: a restore inserts the setting rows before the involvement rows
    -- of their links (`agent_hub.backup.tables.RULES`), so nothing could be found yet (Review 2 of #2085 at 2884b2d9)
    IF NEW.repo_id IS NOT NULL THEN
      RETURN NEW;
    END IF;
    link_wg := NEW.wg_id;
    link_epoch := NEW.epoch;
    link_tag := NEW.tag;
  ELSE
    SELECT i.wg_id, i.epoch, i.tag INTO link_wg, link_epoch, link_tag FROM hub.pr_involvement i WHERE i.id = NEW.id;
    IF link_wg IS NULL OR NOT EXISTS (SELECT 1 FROM hub.pr_link_auto_merge s
        WHERE s.wg_id = link_wg AND s.epoch = link_epoch AND s.tag = link_tag) THEN
      RETURN NULL;
    END IF;
  END IF;
  -- the newest task link among the link's 50 newest involvement rows (`agent_hub.merging.requests.NEWEST_ROW`)
  SELECT ct.repo_id, ct.number INTO found_repo, found_number
    FROM (SELECT i.id, i.at FROM hub.pr_involvement i
          WHERE i.wg_id = link_wg AND i.epoch = link_epoch AND i.tag = link_tag
          ORDER BY i.at DESC, i.id DESC LIMIT 50) newest
    JOIN hub.core_pull_task ct ON ct.id = newest.id
    ORDER BY newest.at DESC, newest.id DESC LIMIT 1;
  IF TG_TABLE_NAME = 'pr_link_auto_merge' THEN
    NEW.repo_id := found_repo;
    NEW.number := found_number;
    RETURN NEW;
  END IF;
  IF found_repo IS NOT NULL THEN
    UPDATE hub.pr_link_auto_merge s SET repo_id = found_repo, number = found_number
      WHERE s.wg_id = link_wg AND s.epoch = link_epoch AND s.tag = link_tag
        AND (s.repo_id, s.number) IS DISTINCT FROM (found_repo, found_number);
  END IF;
  RETURN NULL;
END
$$;
REVOKE ALL ON FUNCTION hub.pr_link_auto_merge_pull() FROM PUBLIC;

CREATE TRIGGER pr_link_auto_merge_pull BEFORE INSERT ON hub.pr_link_auto_merge
  FOR EACH ROW EXECUTE FUNCTION hub.pr_link_auto_merge_pull();
CREATE TRIGGER core_pull_task_link_pull AFTER INSERT ON hub.core_pull_task
  FOR EACH ROW EXECUTE FUNCTION hub.pr_link_auto_merge_pull();

UPDATE hub.pr_link_auto_merge s SET repo_id = found.repo_id, number = found.number
  FROM hub.pr_link_auto_merge k
  CROSS JOIN LATERAL (
    SELECT ct.repo_id, ct.number
      FROM (SELECT i.id, i.at FROM hub.pr_involvement i
            WHERE i.wg_id = k.wg_id AND i.epoch = k.epoch AND i.tag = k.tag
            ORDER BY i.at DESC, i.id DESC LIMIT 50) newest
      JOIN hub.core_pull_task ct ON ct.id = newest.id
      ORDER BY newest.at DESC, newest.id DESC LIMIT 1
  ) found
  WHERE k.wg_id = s.wg_id AND k.epoch = s.epoch AND k.tag = s.tag;
