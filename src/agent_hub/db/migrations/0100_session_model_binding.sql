-- 0099_session_model_binding: the model and provider family a session is bound to (ADR-791; 02-data-model.md
-- section 2.4).
--
-- `bound_family` is the provider family that may serve the session: `claude` (the owner's own subscription or API key,
-- the organization's subscriptions) or `openrouter` (DFX access over OpenRouter, `platform`). `bound_model_id` is the
-- model the session was started on (NULL: the family's default, Claude Code's own default model). Both are set once,
-- from the first transition of the session that reports its model access (`agent_hub.sessions.transitions.record`),
-- and never change afterwards (the trigger refuses it). The device state hands the binding to whichever device runs
-- the session, also to a successor after a device failure or a failed attempt (`failover_of`).
--
-- A live session (not `stopped`/`failed`) that already reported its access is bound to what it reported: its access's
-- family and its model. A session that was served across families before this change (a model of one family next to
-- an access of the other) therefore carries a binding to a model of the other family; the runner ends it with
-- `model_not_allowed` (ADR-791 section 5). Ended sessions keep NULL: what they ran on is history.
--
-- `session.context_reason` gains the fallback reason `model_family_changed`: the successor of such a session starts a
-- new conversation, because the checkpoint's conversation carries the other family's model.
--
-- Additive: the previous hub code starts on this schema and ignores the new columns; the relaxed checks admit every
-- existing row.

ALTER TABLE hub.session
  ADD COLUMN bound_family text NULL CHECK (bound_family IN ('claude', 'openrouter')),
  ADD COLUMN bound_model_id text NULL CHECK (bound_model_id ~ '^[A-Za-z0-9][A-Za-z0-9._:/@+-]{{0,127}}$'),
  ADD CONSTRAINT session_bound_model_family CHECK (bound_model_id IS NULL OR bound_family IS NOT NULL);

UPDATE hub.session
   SET bound_family = CASE model_access WHEN 'platform' THEN 'openrouter' ELSE 'claude' END,
       bound_model_id = CASE WHEN model_id ~ '^[A-Za-z0-9][A-Za-z0-9._:/@+-]{{0,127}}$' THEN model_id END
 WHERE model_access IS NOT NULL AND state NOT IN ('stopped', 'failed');

CREATE FUNCTION hub.session_binding_fixed() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
  IF OLD.bound_family IS NOT NULL
     AND (NEW.bound_family IS DISTINCT FROM OLD.bound_family
          OR NEW.bound_model_id IS DISTINCT FROM OLD.bound_model_id) THEN
    RAISE EXCEPTION 'the model binding of session % never changes', OLD.id;
  END IF;
  RETURN NEW;
END
$$;
REVOKE ALL ON FUNCTION hub.session_binding_fixed() FROM PUBLIC;

CREATE TRIGGER session_binding_fixed BEFORE UPDATE OF bound_family, bound_model_id ON hub.session
  FOR EACH ROW EXECUTE FUNCTION hub.session_binding_fixed();

ALTER TABLE hub.session DROP CONSTRAINT session_context_reason_check;
ALTER TABLE hub.session ADD CONSTRAINT session_context_reason_check CHECK (context_reason IN (
  'context_missing', 'context_invalid', 'context_unavailable', 'version_incompatible', 'restore_failed',
  'model_family_changed', 'workspace_partial', 'workspace_omitted', 'golden_switch'));
ALTER TABLE hub.session DROP CONSTRAINT session_context_reason;
ALTER TABLE hub.session ADD CONSTRAINT session_context_reason CHECK (CASE context_restore
  WHEN 'fallback' THEN context_reason IS NOT NULL AND context_reason IN (
    'context_missing', 'context_invalid', 'context_unavailable', 'version_incompatible', 'restore_failed',
    'model_family_changed')
  WHEN 'restored' THEN context_reason IS NULL OR context_reason IN ('workspace_partial', 'workspace_omitted', 'golden_switch')
  ELSE context_reason IS NULL END);
