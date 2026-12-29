-- 20261229023000_auto_merge_no_change_yet: the reason of a pull request whose head adds nothing to its base
-- requires: 20261226091500_auto_merge_not_admin
--
-- A link of a pull request whose head changes no file waits with `no_change_yet` (ADR-695, addendum of 2026-12-29,
-- agent_hub.automerge.holds): the hub neither takes it out of draft nor merges it. The check of `reason` is replaced by
-- the list of 20261226091500_auto_merge_not_admin with this one (contracts/enums/auto-merge-reasons.json); no row
-- changes. Additive: the previous hub code starts on this schema and writes only reasons the wider list holds.

ALTER TABLE hub.auto_merge_state DROP CONSTRAINT auto_merge_state_reason_check;
ALTER TABLE hub.auto_merge_state ADD CONSTRAINT auto_merge_state_reason_check
  CHECK (reason IN ('workgroup_off', 'no_merge_account', 'unread', 'read_throttled', 'read_failed', 'not_tied',
    'not_core', 'not_read_yet', 'not_admin', 'not_eligible', 'closed', 'waits_for', 'earlier_open', 'no_change_yet', 'draft',
    'fork', 'release_base', 'base_not_allowed', 'draft_hold', 'guard', 'review1', 'review2', 'checks', 'migrations', 'not_mergeable',
    'changes_requested', 'pr_text', 'merge_criteria', 'protected_path', 'merge_method', 'approvals', 'named_checks',
    'quiet_time', 'executor_unavailable', 'out_of_scope', 'constraints_unjudged', 'refused', 'outdated', 'stopped'));
