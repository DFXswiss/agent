-- 20261219174500_step_confirmation: the person's single-use confirmation of one request of an agent on a step of the person (ADR-1750 gap G1)
-- requires: 20261210092540_row_history
--
-- While the feature `step_confirmation` is on, an active agent of an account with a passkey - a local agent and the
-- hosted orchestrator alike - takes a step of `agents.scope.ORCHESTRATOR_EXCEPTIONS` only with a confirmation the
-- person gave with a fresh passkey assertion for exactly that request (`agent_hub.stepconfirm`): the agent's first
-- request stores a pending row (`outcome` null, `fields` the decisive fields of its body the person sees) and is refused `403 confirmation_required`; the person confirms or
-- declines it (`decided_at`, `outcome`, `proven_by` the confirming passkey); the agent's repetition of the identical
-- request (method, concrete path, SHA-256 of its exact body) within `expires_at` consumes the confirmed row
-- (`used_at`, once). The hub never deletes a row (rule E-66); every update keeps the old values in `hub.row_history`.
-- Additive: the previous hub code starts on this schema and ignores the table.

CREATE TABLE hub.step_confirmation (
  id          uuid        PRIMARY KEY,
  user_id     uuid        NOT NULL,
  agent_id    uuid        NOT NULL,
  method      text        NOT NULL CHECK (method IN ('POST', 'PUT', 'PATCH', 'DELETE')),
  route       text        NOT NULL CHECK (octet_length(route) BETWEEN 1 AND 256),
  target      text        NOT NULL CHECK (octet_length(target) BETWEEN 1 AND 1024),
  request_sha256 bytea       NOT NULL CHECK (octet_length(request_sha256) = 32),
  -- the decisive fields of the body the person sees before confirming (`agent_hub.stepconfirm.gate.decisive`)
  fields      jsonb       NOT NULL DEFAULT '{}'::jsonb CHECK (jsonb_typeof(fields) = 'object'),
  created_at  timestamptz NOT NULL,
  expires_at  timestamptz NOT NULL,
  decided_at  timestamptz,
  outcome     text        CHECK (outcome IN ('confirmed', 'declined')),
  proven_by   text,
  used_at     timestamptz,
  CHECK ((decided_at IS NULL) = (outcome IS NULL)),
  CHECK (outcome = 'confirmed' OR proven_by IS NULL),
  CHECK (used_at IS NULL OR outcome = 'confirmed')
);
-- the gate's lookup of an unused row of the agent's exact request
CREATE INDEX step_confirmation_request ON hub.step_confirmation (user_id, agent_id, method, target, request_sha256)
  WHERE used_at IS NULL;
-- the person's list of the open confirmations, newest first: only the unexpired ones are read (`expires_at` is the
-- creation plus a fixed time, so its order is the order of creation)
CREATE INDEX step_confirmation_open ON hub.step_confirmation (user_id, expires_at DESC, id DESC)
  WHERE outcome IS NULL;

CREATE TRIGGER step_confirmation_history AFTER UPDATE OR DELETE ON hub.step_confirmation
  FOR EACH ROW EXECUTE FUNCTION hub.keep_row('user', 'user_id', 'id', '', '', '');

REVOKE ALL ON hub.step_confirmation FROM PUBLIC;
GRANT SELECT, INSERT, UPDATE ON hub.step_confirmation TO {writer};
