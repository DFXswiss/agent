-- 20270101185500_ci_placement_task: the task of a check of the hub's own queue, kept with its place in the queue
-- requires: 20261231140000_ci_placement_waits
--
-- The CI tab of a task shows its checks that wait for a device, page by page in the order of the queue
-- (`agent_hub.cicontrol.waits`). The order stands in `hub.ci_placement` and the task in `hub.ci_head`, so no index could
-- hold both, and each page read every waiting check of the task first. `task_id` is the `task_id` of the check's head,
-- which never changes; the index of 20270101185600_ci_placement_waiting finds a page by it.
--
-- `hub.ci_placement_task()` sets it before the insert of a placement with a check that names none, so one place keeps it
-- for every writer, also for the previous hub code, which runs on this schema unchanged. A restore names the exported
-- one. A check a device's controller handed over has no head and keeps null.
--
-- The update below fills the placements that have not ended: only they can wait. `ci_placement_history` watches the
-- columns it names, and `task_id` is none of them: the value repeats one of the head and is never overwritten (E-66).

ALTER TABLE hub.ci_placement ADD COLUMN task_id uuid;

CREATE FUNCTION hub.ci_placement_task() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
  SELECT h.task_id INTO NEW.task_id
    FROM hub.ci_check c JOIN hub.ci_head h ON h.id = c.head_id WHERE c.id = NEW.check_id;
  RETURN NEW;
END
$$;
REVOKE ALL ON FUNCTION hub.ci_placement_task() FROM PUBLIC;

CREATE TRIGGER ci_placement_task BEFORE INSERT ON hub.ci_placement
  FOR EACH ROW WHEN (NEW.check_id IS NOT NULL AND NEW.task_id IS NULL) EXECUTE FUNCTION hub.ci_placement_task();

UPDATE hub.ci_placement p SET task_id = h.task_id
  FROM hub.ci_check c JOIN hub.ci_head h ON h.id = c.head_id
  WHERE c.id = p.check_id AND p.state IN ('requested', 'placed', 'running');
