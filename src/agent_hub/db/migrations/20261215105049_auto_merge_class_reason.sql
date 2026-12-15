-- 20261215105049_auto_merge_class_reason: the hub keeps why a head of a candidate is in no class of its repository while it waits not_eligible (ADR-1276)
-- requires: 20261214104512_auto_merge_classed
--
-- Since ADR-1276 only a head in a class of its repository merges automatically (tests, a feature behind a switch that
-- is off in production, a bug fix), also for a link its setting `on` or its task's mode wants. Such a link whose head
-- is in no class waits `not_eligible`, and `class_reason` keeps the device's word why (`paths`, `undeclared`,
-- `flag_on`, ... - the closed list of contracts/changes/ADR-1276.md), so the link shows "waiting - not_eligible:
-- <class_reason>". Null for every other row. Additive: the previous hub code starts on this schema and ignores the
-- column.

ALTER TABLE hub.auto_merge_state ADD COLUMN class_reason text
  CONSTRAINT auto_merge_state_class_reason CHECK (class_reason IS NULL OR class_reason ~ '^[a-z_]{1,40}$');
