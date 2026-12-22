-- 20261222120955_work_start_history_granted_at: Keep an overwritten grant time of a work VM start in hub.row_history as well (rule E-66)
-- requires: 20261219213156_work_start_granted_at
--
-- `granted_at` (20261219213156_work_start_granted_at) is overwritten with the grant: a grant judged again loses its
-- time (`agent_hub.capacity.starts.dispatch`), and a new grant on the same device writes a new time without changing
-- `target`. The trigger of 20261218024906_work_start_history watched only `target` and `closed_at`, so such an
-- overwritten time was lost. It now watches `granted_at` as well and still fires only when a watched column changes:
-- the renewal of a live grant and the poll of a waiting ticket move only `expires_at` and `retry_at` and call no
-- trigger function (M44 of docs/platform/hub-call-inventory.md).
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
