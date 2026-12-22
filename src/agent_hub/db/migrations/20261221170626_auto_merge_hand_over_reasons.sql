-- 20261221170626_auto_merge_hand_over_reasons: the reasons a candidate waits with when the hub cannot hand its attempt to the merge executor (WP-29a, RG-04)
-- requires: 20261216021500_auto_merge_class_reason
--
-- Since WP-29a the hub never orders a device to merge (RG-04, ADR-1932): an attempt goes only to the hub's merge
-- executor (ADR-1660). A candidate whose every condition holds but whose attempt the hub cannot hand over waits with
-- the reason why, and is decided again at its next report: `executor_unavailable` (the hub runs no merge executor it may
-- hand over to, or its merge writer cannot write for the link's organization now), `out_of_scope` (the repository is
-- outside the organization's authorized scope) or `constraints_unjudged` (the executor cannot pass the workgroup's own
-- merge constraints). The check of `reason` is replaced by the list of 20261216021500_auto_merge_class_reason with these
-- three (contracts/enums/auto-merge-reasons.json); no row changes. Additive: the previous hub code starts on this schema
-- and writes only reasons the wider list holds.

ALTER TABLE hub.auto_merge_state DROP CONSTRAINT auto_merge_state_reason_check;
ALTER TABLE hub.auto_merge_state ADD CONSTRAINT auto_merge_state_reason_check
  CHECK (reason IN ('workgroup_off', 'no_merge_account', 'unread', 'read_throttled', 'read_failed', 'not_tied',
    'not_core', 'not_read_yet', 'not_eligible', 'closed', 'draft', 'fork', 'release_base', 'base_not_allowed',
    'draft_hold', 'guard', 'review1', 'review2', 'checks', 'migrations', 'not_mergeable', 'changes_requested',
    'pr_text', 'merge_criteria', 'protected_path', 'merge_method', 'approvals', 'named_checks', 'quiet_time',
    'executor_unavailable', 'out_of_scope', 'constraints_unjudged', 'refused', 'outdated', 'stopped'));
