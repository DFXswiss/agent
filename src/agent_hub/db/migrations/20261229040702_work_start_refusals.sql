-- 20261229040702_work_start_refusals: why a VM start got no VM, kept for its workgroup (ADR-097)
-- requires: 20261228133052_work_start_vault_items
-- requires: 20261219213156_work_start_granted_at
--
-- A session reads why the hub gave a test VM or a work VM of its workgroup none (`agent_hub.analysis.starts`).
-- `held` is the reason, the time and the figures of disk, memory and cores of the ticket's last judgement, written by
-- the statement that writes `reason` (`agent_hub.capacity.held.kept`); NULL on a ticket judged by the previous hub
-- code. `wg_id` and `task_id` are the workgroup and the task of the row's session. The trigger `work_start_wg` sets
-- them before every insert, so no writer names them: the previous hub code runs on this schema unchanged. An export from
-- before this migration is not restored here: the restore refuses a file of another set of migrations (`schema`,
-- `agent_hub.backup.restore`). A session never changes its workgroup or its task, so a page of starts names the task
-- without a read of `hub.session`. The index `work_start_wg` holds the starts without a grant per workgroup, the newest
-- first. `page_key` is a random UUID per row that orders the starts of one moment and stands in the cursor of a page:
-- `seq` counts the starts of every organization, so no answer names it.
--
-- The trigger `work_start_history` does not watch `held`: it moves with every judgement, every 3 s, and only the
-- figures of the last one are asked for.
--
-- Back-fill: one update of every row (one per VM start since 20261217193407_work_start_queue). The hub is stopped
-- while it migrates (runbooks/platform-release.md steps 4 and 5), so no request waits for it, nor for the index.

ALTER TABLE hub.work_start ADD COLUMN held jsonb, ADD COLUMN wg_id uuid, ADD COLUMN task_id uuid,
  ADD COLUMN page_key uuid NOT NULL DEFAULT gen_random_uuid();

CREATE FUNCTION hub.work_start_wg() RETURNS trigger
  LANGUAGE plpgsql SET search_path = pg_catalog, pg_temp AS $$
BEGIN
  SELECT s.wg_id, s.task_id INTO NEW.wg_id, NEW.task_id FROM hub.session s WHERE s.id = NEW.session_id;
  RETURN NEW;
END
$$;

CREATE TRIGGER work_start_wg BEFORE INSERT ON hub.work_start
  FOR EACH ROW EXECUTE FUNCTION hub.work_start_wg();

UPDATE hub.work_start w SET wg_id = s.wg_id, task_id = s.task_id FROM hub.session s WHERE s.id = w.session_id;
ALTER TABLE hub.work_start ALTER COLUMN wg_id SET NOT NULL, ALTER COLUMN task_id SET NOT NULL;

CREATE INDEX work_start_wg ON hub.work_start (wg_id, created_at DESC, page_key DESC)
  WHERE granted_at IS NULL AND kind IN ('work', 'run');
