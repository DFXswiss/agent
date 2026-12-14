-- 20261214200312_mac_prepare_failed: A Mac whose box could not be prepared is released with a reason of its own.
-- requires: 20261214091253_mac_booking
--
-- A Mac whose administrator account could not be created on its box (`agent_runner.mac.manager`, `_prepare`) never
-- started anything: a booking whose first box failed so is still pending at the hub. Its release reason is
-- `prepare_failed` (the `mac.state` event still says `failed`), so a replacement box of the booking takes over the
-- minimum period only of a box that was prepared (`records.last_for_booking`, ADR-1106 section 2).
ALTER TABLE runner.mac DROP CONSTRAINT mac_release_reason_check;
ALTER TABLE runner.mac ADD CONSTRAINT mac_release_reason_check CHECK (release_reason IN ('released', 'idle', 'expired',
    'session_ended', 'task_closed', 'credit_exhausted', 'failed', 'prepare_failed'));
