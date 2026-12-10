-- 20261210163000_session_access_history: the hub keeps every access order of a session it replaces (E-66, KONZEPT
-- E-73, ADR-818 section 5; 02-data-model.md section 2.10).
-- requires: 20261210092540_row_history
-- requires: 20261210100509_access_decisions
--
-- `hub.session_access` holds one row per session, overwritten by each new order of the hub. The decision log
-- `hub.access_decision` keeps every decision, but not the order's `cause` and `placed_at`; the trigger of
-- `hub.keep_row()` keeps the replaced row in `hub.row_history`, selected by its session, as for the other tables of
-- `agent_hub.storage.history.HISTORY`. The hub never deletes a row of the table; the trigger covers a delete as well.

CREATE TRIGGER session_access_history AFTER UPDATE OR DELETE ON hub.session_access
  FOR EACH ROW EXECUTE FUNCTION hub.keep_row('session', 'session_id', 'session_id', '', '', '');
