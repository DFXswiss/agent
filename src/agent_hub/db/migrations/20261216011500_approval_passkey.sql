-- 20261216011500_approval_passkey: the approval passkeys of deploy approvals (ADR-849 section 5) and their registration ceremony
-- requires: 20261210092540_row_history
-- requires: 0008_ceremony_recovery_rotate
--
-- An approval passkey is a dedicated ES256 credential whose WebAuthn assertion a deploy device verifies as an OpenSSH
-- webauthn-sk signature. It lives apart from `hub.passkey`, so the sign-in, the proof of a fresh assertion and the
-- identity bundle never know it. A person may hold several; retiring sets `retired_at` and deletes nothing (E-66).
-- The hub keeps no name for a key: the authenticator keeps the name the browser gave it.

CREATE TABLE hub.approval_passkey (
  credential_id bytea       PRIMARY KEY CHECK (octet_length(credential_id) BETWEEN 1 AND 1023),
  user_id       uuid        NOT NULL,
  public_key    bytea       NOT NULL CHECK (octet_length(public_key) = 65 AND get_byte(public_key, 0) = 4),
  sign_count    bigint      NOT NULL DEFAULT 0 CHECK (sign_count >= 0),
  created_at    timestamptz NOT NULL,
  retired_at    timestamptz NULL
);
CREATE INDEX approval_passkey_user ON hub.approval_passkey (user_id, created_at);
-- rule E-66 (agent_hub.storage.history, pattern H): a retirement and every deletion are kept
CREATE TRIGGER approval_passkey_history AFTER UPDATE OR DELETE ON hub.approval_passkey
  FOR EACH ROW EXECUTE FUNCTION hub.keep_row('user', 'user_id', 'credential_id', '', 'public_key,retired_at', '');

REVOKE ALL ON hub.approval_passkey FROM PUBLIC;
-- DELETE only for the release of an unaccepted registration (agent_hub.auth.jobs.USER_ROWS); the trigger keeps it
GRANT SELECT, INSERT, UPDATE, DELETE ON hub.approval_passkey TO {writer};

ALTER TABLE hub.ceremony DROP CONSTRAINT ceremony_kind_check;
ALTER TABLE hub.ceremony ADD CONSTRAINT ceremony_kind_check
  CHECK (kind IN ('register', 'login', 'add_passkey', 'recovery', 'recovery_rotate', 'add_approval_passkey'));
