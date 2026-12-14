-- 20261212145950_context_reason_from_git: Admit the restore reasons workspace_from_git and workspace_unsaved: a checkpoint holds no workspace (ADR-072 addendum 2026-12-12).
-- requires: 20261210234751_context_overflow_fallback
--
-- The hub stores no copies of code (rule E-67, owner decision of 2026-12-12): a context checkpoint carries the
-- conversation and the reference of the session's repositories, never the workspace. A restored session checks its
-- repositories out from git again. The runner reports such a restore as `session.context_restored` with `workspace`
-- `git` (git held all of the workspace) or `git_unsaved` (changes git did not hold are lost, or could not be counted),
-- and `agent_hub.contexts.outbox` stores them on the session row as `context_reason` `workspace_from_git` and
-- `workspace_unsaved`, which the web names on the task. Nothing stored changes; the rest of both checks is unchanged
-- from 20261210234751_context_overflow_fallback.

ALTER TABLE hub.session DROP CONSTRAINT session_context_reason_check;
ALTER TABLE hub.session ADD CONSTRAINT session_context_reason_check CHECK (context_reason IN (
  'context_missing', 'context_invalid', 'context_unavailable', 'version_incompatible', 'restore_failed',
  'model_family_changed', 'context_overflow', 'workspace_partial', 'workspace_omitted', 'golden_switch',
  'workspace_from_git', 'workspace_unsaved'));
ALTER TABLE hub.session DROP CONSTRAINT session_context_reason;
ALTER TABLE hub.session ADD CONSTRAINT session_context_reason CHECK (CASE context_restore
  WHEN 'fallback' THEN context_reason IS NOT NULL AND context_reason IN (
    'context_missing', 'context_invalid', 'context_unavailable', 'version_incompatible', 'restore_failed',
    'model_family_changed', 'context_overflow')
  WHEN 'restored' THEN context_reason IS NULL OR context_reason IN (
    'workspace_partial', 'workspace_omitted', 'golden_switch', 'workspace_from_git', 'workspace_unsaved')
  ELSE context_reason IS NULL END);
