-- 20261231162100_turn_retry_class: each class of a refusal counts its own continuations (ADR-4686)
-- requires: 0041_turn_retry
--
-- `runner.turn_retry.attempts_before`: how many of `attempts` came before the refusals of the class `stop_error` that no
-- other class interrupted. The hub's number of a class bounds the difference, and its largest number bounds `attempts`,
-- so an overload after a long rate limit is the first of its class and classes that take turns still end. A row from
-- before counts all of its attempts for its class, as until now.
ALTER TABLE runner.turn_retry ADD COLUMN attempts_before integer NOT NULL DEFAULT 0;
