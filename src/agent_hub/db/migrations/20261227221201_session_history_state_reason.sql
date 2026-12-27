-- 20261227221201_session_history_state_reason: Keep the overwritten state reason of a session in hub.row_history (rule E-66)
-- requires: 20261216070634_task_history_when
--
-- A child that waits without a device names in `state_reason` why the last judgement placed it nowhere (ADR-2928). The
-- next judgement replaces that reason and a placement clears it (`agent_hub.sessions.child_retry`, `keep_reason` and
-- `place`), both without a transition or an audit row, so the overwritten reason was lost (E-66). The history triggers
-- of `hub.session` now watch `state_reason` as well, after the columns they watched since
-- `20261216070634_task_history_when`: an update that changes the reason keeps the old one in `hub.row_history`.
--
-- A transition that changes the reason keeps it too (one row more, or one value more in the row of the same update),
-- although `hub.session_transition` holds it: a trigger cannot tell who writes. An update that leaves every watched
-- column as it is, and a judgement that names the same reason again, still call no trigger function (ADR-1191).
--
-- Only the two triggers are replaced: no row of `hub.session` is read or written. The previous hub code runs on this
-- schema unchanged: the triggers only add rows to `hub.row_history`.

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
    OR OLD.outside_claim_position IS DISTINCT FROM NEW.outside_claim_position
    OR OLD.state_reason IS DISTINCT FROM NEW.state_reason)
  EXECUTE FUNCTION hub.keep_row('session', 'id', 'id', '', 'device_id,vm_id,estimate_ms,placed_at,wait_until,wait_at,github_wait_until,github_wait_at,not_before,retry_wait_until,retry_wait_at,release_requested_at,release_closed_at,release_target,release_cut,release_event_id,release_outcome,release_need_mib,outside_claimed_at,outside_claim_position,state_reason', '');
DROP TRIGGER session_history_delete ON hub.session;
CREATE TRIGGER session_history_delete AFTER DELETE ON hub.session
  FOR EACH ROW EXECUTE FUNCTION hub.keep_row('session', 'id', 'id', '', 'device_id,vm_id,estimate_ms,placed_at,wait_until,wait_at,github_wait_until,github_wait_at,not_before,retry_wait_until,retry_wait_at,release_requested_at,release_closed_at,release_target,release_cut,release_event_id,release_outcome,release_need_mib,outside_claimed_at,outside_claim_position,state_reason', '');
