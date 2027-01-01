-- 20270101030518_auto_merge_files_unread: The reason of auto-merge for a head whose changed files the hub does not know (ADR-4767)
-- requires: 20261231140500_rules_release
--
-- The check of `hub.auto_merge_state.reason` is replaced by the list of 20261231140500_rules_release with
-- `files_unread` (contracts/enums/auto-merge-reasons.json); no row changes.
--
-- Additive: the previous hub code writes only reasons the wider list holds.

ALTER TABLE hub.auto_merge_state DROP CONSTRAINT auto_merge_state_reason_check;
ALTER TABLE hub.auto_merge_state ADD CONSTRAINT auto_merge_state_reason_check
  CHECK (reason IN ('workgroup_off', 'no_merge_account', 'unread', 'read_throttled', 'read_failed', 'not_tied',
    'not_core', 'not_read_yet', 'not_admin', 'not_eligible', 'closed', 'waits_for', 'earlier_open', 'no_change_yet', 'draft',
    'fork', 'release_base', 'base_not_allowed', 'draft_hold', 'guard', 'review1', 'review2', 'checks', 'migrations', 'not_mergeable',
    'changes_requested', 'pr_text', 'merge_criteria', 'protected_path', 'rules_mixed', 'rules_release', 'merge_method',
    'approvals', 'named_checks', 'quiet_time', 'files_unread', 'heavy_rows', 'summary_missing',
    'ready_writer_unavailable', 'ready_stopped', 'ready_unread', 'executor_unavailable', 'out_of_scope', 'constraints_unjudged', 'refused',
    'outdated', 'stopped'));
