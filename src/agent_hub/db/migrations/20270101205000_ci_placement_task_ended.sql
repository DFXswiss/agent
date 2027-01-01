-- 20270101205000_ci_placement_task_ended: the task of the hub's own checks that had ended before the hub kept it
-- requires: 20270101185500_ci_placement_task
--
-- 20270101185500_ci_placement_task filled `hub.ci_placement.task_id` only for the placements that had not ended. A reader
-- who turned to the page behind a check that had ended by then was refused, since the cursor is found by its task
-- (`agent_hub.cicontrol.waits`), and a restore set the value the export did not have, by the trigger `ci_placement_task`.
-- This fills the ended ones as well, so every placement with a check names its task: null stands only for a check a
-- device's controller handed over, which has no head.
--
-- Nothing else writes an ended placement, and the update changes no value that was there: `ci_placement_history` watches
-- the columns it names, and `task_id` is none of them (E-66). The previous hub code runs on this schema unchanged.

UPDATE hub.ci_placement p SET task_id = h.task_id
  FROM hub.ci_check c JOIN hub.ci_head h ON h.id = c.head_id
  WHERE c.id = p.check_id AND p.task_id IS NULL;
