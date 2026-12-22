-- 20261222120955_work_start_history_granted_at: Keep an overwritten grant time of a work VM start in hub.row_history as well (rule E-66)
-- requires: 20261219213156_work_start_granted_at
-- requires: 20261218024906_work_start_history
--
-- `granted_at` (20261219213156_work_start_granted_at) is overwritten with the grant: every re-judgement of a ticket
-- first clears its grant and its time (`SET target=NULL,granted_at=NULL`, `agent_hub.capacity.starts.dispatch`) before
-- it grants again. The trigger of 20261218024906_work_start_history fired for that update, since `target` changed, but
-- `hub.keep_row` keeps only the watched columns (`target`, `closed_at`), so the overwritten time was lost. The trigger
-- now watches `granted_at` as well and still fires only when a watched column changes:
-- the renewal of a live grant and the poll of a waiting ticket move only `expires_at` and `retry_at` and call no
-- trigger function (V23 of docs/platform/hub-call-inventory.md).
--
-- The previous hub code runs on this schema unchanged: the trigger only adds rows to `hub.row_history`.

DROP TRIGGER work_start_history ON hub.work_start;
CREATE TRIGGER work_start_history AFTER UPDATE ON hub.work_start
  FOR EACH ROW WHEN (
    OLD.target IS DISTINCT FROM NEW.target
    OR OLD.granted_at IS DISTINCT FROM NEW.granted_at
    OR OLD.closed_at IS DISTINCT FROM NEW.closed_at
  )
  EXECUTE FUNCTION hub.keep_row('session', 'session_id', 'seq', '', 'target,granted_at,closed_at', '');
