-- 20261210235036_retry_wait: The time the platform continues a turn a model error ended, per session, and the provider's Retry-After of a 429 observation (FIX-02 amendment 2026-12-11)
-- requires: 20261210092540_row_history
-- requires: 20261210100510_access_limits
-- requires: 20261210100511_access_orders
--
-- `hub.session.retry_wait_until`: when the runner continues by itself the turn of this session that a model rate
-- limit, an overload or a server error ended (the item `session_wait` with `cause: model_retry`; NULL: none is due);
-- `retry_wait_at` is the device time of that report, an older report changes nothing. The task's attention record
-- shows `working/model_retry` with this time while a live session of it waits (ADR-076, 06-web.md), so a session
-- that sits idle after such an error is no longer taken for one that needs a person.
--
-- The hub keeps every value it overwrites (E-66): both columns join the watched columns of the session's history
-- trigger (`agent_hub.storage.history.SESSION_PLACEMENT`), which is created again with the longer list.
ALTER TABLE hub.session ADD COLUMN retry_wait_until timestamptz NULL;
ALTER TABLE hub.session ADD COLUMN retry_wait_at timestamptz NULL;

-- `hub.access_observation.retry_after`: the provider's `Retry-After` of a `429` in seconds (the item's
-- `retry_after`; NULL: none was sent). A wait longer than the streak window marks the access used up until
-- `at + retry_after` (`agent_hub.models.limits`), so the session leaves it at once.
ALTER TABLE hub.access_observation ADD COLUMN retry_after integer NULL CHECK (retry_after >= 0);

-- Such a mark (kind `exhausted`, at most 8 days) carries the reason `retry_after`: a reading that shows the access
-- free ends it, as the wait is the untrusted guest's word. Until now only a runner's refusal had a reason.
ALTER TABLE hub.access_limit DROP CONSTRAINT access_limit_reason_kind_check;
ALTER TABLE hub.access_limit ADD CONSTRAINT access_limit_reason_kind_check
  CHECK (reason IS NULL OR kind = 'runner_refused' OR (kind = 'exhausted' AND reason = 'retry_after'));

DROP TRIGGER session_history ON hub.session;
CREATE TRIGGER session_history AFTER UPDATE OR DELETE ON hub.session
  FOR EACH ROW EXECUTE FUNCTION hub.keep_row('session', 'id', 'id', '', 'device_id,vm_id,estimate_ms,placed_at,wait_until,wait_at,github_wait_until,github_wait_at,not_before,retry_wait_until,retry_wait_at,release_requested_at,release_closed_at,release_target,release_cut,release_event_id,release_outcome,release_need_mib,outside_claimed_at,outside_claim_position', '');
