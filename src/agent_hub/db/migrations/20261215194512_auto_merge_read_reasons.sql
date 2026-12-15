-- 20261215194512_auto_merge_read_reasons: the reader records why a read of a core repository failed, and auto-merge names why the hub has no facts of a head (ADR-1316 P5, ADR-695, ADR-1137)
-- requires: 20261214182732_auto_merge_finished
-- requires: 20261214152049_core_repo_one_review
--
-- Incident of 2026-12-15 (18:30-19:10 UTC): ten finished pull requests waited for auto-merge with the reason `unread`
-- and nothing said why. The reader's failed reads were only logged with their code, and the hub turned missing facts
-- into `unread` without any detail.
--
-- `hub.core_repo.read_failure*` is the newest failed read of the repository by the hub's own reader
-- (`agent_hub.pulls.reader`): GitHub's code as the App client names it (`github_app.GitHubAppError.code`), the HTTP
-- status, GitHub's own message (printable characters, at most 200), the time, and the App's rate budget as the guard
-- held it then (`remaining`, `reset_at`). A successful reconciliation of the repository clears them; an overwritten
-- row stays kept by `hub.keep_row()` (trigger `core_repo_history` of 20261214110324_core_pulls), so every failure is
-- kept.
--
-- `hub.auto_merge_state.reason_detail` is what the hub knows about a reason that says why it has no facts of the head
-- (`agent_hub.automerge.reads`): `read_throttled`, `read_failed`, `not_tied`, `not_core` or `not_read_yet` replace
-- `unread` for new decisions. `unread` stays allowed: the previous hub code writes it after a rollback, and rows it wrote keep it until
-- the link is decided again. Additive: the previous hub code ignores the new columns, which default to null.

ALTER TABLE hub.core_repo ADD COLUMN read_failure text
  CHECK (read_failure IN ('unauthorized', 'forbidden', 'not_found', 'rate_limited', 'unavailable', 'timeout',
    'unreachable', 'invalid_answer', 'refused'));
ALTER TABLE hub.core_repo ADD COLUMN read_failure_status integer CHECK (read_failure_status BETWEEN 100 AND 599);
ALTER TABLE hub.core_repo ADD COLUMN read_failure_words text
  CHECK (octet_length(read_failure_words) BETWEEN 1 AND 200);
ALTER TABLE hub.core_repo ADD COLUMN read_failure_at timestamptz;
ALTER TABLE hub.core_repo ADD COLUMN read_failure_remaining integer CHECK (read_failure_remaining >= 0);
ALTER TABLE hub.core_repo ADD COLUMN read_failure_reset_at timestamptz;
ALTER TABLE hub.core_repo ADD CONSTRAINT core_repo_read_failure
  CHECK ((read_failure IS NULL) = (read_failure_at IS NULL));

ALTER TABLE hub.auto_merge_state ADD COLUMN reason_detail jsonb
  CHECK (jsonb_typeof(reason_detail) = 'object' AND octet_length(reason_detail::text) <= 1024);
ALTER TABLE hub.auto_merge_state DROP CONSTRAINT auto_merge_state_reason_check;
ALTER TABLE hub.auto_merge_state ADD CONSTRAINT auto_merge_state_reason_check
  CHECK (reason IN ('workgroup_off', 'no_merge_account', 'unread', 'read_throttled', 'read_failed', 'not_tied',
    'not_core', 'not_read_yet', 'closed', 'draft', 'fork', 'release_base', 'base_not_allowed', 'draft_hold', 'guard',
    'review1', 'review2', 'checks', 'migrations', 'not_mergeable', 'changes_requested', 'pr_text', 'merge_criteria',
    'protected_path', 'merge_method', 'approvals', 'named_checks', 'quiet_time', 'refused', 'outdated', 'stopped'));
