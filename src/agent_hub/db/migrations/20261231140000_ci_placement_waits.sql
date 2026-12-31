-- 20261231140000_ci_placement_waits: why a check of the hub's own queue waits, per device
-- requires: 20261230133000_hub_ci_controller
--
-- `hub.ci_placement.waits`: what the job `ciplace.place` found when it last looked at a check of the hub's own queue
-- that stays `requested` (`agent_hub.ciplace.store`, "Why one of them waits"). `why` is `room` (every device was judged
-- and none may take it), `queue` (behind an earlier check) or `busy` (no step got the placement lock); `since` is when
-- it was found so. For `room`, `devices` names for each device the first point it fails on (a word, no figure), and
-- `judged` is the time of the newest judgement. Null while no round kept a reason. A placement keeps `room` with its
-- time and sets the others back to null.
--
-- It describes a wait that goes on, renewed by the job, so the history of the row does not keep it: `ci_placement_history`
-- stays as it is and still keeps every change of the target, the state and the refusals (rule E-66).
--
-- Additive: the previous hub code reads and writes the table without the column.

ALTER TABLE hub.ci_placement ADD COLUMN waits jsonb;
ALTER TABLE hub.ci_placement ADD CONSTRAINT ci_placement_waits CHECK (
  waits IS NULL OR (check_id IS NOT NULL AND waits->>'why' IN ('room', 'queue', 'busy') AND length(waits::text) <= 65536)
) NOT VALID;
