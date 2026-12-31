-- 20261231193500_turn_retry_login_attempts: a refused login has its own count through the whole instruction
-- requires: 20261231100500_turn_retry_login
--
-- `runner.turn_retry.login_attempts`: the continuations after a refused login since the last turn that ended normally;
-- `attempts` counts those after the other errors alone. One column for both began again at every change between the
-- two kinds, so alternating errors never came to an end.
--
-- `runner.turn_retry.undecided`: the login was refused before the first device state after a start of the runner, so
-- whether the hub orders a continuation is not known yet; `due_at` counts only once it is false.
ALTER TABLE runner.turn_retry ADD COLUMN undecided boolean NOT NULL DEFAULT false;
ALTER TABLE runner.turn_retry ADD COLUMN login_attempts integer NOT NULL DEFAULT 0 CHECK (login_attempts >= 0);
UPDATE runner.turn_retry SET login_attempts = attempts, attempts = 0 WHERE stop_error = 'authentication_failed';
