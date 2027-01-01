-- 20270101202500_step_wake_given_up_listed: a wake given up before it was asked for once is listed again (ADR-4685)
--
-- requires: 20270101164500_step_wake_asleep
--
-- A ping with attempt 0 is one the hub only keeps, and no device is sent it. A hub of before this change left that 0 on
-- a wake it gave up because the device stayed away before the first attempt, for example one the migration
-- `20270101164500_step_wake_asleep` had made due again. So the device never got it, also after it came back. Such a wake
-- now has no attempt (NULL: the session could not be asked yet), which is listed; the hub writes it so from now on.
--
-- It stays given up, so nothing is asked for, and no row is due by it. Rows that migration made due in the same run are
-- not given up; the hub gives them up later, with its new code. The rows are found by `session_ping_due`, and the
-- previous hub code reads NULL as it does in every ping it could not ask for yet.

UPDATE hub.session_ping SET attempts = NULL
  WHERE next_at = 'infinity' AND gave_up_at IS NOT NULL AND attempts = 0 AND delivered_at IS NULL;
