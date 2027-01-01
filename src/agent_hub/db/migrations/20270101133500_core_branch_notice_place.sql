-- 20270101133500_core_branch_notice_place: The order of the notices of a branch, and an index for the causes of a red phase (follow-up of #4979)
-- requires: 20270101040000_core_branch_notice
--
-- `core_branch_notice.place` is the order in which the notices were written. Those of one branch are written one after
-- the other under the lock of the branch, so their places say which one comes first. Until now the ID of the phase said
-- so, which begins with the clock of the hub that opened it: two clocks that differ, or two phases within one
-- millisecond, could turn the order round. The rows there are get their places in that former order.
-- `core_branch_red_cause_phase` finds every cause of a phase, ended ones too: the notice of a green branch names them
-- all, and the index there is holds the open ones alone.
-- Additive: the previous hub code does not name the column, and the database numbers a row it writes.

ALTER TABLE hub.core_branch_notice ADD COLUMN place bigint;
UPDATE hub.core_branch_notice n SET place = o.place FROM (
  SELECT red_id, side, row_number() OVER (ORDER BY red_id, side = 'green') AS place FROM hub.core_branch_notice
) o WHERE n.red_id = o.red_id AND n.side = o.side;
ALTER TABLE hub.core_branch_notice ALTER COLUMN place SET NOT NULL;
ALTER TABLE hub.core_branch_notice ALTER COLUMN place ADD GENERATED ALWAYS AS IDENTITY;
SELECT pg_catalog.setval(pg_catalog.pg_get_serial_sequence('hub.core_branch_notice', 'place'), coalesce(max(place), 0) + 1, false)
  FROM hub.core_branch_notice;

CREATE INDEX core_branch_red_cause_phase ON hub.core_branch_red_cause (red_id);
