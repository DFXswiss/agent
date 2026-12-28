-- 20261228104500_ci_start_ended: an open start no controller can take any more ends for good (ADR-3419)
-- requires: 20261223180000_ci_start
--
-- The job `cistart.ended` (`agent_hub.cistart.jobs`) ends an open start whose pull request closed (`not_open`), whose
-- head was pushed over (`not_the_head`) or that no controller took within an hour (`expired`). The state is the reason,
-- `ended_at` the time of the end, and no device ended it, so `device_id` stays null: only a start a device ended
-- (`taken`, `refused`) names one. Both checks only widen, so every existing row fits them; they are replaced NOT VALID
-- and the table is not scanned. The previous hub code reads such a row as an ended start and writes as before.

ALTER TABLE hub.ci_start DROP CONSTRAINT ci_start_state_check;
ALTER TABLE hub.ci_start ADD CONSTRAINT ci_start_state_check
  CHECK (state IN ('open', 'taken', 'refused', 'not_open', 'not_the_head', 'expired')) NOT VALID;
ALTER TABLE hub.ci_start DROP CONSTRAINT ci_start_check1;
ALTER TABLE hub.ci_start ADD CONSTRAINT ci_start_check1
  CHECK ((state IN ('taken', 'refused')) = (device_id IS NOT NULL)) NOT VALID;
