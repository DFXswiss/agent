-- 20261231210000_agent_proof: the agent's own proof for an act that a person proves with a passkey (ADR-4880)
-- requires: 20261210092540_row_history
--
-- One row per challenge the hub drew for an act of an agent with full access (`agent_hub.agents.proof`): what was asked
-- (act, target, SHA-256 of the content), the challenge and its end, the agent's signature (`signed_at`), the act
-- itself (`acted_at`, once) or the end without one (`voided_at`: the agent was revoked, or it asked again). The hub
-- never deletes a row (rule E-66); every update keeps the old values in `hub.row_history`.
-- Additive: the previous hub code starts on this schema and ignores the table.

CREATE TABLE hub.agent_proof (
  id             uuid        PRIMARY KEY,
  agent_id       uuid        NOT NULL,
  user_id        uuid        NOT NULL,
  act            text        NOT NULL CHECK (act ~ '^[a-z][a-z0-9_]{0,63}$'),
  target         text        NOT NULL CHECK (octet_length(target) BETWEEN 1 AND 256),
  content_sha256 bytea       NOT NULL CHECK (octet_length(content_sha256) = 32),
  challenge      bytea       NOT NULL CHECK (octet_length(challenge) = 32),
  created_at     timestamptz NOT NULL,
  expires_at     timestamptz NOT NULL,
  signed_at      timestamptz,
  signature      text        CHECK (octet_length(signature) = 86),
  acted_at       timestamptz,
  voided_at      timestamptz,
  CHECK ((signed_at IS NULL) = (signature IS NULL)),
  CHECK (acted_at IS NULL OR (signed_at IS NOT NULL AND voided_at IS NULL))
);
-- what a revocation voids and a new challenge replaces: the open rows of one agent
CREATE INDEX agent_proof_open ON hub.agent_proof (agent_id, act, target)
  WHERE acted_at IS NULL AND voided_at IS NULL;

CREATE TRIGGER agent_proof_history AFTER UPDATE OR DELETE ON hub.agent_proof
  FOR EACH ROW EXECUTE FUNCTION hub.keep_row('user', 'user_id', 'id', '', '', '');

REVOKE ALL ON hub.agent_proof FROM PUBLIC;
GRANT SELECT, INSERT, UPDATE ON hub.agent_proof TO {writer};
