-- 20261228231658_ci_start_rerun: a member's start may run ended checks of a head again (ADR-889, amendment of 2026-12-29)
-- requires: 20261228104500_ci_start_ended
--
-- `ci_start.rerun` (boolean): the start names checks that ended and runs each of them again whatever its end was, as
-- "Re-run jobs" does on GitHub. Such a start always names its checks and always has an actor. The constant default
-- rewrites no row; the check is added NOT VALID, so the table is not scanned, and every existing row fits it. The
-- previous hub code writes and reads as before.

ALTER TABLE hub.ci_start ADD COLUMN rerun boolean NOT NULL DEFAULT false;
ALTER TABLE hub.ci_start ADD CONSTRAINT ci_start_rerun
  CHECK (NOT rerun OR (cardinality(checks) > 0 AND actor_id IS NOT NULL)) NOT VALID;
