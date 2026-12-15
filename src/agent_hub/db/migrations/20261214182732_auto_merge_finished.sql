-- 20261214182732_auto_merge_finished: the hub's decision of a link records the head it had the light checks started for and the merge method of its attempt (ADR-695, owner decision of 2026-12-14: merge by default)
-- requires: 20261214104512_auto_merge_classed
--
-- `dispatched` is the opaque head key (`head_key` of the device's facts) of the head the hub ordered the device to
-- start the light checks of ADR-902 for (the CI gate `ci-after-review-1.yml`): at most once per head, so a lost order
-- is never repeated for the same head. `method` is the merge method of the attempt the hub ordered (`merge` or
-- `squash`, chosen from the methods GitHub allows on the base); it is kept with the attempt so the assignment hands the
-- same method to the device until the outcome is taken. `readied` is the head key of the head whose draft the hub
-- ordered the device to mark ready for review, at most once per head. Additive: all five default to null, and the
-- previous hub code starts on this schema and ignores the columns. The check of `method` names only its values, not the
-- state it goes with: the previous hub code moves a row out of `merging` without clearing a column it does not know, so
-- a check bound to `merging` would refuse its write after a rollback.
--
-- The reasons gain the conditions of the owner's rule (`review1`, `pr_text`, `merge_method`,
-- contracts/enums/auto-merge-reasons.json): the check of `reason` is replaced by the wider list; no row changes.

ALTER TABLE hub.auto_merge_state ADD COLUMN dispatched text
  CHECK (length(dispatched) = 43 AND dispatched ~ '^[A-Za-z0-9_-]*[AEIMQUYcgkosw048]$');
ALTER TABLE hub.auto_merge_state ADD COLUMN method text;
ALTER TABLE hub.auto_merge_state ADD CONSTRAINT auto_merge_state_method
  CHECK (method IS NULL OR method IN ('merge', 'squash'));
ALTER TABLE hub.auto_merge_state ADD COLUMN readied text
  CHECK (length(readied) = 43 AND readied ~ '^[A-Za-z0-9_-]*[AEIMQUYcgkosw048]$');
-- `told_key` is the head key, a space and the waiting reason the task was last told of: kept apart from `reason`,
-- because a reason may become one to tell while it stays (a pending check that fails), so each is told once. A reason
-- may carry a digit (`review1`, `review2`).
ALTER TABLE hub.auto_merge_state ADD COLUMN told_key text
  CHECK (length(told_key) BETWEEN 45 AND 80 AND substr(told_key, 44, 1) = ' '
    AND left(told_key, 43) ~ '^[A-Za-z0-9_-]*[AEIMQUYcgkosw048]$' AND substr(told_key, 45) ~ '^[a-z0-9_]+$');
-- `ordered` is the attempt the hub last ordered for the link; it stays when the state lets the attempt go (an outdated
-- or refused attempt, a person's restart), so a `merged` outcome of that attempt that comes later still ends the link
-- and writes its audit row `merged` without a read of hub.audit in the report (ADR-1191 section 6). A row that holds
-- an attempt now names it already.
ALTER TABLE hub.auto_merge_state ADD COLUMN ordered uuid;
UPDATE hub.auto_merge_state SET ordered = attempt WHERE attempt IS NOT NULL;
ALTER TABLE hub.auto_merge_state DROP CONSTRAINT auto_merge_state_reason_check;
ALTER TABLE hub.auto_merge_state ADD CONSTRAINT auto_merge_state_reason_check
  CHECK (reason IN ('workgroup_off', 'no_merge_account', 'unread', 'closed', 'draft', 'fork', 'release_base',
    'base_not_allowed', 'draft_hold', 'guard', 'review1', 'review2', 'checks', 'migrations', 'not_mergeable',
    'changes_requested', 'pr_text', 'merge_criteria', 'protected_path', 'merge_method', 'approvals', 'named_checks',
    'quiet_time', 'refused', 'outdated', 'stopped'));
