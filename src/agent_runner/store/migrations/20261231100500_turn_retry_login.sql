-- 20261231100500_turn_retry_login: a subagent's turn a refused login ended is continued as well
-- requires: 0041_turn_retry
--
-- `runner.turn_retry.stop_error` also takes `authentication_failed`: a renewal of a subscription revokes the former
-- access token at once, and the turn of a subagent it ended goes on once the gateway holds the new one or the hub
-- ordered another access (`model.retry`). Only a subagent's row holds it.
ALTER TABLE runner.turn_retry DROP CONSTRAINT turn_retry_stop_error_check;
ALTER TABLE runner.turn_retry ADD CONSTRAINT turn_retry_stop_error_check
    CHECK (stop_error IN ('rate_limit', 'overloaded', 'server_error', 'authentication_failed'));
