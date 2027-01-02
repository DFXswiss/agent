-- 20270101132200_agent_key_forms: an agent's own passkey, a staged key bundle and the agent's proof for a step (ADR-5003)
-- requires: 20270101062213_agent_confirmed_by
-- requires: 20261228191500_person_acts_any_repository
-- requires: 20261216011500_approval_passkey
--
-- Three forms in which the person's agent with full access takes a step that needed the person's authenticator:
--
-- `hub.agent_passkey` holds the WebAuthn credentials of an agent itself, and `hub.agent_passkey_session` the browser
-- sessions they signed in. They live apart from `hub.passkey` and `hub.browser_session`, so no check of the person's
-- gesture, no identity bundle and no count of the person's passkeys ever finds one. Every use asks `hub.agent` whether
-- the agent is still active, so a credential ends with its agent. `hub.ceremony.agent_id` binds a registration to the
-- agent that began it.
--
-- `hub.bundle_stage` holds the key bundle an agent made for a passkey of the person next to the stored one. The stored
-- bundle stays until the person's own client opened the new one and wrote it itself.
--
-- `hub.step_confirmation.proven_agent` and `proof_id` name the agent's own proof (`hub.agent_proof`) in the place of
-- the person's passkey (`proven_by`); a row holds one of the two.
--
-- The hub never deletes a row of the three tables (rule E-66); every update keeps the old values in
-- `hub.row_history`, without the ciphertext. Additive: the previous hub code starts on this schema and ignores it.

ALTER TABLE hub.ceremony ADD COLUMN agent_id uuid NULL;

CREATE TABLE hub.agent_passkey (
  credential_id bytea       PRIMARY KEY CHECK (octet_length(credential_id) BETWEEN 1 AND 1023),
  agent_id      uuid        NOT NULL,
  user_id       uuid        NOT NULL,
  public_key    bytea       NOT NULL CHECK (octet_length(public_key) = 65 AND get_byte(public_key, 0) = 4),
  sign_count    bigint      NOT NULL DEFAULT 0 CHECK (sign_count >= 0),
  created_at    timestamptz NOT NULL,
  last_used_at  timestamptz NULL,
  removed_at    timestamptz NULL
);
-- the credentials shown with an agent
CREATE INDEX agent_passkey_agent ON hub.agent_passkey (agent_id, created_at) WHERE removed_at IS NULL;
CREATE TRIGGER agent_passkey_history AFTER UPDATE OR DELETE ON hub.agent_passkey
  FOR EACH ROW EXECUTE FUNCTION hub.keep_row('user', 'user_id', 'credential_id', '', 'agent_id,public_key,removed_at', '');
REVOKE ALL ON hub.agent_passkey FROM PUBLIC;
GRANT SELECT, INSERT, UPDATE ON hub.agent_passkey TO {writer};

CREATE TABLE hub.agent_passkey_session (
  key_id        text        PRIMARY KEY CHECK (key_id ~ '^session\.[0-9a-f]{{32}}$'),
  agent_id      uuid        NOT NULL,
  user_id       uuid        NOT NULL,
  credential_id bytea       NOT NULL,
  public_key    bytea       NOT NULL CHECK (octet_length(public_key) = 65),
  statement     text        NOT NULL,
  created_at    timestamptz NOT NULL,
  expires_at    timestamptz NOT NULL,
  ended_at      timestamptz NULL
);
-- what the removal of a credential ends
CREATE INDEX agent_passkey_session_open ON hub.agent_passkey_session (credential_id) WHERE ended_at IS NULL;
CREATE TRIGGER agent_passkey_session_history AFTER UPDATE OR DELETE ON hub.agent_passkey_session
  FOR EACH ROW EXECUTE FUNCTION hub.keep_row('user', 'user_id', 'key_id', '', '', '');
REVOKE ALL ON hub.agent_passkey_session FROM PUBLIC;
GRANT SELECT, INSERT, UPDATE ON hub.agent_passkey_session TO {writer};

CREATE TABLE hub.bundle_stage (
  id         uuid        PRIMARY KEY,
  user_id    uuid        NOT NULL,
  slot       text        NOT NULL CHECK (slot ~ '^passkey:[A-Za-z0-9_-]+$'),
  ct         bytea       NOT NULL CHECK (octet_length(ct) BETWEEN 1 AND 4096),
  agent_id   uuid        NOT NULL,
  created_at timestamptz NOT NULL,
  closed_at  timestamptz NULL,
  outcome    text        NULL CHECK (outcome IN ('proven', 'kept', 'replaced', 'revoked')),
  CHECK ((closed_at IS NULL) = (outcome IS NULL))
);
-- at most one open bundle per slot
CREATE UNIQUE INDEX bundle_stage_open ON hub.bundle_stage (user_id, slot) WHERE closed_at IS NULL;
-- what a revocation closes
CREATE INDEX bundle_stage_agent ON hub.bundle_stage (agent_id) WHERE closed_at IS NULL;
CREATE TRIGGER bundle_stage_history AFTER UPDATE OR DELETE ON hub.bundle_stage
  FOR EACH ROW EXECUTE FUNCTION hub.keep_row('user', 'user_id', 'id', 'ct', '', '');
REVOKE ALL ON hub.bundle_stage FROM PUBLIC;
GRANT SELECT, INSERT, UPDATE ON hub.bundle_stage TO {writer};

ALTER TABLE hub.step_confirmation ADD COLUMN proven_agent uuid NULL;
ALTER TABLE hub.step_confirmation ADD COLUMN proof_id uuid NULL;
ALTER TABLE hub.step_confirmation ADD CONSTRAINT step_confirmation_agent_proof_check
  CHECK ((proven_agent IS NULL) = (proof_id IS NULL)
    AND (proven_agent IS NULL OR (proven_by IS NULL AND outcome = 'confirmed' AND proven_agent = agent_id)));
