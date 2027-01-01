-- 20270101163500_core_check_counted_at: which reads of a head counted and knew a check run (ADR-1137)
-- requires: 20261214110324_core_pulls
--
-- Reads of one head overlap, and one that asked GitHub earlier may be written last. It must not let a newer run
-- supersede an older one that a later read still counted beside it. The reader (`agent_hub.pulls.store._beside`) told
-- this by one common `read_at` of the rows, but `read_at` also says how new the state of a run is: the common time made
-- an old pass look newer than it was, and it hid a failure GitHub named. Two columns of their own say it now:
-- `counted_at`, when the newest read that counted the run asked, and `known_at`, when the first read asked that knew the
-- run in a place of its own. They differ: a read also counts a run a delivery brought after it asked.
--
-- Additive: null says that no read counted or knew the run since, which is the rule for a row a delivery alone wrote.
-- No row is written. The previous hub code neither reads nor writes the columns. A change of them alone keeps no
-- version, like one of `read_at` (bump columns of `hub.keep_row()`), so the history trigger is created again with them.

ALTER TABLE hub.core_check ADD COLUMN counted_at timestamptz, ADD COLUMN known_at timestamptz;

DROP TRIGGER core_check_history ON hub.core_check;
CREATE TRIGGER core_check_history AFTER UPDATE OR DELETE ON hub.core_check
  FOR EACH ROW EXECUTE FUNCTION hub.keep_row('org', 'org_id', 'id', '', '', '', 'read_at,counted_at,known_at');
