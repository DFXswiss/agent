-- 20261231135546_turn_retry_login: a subagent's turn whose sign-in the model provider refused waits for the next sign-in (ADR-4686)
-- requires: 0041_turn_retry
--
-- `runner.turn_retry.stop_error` also takes `authentication_failed`: the turn of a subagent the provider refused with a
-- revoked or expired sign-in. It stays the turn of its instruction, the instructions behind it stay in the queue, and
-- `model.retry` continues it once the gateway of the session holds another credential. A main session gets no such row:
-- `model.revocation` and the hub continue it.
ALTER TABLE runner.turn_retry DROP CONSTRAINT turn_retry_stop_error_check;
ALTER TABLE runner.turn_retry ADD CONSTRAINT turn_retry_stop_error_check
    CHECK (stop_error IN ('rate_limit', 'overloaded', 'server_error', 'authentication_failed'));
