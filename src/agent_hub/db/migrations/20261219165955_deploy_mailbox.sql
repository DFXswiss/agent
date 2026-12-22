-- 20261219165955_deploy_mailbox: deploy targets and their sealed mailbox (ADR-849 sections 3 and 4)
-- requires: 20261210092540_row_history
--
-- A deploy target belongs to a workgroup and holds only public values in plaintext: the device's Ed25519 signing key
-- as one `ssh-ed25519` line, the device's and the reader's X25519 keys and the people to ask. Its label, repository,
-- environment, branch, gate target and the reader's private key are a record sealed under the workgroup key (`ct`,
-- `sig`, `header_text`; `agent_hub.deploy.record`), which the hub cannot open. Retiring sets `retired_at` and changes
-- nothing else (E-66); a change of the people to ask is a new `version`, its old value kept by `hub.keep_row`.
-- `refused_at` is the time of the newest `deploy.auth_refused` audit row of the target (at most one per minute).
--
-- The mailbox is append-only (E-66): one row per entry the hub accepted, numbered by `seq` per target without gaps.
-- `entry` is the canonical JSON of the sealed entry exactly as accepted; the hub opens none of its boxes. `request`,
-- `fingerprint`, `not_after` and `deployed` are the entry's plaintext metadata; `by_user` the person who stored a
-- signature (the device's entries have none). The device's request nonces live in `hub.request_nonce` with the key
-- `deploy-target.<target>` for the replay window of 600 s, like every other nonce.

CREATE TABLE hub.deploy_target (
  id          uuid        PRIMARY KEY,
  org_id      uuid        NOT NULL,
  wg_id       uuid        NOT NULL,
  device_sig  text        NOT NULL CHECK (device_sig ~ '^ssh-ed25519 [A-Za-z0-9+/]{{68}}$'),
  device_kem  bytea       NOT NULL CHECK (octet_length(device_kem) = 32),
  reader_kem  bytea       NOT NULL CHECK (octet_length(reader_kem) = 32),
  ask         uuid[]      NOT NULL CHECK (cardinality(ask) <= 20),
  version     integer     NOT NULL CHECK (version >= 1),
  epoch       integer     NOT NULL CHECK (epoch >= 1),
  header_text text        NOT NULL CHECK (octet_length(header_text) <= 4096),
  ct          bytea       NOT NULL CHECK (octet_length(ct) <= 4096),
  sig         bytea       NOT NULL CHECK (octet_length(sig) = 64),
  created_by  uuid        NOT NULL,
  created_at  timestamptz NOT NULL,
  updated_by  uuid        NOT NULL,
  updated_at  timestamptz NOT NULL,
  retired_by  uuid        NULL,
  retired_at  timestamptz NULL,
  refused_at  timestamptz NULL,
  CHECK ((retired_at IS NULL) = (retired_by IS NULL))
);
-- the targets of a workgroup, newest first (`GET /v1/workgroups/{wg}/deploy-targets`)
CREATE INDEX deploy_target_wg ON hub.deploy_target (wg_id, id);
-- rule E-66 (agent_hub.storage.history, pattern H): a change of the people to ask and a retirement are kept
CREATE TRIGGER deploy_target_history AFTER UPDATE OR DELETE ON hub.deploy_target
  FOR EACH ROW EXECUTE FUNCTION hub.keep_row('wg', 'wg_id', 'id', '', 'ask,version,updated_by,retired_at', '');

REVOKE ALL ON hub.deploy_target FROM PUBLIC;
GRANT SELECT, INSERT, UPDATE ON hub.deploy_target TO {writer};

CREATE TABLE hub.deploy_entry (
  target_id   uuid        NOT NULL,
  seq         bigint      NOT NULL CHECK (seq >= 1),
  id          uuid        NOT NULL,
  org_id      uuid        NOT NULL,
  wg_id       uuid        NOT NULL,
  kind        text        NOT NULL CHECK (kind IN ('proposal', 'signature', 'status')),
  request     text        NULL CHECK (request ~ '^[0-9a-f]{{64}}$'),
  fingerprint text        NULL CHECK (fingerprint ~ '^SHA256:[A-Za-z0-9+/]{{43}}$'),
  not_after   timestamptz NULL,
  deployed    text        NULL CHECK (deployed = '' OR deployed ~ '^[0-9a-f]{{64}}$'),
  by_user     uuid        NULL,
  entry       text        NOT NULL CHECK (octet_length(entry) <= 65536),
  received_at timestamptz NOT NULL,
  PRIMARY KEY (target_id, seq),
  UNIQUE (target_id, id),
  CHECK ((kind = 'signature') = (by_user IS NOT NULL)),
  CHECK ((kind = 'proposal') = (not_after IS NOT NULL)),
  CHECK ((kind = 'status') = (deployed IS NOT NULL)),
  CHECK ((kind = 'status') = (request IS NULL)),
  CHECK ((kind = 'signature') = (fingerprint IS NOT NULL))
);
-- the rate limits of ADR-849 section 3.5: the entries of one kind of a target in the last hour
CREATE INDEX deploy_entry_kind ON hub.deploy_entry (target_id, kind, received_at);
-- the release gate's check that a key's sealed signature over a request is in the mailbox before it counts (ADR-1821)
CREATE INDEX deploy_entry_signature ON hub.deploy_entry (target_id, request, fingerprint) WHERE kind = 'signature';

REVOKE ALL ON hub.deploy_entry FROM PUBLIC;
GRANT SELECT, INSERT ON hub.deploy_entry TO {writer};

CREATE TRIGGER deploy_entry_no_change BEFORE UPDATE OR DELETE ON hub.deploy_entry
  FOR EACH ROW EXECUTE FUNCTION hub.refuse_change();
CREATE TRIGGER deploy_entry_no_truncate BEFORE TRUNCATE ON hub.deploy_entry
  FOR EACH STATEMENT EXECUTE FUNCTION hub.refuse_change();
ALTER TABLE hub.deploy_entry ENABLE ALWAYS TRIGGER deploy_entry_no_change;
ALTER TABLE hub.deploy_entry ENABLE ALWAYS TRIGGER deploy_entry_no_truncate;
