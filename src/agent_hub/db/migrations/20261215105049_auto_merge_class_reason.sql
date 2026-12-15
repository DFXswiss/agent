-- 20261215105049_auto_merge_class_reason: the hub keeps why a head of a candidate is in no class of its repository while it waits not_eligible (ADR-1276)
-- requires: 20261214182732_auto_merge_finished
--
-- Since ADR-1276 only a head in a class of its repository merges automatically (tests, a feature behind a switch that
-- is off in production, a bug fix), whatever wants the link. A candidate whose head is in no class waits
-- `not_eligible`, and `class_reason` keeps the device's word why (`paths`, `undeclared`, `flag_on`, ... - the closed
-- list of contracts/changes/ADR-1276.md), so the link shows "waiting - not_eligible: <class_reason>". Null for every
-- other row. The check of `reason` is replaced by the list with `not_eligible` (contracts/enums/auto-merge-reasons.json);
-- no row changes. Additive: the previous hub code starts on this schema and ignores the column, and writes only reasons
-- the wider list holds.

ALTER TABLE hub.auto_merge_state ADD COLUMN class_reason text
  CONSTRAINT auto_merge_state_class_reason CHECK (class_reason IS NULL OR class_reason ~ '^[a-z_]{1,40}$');
ALTER TABLE hub.auto_merge_state DROP CONSTRAINT auto_merge_state_reason_check;
ALTER TABLE hub.auto_merge_state ADD CONSTRAINT auto_merge_state_reason_check
  CHECK (reason IN ('workgroup_off', 'no_merge_account', 'unread', 'not_eligible', 'closed', 'draft', 'fork',
    'release_base', 'base_not_allowed', 'draft_hold', 'guard', 'review1', 'review2', 'checks', 'migrations',
    'not_mergeable', 'changes_requested', 'pr_text', 'merge_criteria', 'protected_path', 'merge_method', 'approvals',
    'named_checks', 'quiet_time', 'refused', 'outdated', 'stopped'));
