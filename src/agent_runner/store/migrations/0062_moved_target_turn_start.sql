-- A moved target branch is never a reason to wait (ADR-497, `github.moved_target`): `runner.moved_target.turn_start` -
-- the start of the turn the check of the row read (the session's last accepted prompt of a person or of the platform).
-- A check is settled while the session's turn start is still that value; comparing it with the row's store time would
-- compare two clocks and two transactions, and a prompt accepted during a check could leave its turn unchecked. Rows
-- of before hold none and are checked once more. `confirmed`: a second final check read the same turn end under the
-- same turn start - only then the drafts are no longer read (a turn start the runner stored before the session's
-- state turned `working` is never taken for the turn end the check read with it).
ALTER TABLE runner.moved_target ADD COLUMN turn_start timestamptz;
ALTER TABLE runner.moved_target ADD COLUMN confirmed boolean NOT NULL DEFAULT false;
