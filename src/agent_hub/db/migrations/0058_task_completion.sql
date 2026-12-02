-- 0058_task_completion: the system books a task as completed when the pull requests it opened ended (HOT-53; ADR on
-- task completion; 02-data-model.md section 2.4, 03-api.md section 6.1).
--
-- `pr_link.outcome` is what became of a pull request a task opened (a link with `session_id`): `merged` or `closed`,
-- reported by the device that registered it (`POST /v1/device/pr-outcomes`); NULL while it is open or nothing was
-- reported. `outcome_at` is GitHub's time of it (merged or closed), `outcome_seen_at` the hub's time of the report
-- that set it. Repository and number stay on the device, as for the link itself.
--
-- `task.completed_by` names who booked a closed task as completed: `user` (a person closed it), `system` (the platform,
-- after its pull requests ended) or `agent` (its own agent reported it done); NULL for a task that is not closed and
-- for one closed before this migration (unknown). Every path that leaves `closed` clears it.

ALTER TABLE hub.pr_link ADD COLUMN outcome text NULL CHECK (outcome IN ('merged', 'closed'));
ALTER TABLE hub.pr_link ADD COLUMN outcome_at timestamptz NULL;
ALTER TABLE hub.pr_link ADD COLUMN outcome_seen_at timestamptz NULL;
ALTER TABLE hub.pr_link ADD CONSTRAINT pr_link_outcome
  CHECK ((outcome IS NULL) = (outcome_at IS NULL) AND (outcome IS NULL) = (outcome_seen_at IS NULL));

ALTER TABLE hub.task ADD COLUMN completed_by text NULL CHECK (completed_by IN ('user', 'system', 'agent'));
ALTER TABLE hub.task ADD CONSTRAINT task_completed_by CHECK (completed_by IS NULL OR state = 'closed');
