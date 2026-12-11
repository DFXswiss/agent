-- 20261210235037_retry_not_before: The provider's earliest time to continue a turn a rate limit ended (FIX-02 amendment 2026-12-11)
-- requires: 0041_turn_retry
--
-- `runner.turn_retry.not_before`: the provider's `Retry-After` of the last refused request of the turn (the guest's
-- `usage` record, `retry_after`), as the time after the refusal; the continuation is never due before it, also when
-- `model.retry.align` moves its time with the session's access order. NULL: the provider named no time.
ALTER TABLE runner.turn_retry ADD COLUMN not_before timestamptz NULL;
