-- 20261218024906_work_start_history: Keep the overwritten grant and close of a work VM start in hub.row_history (rule E-66).
-- requires: 20261217193407_work_start_queue
--
-- `hub.work_start` is the only record of a work VM start's order, lease, retry time, grant and close: its poll route
-- writes no audit row of its own (`agent_hub.audit.generic_routes`, WORK-START). The admission overwrites the grant
-- (`target`) when a lease lapses, a grant is given back or the ticket closes (`agent_hub.capacity.starts.dispatch`), so
-- a history trigger keeps the old grant and close in `hub.row_history`, selected by the session like the export rule of
-- the table (`agent_hub.backup.tables`). It watches only `target` and `closed_at` and fires only when one of them
-- changes (the condition of `20261216070634_task_history_when`, ADR-1191): the renewal of a live grant and the poll of
-- a waiting ticket (every two seconds) move only `expires_at` and `retry_at` and call no trigger function at all, so
-- the measured call `POST /v1/device/work-start` (M44 of docs/platform/hub-call-inventory.md) adds work only on a
-- grant, a give-back and a close. The hub deletes no row (no DELETE grant), so the trigger is for updates only.
--
-- The previous hub code runs on this schema unchanged: the trigger only adds rows to `hub.row_history`.

CREATE TRIGGER work_start_history AFTER UPDATE ON hub.work_start
  FOR EACH ROW WHEN (OLD.target IS DISTINCT FROM NEW.target OR OLD.closed_at IS DISTINCT FROM NEW.closed_at)
  EXECUTE FUNCTION hub.keep_row('session', 'session_id', 'seq', '', 'target,closed_at', '');
