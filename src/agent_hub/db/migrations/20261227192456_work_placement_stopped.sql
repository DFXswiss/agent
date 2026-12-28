-- 20261227192456_work_placement_stopped: A stopped placed work VM keeps its disk on its target for a time and is resumed there (ML-18)
-- requires: 20261227132217_work_placement_missing
--
-- The source of a placed work VM stops it and starts it again as it does with a VM of its own device
-- (`POST /v1/device/work-placements/cancel` with `action`, `agent_hub.workplace.store` "A stopped VM keeps its disk"):
-- the new state `stopped`, with `kept_until`, until when the target keeps the sealed disk. A resume makes the placement
-- `placed` again on the same target and leaves `kept_until` set until the VM runs; `resumed_at` is the time of the last
-- resume, from which the room of the VM counts anew (`agent_hub.scheduler.diskroom`).
--
-- A stopped placement has not ended: both partial indexes and the check of `ended_at` count it with the live ones, so a
-- ticket still has at most one and a target's list still reads one index. A statement of the previous hub code that
-- names the three live states still uses the rebuilt indexes, whose condition they imply. No work VM was placed in
-- production yet (`work_vm_anywhere` is off), so the table is empty there and the rebuild takes no time.
--
-- A stop and a resume overwrite times and the reason no other place holds, so the history trigger watches them as well
-- (rule E-66); a report that only renews the lease still calls no trigger function (ADR-1191).
--
-- The previous hub code runs on this schema unchanged: it never writes the new state or columns.

ALTER TABLE hub.work_placement ADD COLUMN kept_until timestamptz;
ALTER TABLE hub.work_placement ADD COLUMN resumed_at timestamptz;

ALTER TABLE hub.work_placement DROP CONSTRAINT work_placement_state_check;
ALTER TABLE hub.work_placement ADD CONSTRAINT work_placement_state_check
  CHECK (state IN ('placed', 'accepted', 'running', 'stopped', 'ended', 'refused', 'lost', 'cancelled'));
ALTER TABLE hub.work_placement DROP CONSTRAINT work_placement_check;
ALTER TABLE hub.work_placement ADD CONSTRAINT work_placement_check
  CHECK ((state IN ('placed', 'accepted', 'running', 'stopped')) = (ended_at IS NULL));
ALTER TABLE hub.work_placement ADD CONSTRAINT work_placement_stopped_check
  CHECK (state <> 'stopped' OR (kept_until IS NOT NULL AND started_at IS NOT NULL));

DROP INDEX hub.work_placement_live;
CREATE UNIQUE INDEX work_placement_live ON hub.work_placement (work_start)
  WHERE state IN ('placed', 'accepted', 'running', 'stopped');
DROP INDEX hub.work_placement_target;
CREATE INDEX work_placement_target ON hub.work_placement (target, created_at)
  WHERE state IN ('placed', 'accepted', 'running', 'stopped');

DROP TRIGGER work_placement_history ON hub.work_placement;
CREATE TRIGGER work_placement_history AFTER UPDATE ON hub.work_placement
  FOR EACH ROW WHEN (
    OLD.state IS DISTINCT FROM NEW.state OR OLD.missing_since IS DISTINCT FROM NEW.missing_since
    OR OLD.kept_until IS DISTINCT FROM NEW.kept_until OR OLD.resumed_at IS DISTINCT FROM NEW.resumed_at
    OR OLD.reason IS DISTINCT FROM NEW.reason
  )
  EXECUTE FUNCTION hub.keep_row(
    'session', 'session_id', 'id', '', 'state,missing_since,kept_until,resumed_at,reason', ''
  );
