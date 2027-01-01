-- 20270101205000_ci_placement_task_ended: a placement that comes in ended keeps the task it names, also none
-- requires: 20270101185500_ci_placement_task
--
-- 20270101185500_ci_placement_task filled `hub.ci_placement.task_id` only for the placements that had not ended, so one
-- that had ended before has none. A restore inserts it as the export names it, and the trigger `ci_placement_task` then
-- set the task of its head, so the restored row was not the exported one. The trigger now sets it only for a placement
-- that has not ended: a check comes into the queue `requested`, and only such a one can wait. That holds for the
-- previous hub code as well, which runs on this schema unchanged. The function stays as it is and no row is changed.

DROP TRIGGER ci_placement_task ON hub.ci_placement;
CREATE TRIGGER ci_placement_task BEFORE INSERT ON hub.ci_placement
  FOR EACH ROW WHEN (NEW.check_id IS NOT NULL AND NEW.task_id IS NULL
    AND NEW.state IN ('requested', 'placed', 'running'))
  EXECUTE FUNCTION hub.ci_placement_task();
