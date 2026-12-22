-- 20261222143700_work_start_history_granted_at: Keep the grant time a work VM start loses in hub.row_history (rule E-66).
-- requires: 20261218024906_work_start_history
-- requires: 20261219213156_work_start_granted_at
--
-- #1855 added `hub.work_start.granted_at`, the time of a ticket's grant, which `agent_hub.scheduler.diskroom.reservations`
-- counts by the partial index `work_start_granted_at` (WHERE `granted_at` IS NOT NULL). A ticket judged again loses its
-- grant and with it its time (`agent_hub.capacity.starts.dispatch` sets `target` and `granted_at` to NULL), so that a
-- void grant reserves no disk; the history trigger of `20261218024906_work_start_history` watched only `target` and
-- `closed_at` and so lost the grant's time. The trigger now watches `granted_at` as well and keeps its old value.
--
-- `granted_at` changes only together with `target` (a grant sets both, a void clears both; a close clears `target`
-- and keeps `granted_at`), so the trigger fires on exactly the updates it fired on before: the renewal of a live grant
-- and the poll of a waiting ticket still call no trigger function (M44 of docs/platform/hub-call-inventory.md,
-- ADR-1191). The previous hub code runs on this schema unchanged: the trigger only adds rows to `hub.row_history`.

DROP TRIGGER work_start_history ON hub.work_start;
CREATE TRIGGER work_start_history AFTER UPDATE ON hub.work_start
  FOR EACH ROW WHEN (OLD.target IS DISTINCT FROM NEW.target OR OLD.closed_at IS DISTINCT FROM NEW.closed_at
    OR OLD.granted_at IS DISTINCT FROM NEW.granted_at)
  EXECUTE FUNCTION hub.keep_row('session', 'session_id', 'seq', '', 'target,closed_at,granted_at', '');
