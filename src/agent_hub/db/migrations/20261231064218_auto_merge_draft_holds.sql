-- 20261231064218_auto_merge_draft_holds: what holds a draft, and the reasons of a head already named
-- requires: 20261229034628_auto_merge_no_change_yet
--
-- A draft the hub does not mark ready shows what holds it (ADR-695, addendum of 2026-12-31,
-- agent_hub.automerge.conditions.draft_reason). Five of these holds had no word: the rows of the heavy runs
-- (`heavy_rows`), a missing summary block (`summary_missing`), a hub that cannot write for the organization now
-- (`ready_writer_unavailable`), used up tries of its Ready (`ready_stopped`) and a draft hold or approval policy the hub
-- could not read (`ready_unread`). The check of `reason` is replaced by the list of
-- 20261229034628_auto_merge_no_change_yet with these five (contracts/enums/auto-merge-reasons.json); no row changes.
-- `noted` holds the waiting reasons of the row's head that have their audit row, so the hub's own pass writes one row
-- per head and reason without a read of the audit, and the mark `outdated` where that pass shows a reason in place of
-- an order taken back; null: none kept yet. Additive: the previous hub code starts on this schema, writes only reasons
-- the wider list holds and leaves the new column as it is.

ALTER TABLE hub.auto_merge_state DROP CONSTRAINT auto_merge_state_reason_check;
ALTER TABLE hub.auto_merge_state ADD CONSTRAINT auto_merge_state_reason_check
  CHECK (reason IN ('workgroup_off', 'no_merge_account', 'unread', 'read_throttled', 'read_failed', 'not_tied',
    'not_core', 'not_read_yet', 'not_admin', 'not_eligible', 'closed', 'waits_for', 'earlier_open', 'no_change_yet', 'draft',
    'fork', 'release_base', 'base_not_allowed', 'draft_hold', 'guard', 'review1', 'review2', 'checks', 'migrations', 'not_mergeable',
    'changes_requested', 'pr_text', 'merge_criteria', 'protected_path', 'merge_method', 'approvals', 'named_checks',
    'quiet_time', 'heavy_rows', 'summary_missing', 'ready_writer_unavailable', 'ready_stopped', 'ready_unread',
    'executor_unavailable', 'out_of_scope', 'constraints_unjudged', 'refused', 'outdated', 'stopped'));
ALTER TABLE hub.auto_merge_state ADD COLUMN noted text[];
