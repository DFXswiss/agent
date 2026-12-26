-- 20261226171500_merge_obligation_open: The links of the open merge obligations, read without the ended ones (ADR-1191)
-- requires: 20261214132141_merge_obligation
--
-- `hub.merge_obligation` and `hub.merge_obligation_step` are append-only and an obligation ends with a step of its own
-- (`met`), so no partial index can hold the open ones: `GET /v1/workgroups/{wg}/pr-links?state=obligation` looked for
-- the end of every obligation the workgroup ever had, on every page and once more for its total.
--
-- `hub.merge_obligation_open`: one row per link of an obligation that is not met - its own link and the links attached
-- to it (step `linked`) -, kept by the trigger of every insert into the two tables, for every writer. The trigger looks
-- at the rows of the obligation that are there already, so the order of the inserts never matters, also not in a backup
-- restore, which fills the table from the restored obligations (no export carries it). An obligation of a core pull
-- request without a link has no row until a link is attached.
-- Concurrent writers: every writer of an obligation holds the global audit lock before it writes
-- (`agent_hub.tasks.obligations`), so no two of them change the rows of one obligation at once.
-- The previous hub code runs on this schema unchanged: its inserts go through the trigger, it never names the table.
-- Backfill: the links of every obligation that is not met.

CREATE TABLE hub.merge_obligation_open (
  obligation_id uuid    NOT NULL,
  wg_id         uuid    NOT NULL,
  epoch         integer NOT NULL,
  tag           text    NOT NULL,
  PRIMARY KEY (obligation_id, epoch, tag)
);
CREATE INDEX merge_obligation_open_wg ON hub.merge_obligation_open (wg_id, epoch, tag);

REVOKE ALL ON hub.merge_obligation_open FROM PUBLIC;
GRANT SELECT, INSERT, DELETE ON hub.merge_obligation_open TO {writer};

-- the inserted rows of one statement at once (ADR-1191: a report of a device writes a page of them in one statement)
CREATE FUNCTION hub.merge_obligation_open() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
  IF TG_TABLE_NAME = 'merge_obligation' THEN
    INSERT INTO hub.merge_obligation_open (obligation_id, wg_id, epoch, tag)
    SELECT f.id, f.wg_id, k.epoch, k.tag FROM fresh f
    CROSS JOIN LATERAL (
      SELECT f.epoch, f.tag WHERE f.tag IS NOT NULL
      UNION
      SELECT s.epoch, s.tag FROM hub.merge_obligation_step s WHERE s.obligation_id = f.id AND s.kind = 'linked'
    ) k
    WHERE NOT EXISTS (SELECT 1 FROM hub.merge_obligation_step m WHERE m.obligation_id = f.id AND m.kind = 'met')
    ON CONFLICT DO NOTHING;
  ELSE
    DELETE FROM hub.merge_obligation_open q USING fresh f WHERE f.kind = 'met' AND q.obligation_id = f.obligation_id;
    INSERT INTO hub.merge_obligation_open (obligation_id, wg_id, epoch, tag)
    SELECT o.id, o.wg_id, f.epoch, f.tag FROM fresh f JOIN hub.merge_obligation o ON o.id = f.obligation_id
    WHERE f.kind = 'linked' AND NOT EXISTS (
      SELECT 1 FROM hub.merge_obligation_step m WHERE m.obligation_id = f.obligation_id AND m.kind = 'met'
    )
    ON CONFLICT DO NOTHING;
  END IF;
  RETURN NULL;
END
$$;
REVOKE ALL ON FUNCTION hub.merge_obligation_open() FROM PUBLIC;
CREATE TRIGGER merge_obligation_open AFTER INSERT ON hub.merge_obligation
  REFERENCING NEW TABLE AS fresh FOR EACH STATEMENT EXECUTE FUNCTION hub.merge_obligation_open();
ALTER TABLE hub.merge_obligation ENABLE ALWAYS TRIGGER merge_obligation_open;
CREATE TRIGGER merge_obligation_step_open AFTER INSERT ON hub.merge_obligation_step
  REFERENCING NEW TABLE AS fresh FOR EACH STATEMENT EXECUTE FUNCTION hub.merge_obligation_open();
ALTER TABLE hub.merge_obligation_step ENABLE ALWAYS TRIGGER merge_obligation_step_open;

-- the backfill, after the triggers: an insert that waited for this migration's locks goes through them
INSERT INTO hub.merge_obligation_open (obligation_id, wg_id, epoch, tag)
SELECT o.id, o.wg_id, k.epoch, k.tag FROM hub.merge_obligation o
CROSS JOIN LATERAL (
  SELECT o.epoch, o.tag WHERE o.tag IS NOT NULL
  UNION
  SELECT s.epoch, s.tag FROM hub.merge_obligation_step s WHERE s.obligation_id = o.id AND s.kind = 'linked'
) k
WHERE NOT EXISTS (SELECT 1 FROM hub.merge_obligation_step m WHERE m.obligation_id = o.id AND m.kind = 'met')
ON CONFLICT DO NOTHING;
