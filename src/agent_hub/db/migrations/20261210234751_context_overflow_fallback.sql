-- 20261210234751_context_overflow_fallback: Admit the context fallback reason context_overflow (ADR-064 section 1a).
-- requires: 0101_session_model_binding
--
-- A main session whose conversation no longer fit the model's context window, even after compaction, fails
-- `context_overflow`; the hub offers its checkpoints to no later start (`context_refused` with the reason
-- `context_overflow`, `agent_hub.contexts.start_failures.overflowed`), and the successor reports the emergency path
-- `context_overflow`.
-- `session.context_reason` gains that value; the rest of both checks is unchanged from 0101_session_model_binding.

ALTER TABLE hub.session DROP CONSTRAINT session_context_reason_check;
ALTER TABLE hub.session ADD CONSTRAINT session_context_reason_check CHECK (context_reason IN (
  'context_missing', 'context_invalid', 'context_unavailable', 'version_incompatible', 'restore_failed',
  'model_family_changed', 'context_overflow', 'workspace_partial', 'workspace_omitted', 'golden_switch'));
ALTER TABLE hub.session DROP CONSTRAINT session_context_reason;
ALTER TABLE hub.session ADD CONSTRAINT session_context_reason CHECK (CASE context_restore
  WHEN 'fallback' THEN context_reason IS NOT NULL AND context_reason IN (
    'context_missing', 'context_invalid', 'context_unavailable', 'version_incompatible', 'restore_failed',
    'model_family_changed', 'context_overflow')
  WHEN 'restored' THEN context_reason IS NULL OR context_reason IN ('workspace_partial', 'workspace_omitted', 'golden_switch')
  ELSE context_reason IS NULL END);
