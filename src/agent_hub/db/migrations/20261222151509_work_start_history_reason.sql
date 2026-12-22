-- 20261222151509_work_start_history_reason: Keep the overwritten wait reason, size and grant time of a work start in hub.row_history (rule E-66, ADR-1776)
-- requires: 20261218024906_work_start_history
-- requires: 20261219103000_run_placement
-- requires: 20261219213156_work_start_granted_at
--
-- A grant of a work start - also the placement of a test run (`agent_hub.runplace.store.place`) - clears the ticket's
-- wait `reason`, a later judgement replaces it with another one and voids the grant's time `granted_at` of #1855
-- (`agent_hub.capacity.starts.dispatch`), and a placement sets the size of its target's class (`memory_mib`). The
-- history trigger of `20261218024906_work_start_history` watched only `target` and `closed_at`, and `hub.keep_row`
-- keeps on an update only the old values of the changed watched columns, so the overwritten reason, size and grant time
-- were lost (E-66). The trigger now watches `reason`, `memory_mib` and `granted_at` as well and fires when one of the
-- five changes: a grant keeps the old reason with the old grant, a placement the old size, a new judgement the reason
-- and the grant time before it. A poll that only renews the lease or moves the retry time, and a judgement that names
-- the same reason again, still call no trigger function (ADR-1191).
--
-- The previous hub code runs on this schema unchanged: the trigger only adds rows to `hub.row_history`.

DROP TRIGGER work_start_history ON hub.work_start;
CREATE TRIGGER work_start_history AFTER UPDATE ON hub.work_start
  FOR EACH ROW WHEN (OLD.target IS DISTINCT FROM NEW.target OR OLD.closed_at IS DISTINCT FROM NEW.closed_at
    OR OLD.reason IS DISTINCT FROM NEW.reason OR OLD.memory_mib IS DISTINCT FROM NEW.memory_mib
    OR OLD.granted_at IS DISTINCT FROM NEW.granted_at)
  EXECUTE FUNCTION hub.keep_row('session', 'session_id', 'seq', '', 'target,closed_at,reason,memory_mib,granted_at', '');
