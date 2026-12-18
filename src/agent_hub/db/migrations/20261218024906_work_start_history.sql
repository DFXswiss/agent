-- 20261218024906_work_start_history: Keep the overwritten grant and close of a work VM start in hub.row_history (rule E-66).
-- requires: 20261217193407_work_start_queue
--
-- `hub.work_start` is the only record of a work VM start's order, lease, retry time, grant and close: its poll route
-- writes no audit row of its own (`agent_hub.audit.generic_routes`, WORK-START). The admission overwrites the grant
-- (`target`) when a lease lapses, a grant is given back or the ticket closes (`agent_hub.capacity.starts.dispatch`), so
-- the history trigger keeps the old row in `hub.row_history`, selected by the session like the export rule of the
-- table (`agent_hub.backup.tables`). `expires_at` and `retry_at` are its bump columns: every poll of a waiting ticket
-- (every two seconds) and every renewal of a live grant moves only them, and a version per poll would keep nothing but
-- a time (`hub.keep_row()`, `agent_hub.storage.history`). The hub deletes no row (no DELETE grant).
--
-- The previous hub code runs on this schema unchanged: the trigger only adds rows to `hub.row_history`.

CREATE TRIGGER work_start_history AFTER UPDATE OR DELETE ON hub.work_start
  FOR EACH ROW EXECUTE FUNCTION hub.keep_row('session', 'session_id', 'seq', '', '', '', 'expires_at,retry_at');
