-- 20270102084700_core_check_counted_at: which reads of a head counted and knew a check run (ADR-1137)
-- requires: 20261214110324_core_pulls
--
-- Reads of one head overlap, and one that asked GitHub earlier may be written last. It must not let a newer run
-- supersede an older one that a later read still counted beside it. The reader (`agent_hub.pulls.store._beside`) told
-- this by one common `read_at` of the rows, but `read_at` also says how new the state of a run is: the common time made
-- an old pass look newer than it was, and it hid a failure GitHub named. Three columns of their own say it now:
-- `counted_at`, when the newest read that counted the run asked; `known_at`, when the first read asked that knew the
-- run in a place of its own; and `paired_at`, when the newest read asked whose answer names the run beside another one
-- of its name. They differ: a read also counts a run a delivery brought after it asked, and a run that stands apart,
-- whose place is not known, can be paired alone.
--
-- Additive: null says that no read counted, knew or paired the run, which is the rule for a row a delivery alone wrote.
-- No row is written. The previous hub code neither reads nor writes the columns; while it runs beside this one, a row it
-- gives to another run keeps the times of the run before, which can let an older run count beside that one until the
-- next read. A change of the columns alone keeps no version, like one of `read_at` (bump columns of
-- `hub.keep_row()`), so the history trigger is created again with them.

ALTER TABLE hub.core_check
  ADD COLUMN counted_at timestamptz, ADD COLUMN known_at timestamptz, ADD COLUMN paired_at timestamptz;

DROP TRIGGER core_check_history ON hub.core_check;
CREATE TRIGGER core_check_history AFTER UPDATE OR DELETE ON hub.core_check
  FOR EACH ROW EXECUTE FUNCTION
  hub.keep_row('org', 'org_id', 'id', '', '', '', 'read_at,counted_at,known_at,paired_at');
