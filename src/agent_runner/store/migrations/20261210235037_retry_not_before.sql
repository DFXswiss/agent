-- 20261210235037_retry_not_before: The provider's earliest time to continue a turn a rate limit ended (FIX-02 amendment 2026-12-11)
-- requires: 0041_turn_retry
--
-- `runner.turn_retry.not_before`: the provider's `Retry-After` of the last refused request of the turn (the guest's
-- `usage` record, `retry_after`), as the time after the refusal; the continuation is never due before it while the
-- session stays on that access, also when `model.retry.align` moves its time with the session's access order. NULL:
-- the provider named no time, or a newer order of the hub without a wait released it.
-- `runner.turn_retry.not_before_seq`: the access order the refused request was sent under (the order the gateway
-- held; NULL: none known); a newer order without a wait releases `not_before` (review 2 of #903).
ALTER TABLE runner.turn_retry ADD COLUMN not_before timestamptz NULL;
ALTER TABLE runner.turn_retry ADD COLUMN not_before_seq integer NULL;
