-- 20261225001500_auto_merge_hold_reasons: the reasons a pull request waits with that a person's label or an earlier pull request holds
-- requires: 20261221170626_auto_merge_hand_over_reasons
--
-- An open pull request with a label `waits-for:<login>`, or one whose line `Merge order` names an earlier pull request
-- that is still open, is neither set Ready nor merged by the hub (ADR-695, addendum of 2026-12-25,
-- agent_hub.automerge.holds). A link such a hold keeps waiting names it: `waits_for` or `earlier_open`. The check of
-- `reason` is replaced by the list of 20261221170626_auto_merge_hand_over_reasons with these two
-- (contracts/enums/auto-merge-reasons.json); no row changes. Additive: the previous hub code starts on this schema and
-- writes only reasons the wider list holds.

ALTER TABLE hub.auto_merge_state DROP CONSTRAINT auto_merge_state_reason_check;
ALTER TABLE hub.auto_merge_state ADD CONSTRAINT auto_merge_state_reason_check
  CHECK (reason IN ('workgroup_off', 'no_merge_account', 'unread', 'read_throttled', 'read_failed', 'not_tied',
    'not_core', 'not_read_yet', 'not_eligible', 'closed', 'waits_for', 'earlier_open', 'draft', 'fork', 'release_base',
    'base_not_allowed', 'draft_hold', 'guard', 'review1', 'review2', 'checks', 'migrations', 'not_mergeable',
    'changes_requested', 'pr_text', 'merge_criteria', 'protected_path', 'merge_method', 'approvals', 'named_checks',
    'quiet_time', 'executor_unavailable', 'out_of_scope', 'constraints_unjudged', 'refused', 'outdated', 'stopped'));
