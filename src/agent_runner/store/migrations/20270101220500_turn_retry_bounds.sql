-- 20270101220500_turn_retry_bounds: how long a refused turn is continued, and until when a due continuation is held
-- requires: 20261231193500_turn_retry_login_attempts
--
-- The hub bounds the continuations after a refusal by time (ADR-4686). Their number alone does not: a provider that
-- names a long wait makes few of them last for days. The ends are written with the refusal that begins them, so a
-- restart of the runner moves none:
-- - `runner.turn_retry.chain_until`: the end of all refusals since the last turn that ended normally;
-- - `runner.turn_retry.class_until`: the end of the newest refusals of the class `stop_error` no other class interrupted;
-- - `runner.turn_retry.login_until`: the end of the refused logins since the last turn that ended normally.
-- A row from before has none of them: they count from its next refusal.
--
-- `runner.turn_retry.held_until`: until when a due continuation waits for the answer another session on its access gets;
-- `due_at` stays, because the longest hold counts from it.
ALTER TABLE runner.turn_retry ADD COLUMN chain_until timestamptz NULL;
ALTER TABLE runner.turn_retry ADD COLUMN class_until timestamptz NULL;
ALTER TABLE runner.turn_retry ADD COLUMN login_until timestamptz NULL;
ALTER TABLE runner.turn_retry ADD COLUMN held_until timestamptz NULL;
