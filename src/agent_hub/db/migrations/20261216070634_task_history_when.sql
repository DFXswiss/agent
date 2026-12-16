-- 20261216070634_task_history_when: The history triggers of hub.task and hub.session fire only for an update that changes a column they watch
-- requires: 20261210092540_row_history
-- requires: 20261210235036_retry_wait
-- requires: 20261211180655_workflows
-- requires: 20261212172315_issue_types
-- requires: 20261214072516_work_logs
-- requires: 20261214072649_boards
--
-- The five history triggers of `hub.task` and the one of `hub.session` call `hub.keep_row()` for every updated row.
-- Each watches a few columns (`agent_hub.storage.history.HISTORY`), and an update that changes none of them keeps
-- nothing: the function returns after it turned the old and the new row into JSON and compared them. Most updates of a
-- task or a session change none of them - a state change, a close, a stop, the time of the last activity -, so a page
-- of `POST /v1/device/pr-outcomes` that closes 50 tasks and stops their sessions made 300 such calls for nothing
-- (ADR-1191: every hub call within 100 ms).
--
-- Each of these update triggers now has the condition `WHEN (OLD.<column> IS DISTINCT FROM NEW.<column> OR ...)` over
-- its watched columns, so PostgreSQL calls the function only for an update that changed one of them. The rows of
-- `hub.row_history` stay the same: for the types of these columns (uuid, text, integer, bigint, boolean, timestamptz)
-- a value differs in SQL exactly when it differs in the JSON the function compares, and an update the condition passes
-- runs the function as before. A condition on NEW cannot stand on a trigger of deletes, so the trigger of the session
-- is split: `session_history` keeps its updates under the condition, `session_history_delete` its deletes, with the
-- same function and arguments. Names, arguments and events of the task's triggers stay as they were.

DROP TRIGGER task_history ON hub.task;
CREATE TRIGGER task_history AFTER UPDATE ON hub.task
  FOR EACH ROW WHEN (OLD.moved_at IS DISTINCT FROM NEW.moved_at OR OLD.move_after_turn IS DISTINCT FROM NEW.move_after_turn)
  EXECUTE FUNCTION hub.keep_row('task', 'id', 'id', '', 'moved_at,move_after_turn', '');

DROP TRIGGER task_history_workflow ON hub.task;
CREATE TRIGGER task_history_workflow AFTER UPDATE ON hub.task
  FOR EACH ROW WHEN (OLD.status_id IS DISTINCT FROM NEW.status_id OR OLD.resolution_id IS DISTINCT FROM NEW.resolution_id)
  EXECUTE FUNCTION hub.keep_row('task', 'id', 'id', '', 'status_id,resolution_id', '');

DROP TRIGGER task_history_tree ON hub.task;
CREATE TRIGGER task_history_tree AFTER UPDATE ON hub.task
  FOR EACH ROW WHEN (OLD.issue_type IS DISTINCT FROM NEW.issue_type OR OLD.type_id IS DISTINCT FROM NEW.type_id
    OR OLD.parent_id IS DISTINCT FROM NEW.parent_id OR OLD.color IS DISTINCT FROM NEW.color
    OR OLD.topic_id IS DISTINCT FROM NEW.topic_id)
  EXECUTE FUNCTION hub.keep_row('task', 'id', 'id', '', 'issue_type,type_id,parent_id,color,topic_id', '');

DROP TRIGGER task_history_rank ON hub.task;
CREATE TRIGGER task_history_rank AFTER UPDATE ON hub.task
  FOR EACH ROW WHEN (OLD.rank IS DISTINCT FROM NEW.rank)
  EXECUTE FUNCTION hub.keep_row('task', 'id', 'id', '', 'rank', '');

DROP TRIGGER task_history_time ON hub.task;
CREATE TRIGGER task_history_time AFTER UPDATE ON hub.task
  FOR EACH ROW WHEN (OLD.estimate_seconds IS DISTINCT FROM NEW.estimate_seconds
    OR OLD.remaining_seconds IS DISTINCT FROM NEW.remaining_seconds)
  EXECUTE FUNCTION hub.keep_row('task', 'id', 'id', '', 'estimate_seconds,remaining_seconds', '');

DROP TRIGGER session_history ON hub.session;
CREATE TRIGGER session_history AFTER UPDATE ON hub.session
  FOR EACH ROW WHEN (OLD.device_id IS DISTINCT FROM NEW.device_id OR OLD.vm_id IS DISTINCT FROM NEW.vm_id
    OR OLD.estimate_ms IS DISTINCT FROM NEW.estimate_ms OR OLD.placed_at IS DISTINCT FROM NEW.placed_at
    OR OLD.wait_until IS DISTINCT FROM NEW.wait_until OR OLD.wait_at IS DISTINCT FROM NEW.wait_at
    OR OLD.github_wait_until IS DISTINCT FROM NEW.github_wait_until
    OR OLD.github_wait_at IS DISTINCT FROM NEW.github_wait_at OR OLD.not_before IS DISTINCT FROM NEW.not_before
    OR OLD.retry_wait_until IS DISTINCT FROM NEW.retry_wait_until
    OR OLD.retry_wait_at IS DISTINCT FROM NEW.retry_wait_at
    OR OLD.release_requested_at IS DISTINCT FROM NEW.release_requested_at
    OR OLD.release_closed_at IS DISTINCT FROM NEW.release_closed_at
    OR OLD.release_target IS DISTINCT FROM NEW.release_target OR OLD.release_cut IS DISTINCT FROM NEW.release_cut
    OR OLD.release_event_id IS DISTINCT FROM NEW.release_event_id
    OR OLD.release_outcome IS DISTINCT FROM NEW.release_outcome
    OR OLD.release_need_mib IS DISTINCT FROM NEW.release_need_mib
    OR OLD.outside_claimed_at IS DISTINCT FROM NEW.outside_claimed_at
    OR OLD.outside_claim_position IS DISTINCT FROM NEW.outside_claim_position)
  EXECUTE FUNCTION hub.keep_row('session', 'id', 'id', '', 'device_id,vm_id,estimate_ms,placed_at,wait_until,wait_at,github_wait_until,github_wait_at,not_before,retry_wait_until,retry_wait_at,release_requested_at,release_closed_at,release_target,release_cut,release_event_id,release_outcome,release_need_mib,outside_claimed_at,outside_claim_position', '');
CREATE TRIGGER session_history_delete AFTER DELETE ON hub.session
  FOR EACH ROW EXECUTE FUNCTION hub.keep_row('session', 'id', 'id', '', 'device_id,vm_id,estimate_ms,placed_at,wait_until,wait_at,github_wait_until,github_wait_at,not_before,retry_wait_until,retry_wait_at,release_requested_at,release_closed_at,release_target,release_cut,release_event_id,release_outcome,release_need_mib,outside_claimed_at,outside_claim_position', '');
