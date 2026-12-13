-- 20261212104023_central_credential: the model-access records of the families openai and google sealed only to the central executor, and the device requests model.check and model.login (ADR-1027, ADR-538)
-- requires: 0099_telegram_bot
-- requires: 20261210111730_central_executor
--
-- ADR-1027 with ADR-538 sections 1 to 4 (rule E-62, owner decision 1 of 2026-12-12): the model-access records of the
-- provider families `openai` and `google` (an API key or a subscription login of each) never go through a runner
-- device. They are no rows of `hub.credential`, whose records are sealed under the owner's `CK` that every eligible
-- device and every platform device holds, but rows of `hub.central_credential`, sealed to the device key of every valid
-- central executor (`agent_hub.crypto.central_credential`): the hub stores ciphertext, the signature and the metadata
-- (owner, kind, version, times, the devices it is sealed to - their IDs as text, the form every array of the export
-- has, `agent_hub.backup.tables`) and never a key.
--
-- One live row per owner and kind. The hub never deletes (E-66): a removal sets `removed_at`, a later write of the kind
-- starts a new row; an update keeps the old values (without `ct`) in `hub.row_history`. The writer holds no DELETE
-- right. No row of `hub.credential_notice` names these kinds - a runner device is never noticed of them -, so its kind
-- constraint stays as it is.
--
-- `hub.device_request` takes the kinds `model.check` (does the stored record of a kind work: the central executor lists
-- the provider's models with it) and `model.login` (the subscription login of a family, run by the central executor in
-- a login VM of its own host); the hub takes either only for a valid central executor (`agent_hub.requests.store`).
--
-- Everything is additive: the previous hub code starts on this schema and never reads the table or the new kinds.

CREATE TABLE hub.central_credential (
  id          uuid        PRIMARY KEY,
  owner_id    uuid        NOT NULL REFERENCES hub.principal (id),
  kind        text        NOT NULL
              CHECK (kind IN ('openai_api_key', 'openai_subscription', 'google_api_key', 'google_subscription')),
  version     integer     NOT NULL CHECK (version >= 1),
  header_text text        NOT NULL,
  ct          bytea       NOT NULL,
  sig         bytea       NOT NULL CHECK (octet_length(sig) = 64),
  recipients  text[]      NOT NULL CHECK (cardinality(recipients) BETWEEN 1 AND 16),
  created_at  timestamptz NOT NULL,
  updated_at  timestamptz NOT NULL,
  removed_at  timestamptz NULL
);
CREATE UNIQUE INDEX central_credential_owner_kind ON hub.central_credential (owner_id, kind) WHERE removed_at IS NULL;

CREATE TRIGGER central_credential_history AFTER UPDATE OR DELETE ON hub.central_credential
  FOR EACH ROW EXECUTE FUNCTION hub.keep_row('user', 'owner_id', 'id', 'ct', '', '');

REVOKE ALL ON hub.central_credential FROM PUBLIC;
GRANT SELECT, INSERT, UPDATE ON hub.central_credential TO {writer};

ALTER TABLE hub.device_request DROP CONSTRAINT device_request_kind_check;
ALTER TABLE hub.device_request ADD CONSTRAINT device_request_kind_check
  CHECK (kind IN ('github.connect', 'claude.login', 'credential.check', 'mailbox.check', 'github.pull_status',
    'vnc.open', 'mac.restore', 'process.profile', 'terminal.attach', 'telegram.link', 'model.check', 'model.login'));
