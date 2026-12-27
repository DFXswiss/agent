-- 20261226091500_auto_merge_not_admin: the reason of a pull request the hub does not merge by itself because it comes from no admin
-- requires: 20261225001500_auto_merge_hold_reasons
-- requires: 20261214110324_core_pulls
--
-- The owner's decision of 2026-12-26 (ADR-695, addendum of the same day): the hub merges by itself, and takes out of
-- draft for it, only the pull request of an admin of the organization (agent_hub.automerge.admins). A link of any other
-- one waits with `not_admin` for a person. The check of `reason` is replaced by the list of
-- 20261225001500_auto_merge_hold_reasons with this one (contracts/enums/auto-merge-reasons.json); no row changes.
-- Whose pull request it is says the row of `hub.core_pull_task` with the role `created`: at most a few per pull request,
-- while its other rows grow with every read and review, so the partial index names them alone and every statement that
-- decides a merge reads them by one probe. Additive: the previous hub code starts on this schema and writes only reasons
-- the wider list holds.

ALTER TABLE hub.auto_merge_state DROP CONSTRAINT auto_merge_state_reason_check;
ALTER TABLE hub.auto_merge_state ADD CONSTRAINT auto_merge_state_reason_check
  CHECK (reason IN ('workgroup_off', 'no_merge_account', 'unread', 'read_throttled', 'read_failed', 'not_tied',
    'not_core', 'not_read_yet', 'not_admin', 'not_eligible', 'closed', 'waits_for', 'earlier_open', 'draft', 'fork',
    'release_base', 'base_not_allowed', 'draft_hold', 'guard', 'review1', 'review2', 'checks', 'migrations', 'not_mergeable',
    'changes_requested', 'pr_text', 'merge_criteria', 'protected_path', 'merge_method', 'approvals', 'named_checks',
    'quiet_time', 'executor_unavailable', 'out_of_scope', 'constraints_unjudged', 'refused', 'outdated', 'stopped'));

CREATE INDEX core_pull_task_created ON hub.core_pull_task (repo_id, number) WHERE role = 'created';
