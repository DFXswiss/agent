-- 20261227070500_task_mode_wg: the workgroup of a task on the rows of its working modes (ADR-1191)
-- requires: 0057_task_modes
--
-- `GET /v1/monitors` (`agent_hub.monitor.routes`) reads the tasks whose mode `monitor` is on. A mode named no
-- workgroup, so the read took every switched-on monitor of the platform and grew with those the caller does not read.
-- `hub.task_mode.wg_id` is the workgroup of the row's task, and the index `task_mode_monitor` holds the switched-on
-- monitors per workgroup, the last switched on first.
--
-- The trigger `task_mode_wg` sets it before every insert from the task, so no writer names it: the previous hub code
-- runs on this schema unchanged, and an export without the column is restored whole. A task never changes its
-- workgroup.
--
-- Back-fill: one update of every row of a small table (one row per task and mode ever chosen). The hub is stopped while
-- it migrates (runbooks/platform-release.md steps 4 and 5), so no request waits for it, nor for the index.

ALTER TABLE hub.task_mode ADD COLUMN wg_id uuid;

CREATE FUNCTION hub.task_mode_wg() RETURNS trigger
  LANGUAGE plpgsql SET search_path = pg_catalog, pg_temp AS $$
BEGIN
  NEW.wg_id := (SELECT t.wg_id FROM hub.task t WHERE t.id = NEW.task_id);
  RETURN NEW;
END
$$;

CREATE TRIGGER task_mode_wg BEFORE INSERT ON hub.task_mode
  FOR EACH ROW EXECUTE FUNCTION hub.task_mode_wg();

UPDATE hub.task_mode m SET wg_id = t.wg_id FROM hub.task t WHERE t.id = m.task_id;
ALTER TABLE hub.task_mode ALTER COLUMN wg_id SET NOT NULL;

CREATE INDEX task_mode_monitor ON hub.task_mode (wg_id, changed_at DESC, task_id DESC)
  WHERE mode = 'monitor' AND state = 'on';
