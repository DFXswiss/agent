-- 20261215193222_minted_handover: the minted GitHub tokens runner devices hand to a central executor (ADR-538 step P4)
-- requires: 20261211140635_renewal_handover
--
-- Rule E-62, ADR-538 section 6 (step P4 of section 7, item 5); 02-data-model.md section 2.7, 03-api.md section 4.16a,
-- 04-crypto.md section 4.15f. A runner device keeps the owner and the SHA-256 of every GitHub token it minted through
-- the device flow (`runner.github_minted`), so that "GitHub trennen" revokes the token at GitHub. The strip of step P6
-- empties that table, so before it the runner device hands every row to the central executors, which revoke the token
-- on a disconnect: one row here per sender (`device_id`), owner, reference (`ref`, a SHA-256 over the token's hash, so
-- the hub never learns the hash itself), central executor and its certification (`executor_seq`, as in
-- `hub.renewal_handover`), with the token's hash sealed to that executor's device key (`sealed`, HPKE) and signed by
-- the sender (`sig`). The hub holds ciphertext and metadata only, never a key. The executor confirms its own copy
-- (`confirmed_at`, `confirmed_by`, `outcome`: `kept` or `refused`), and the sender deletes its own row only once one
-- copy is kept; while the newest copy of every executor is refused it keeps the row and revokes the token itself.
-- Nothing is deleted (E-66): the writer has no DELETE; the hub inserts a row and sets its confirmation once, nothing
-- else (`agent_hub.central.minted`). The device and owner columns carry no foreign key, like `hub.renewal_handover`:
-- the table is hub-wide and every org export carries it completely (`agent_hub.backup.tables`). A new table only:
-- nothing existing changes.

CREATE TABLE hub.minted_handover (
  id           uuid        PRIMARY KEY,
  device_id    uuid        NOT NULL,
  executor_id  uuid        NOT NULL,
  executor_seq bigint      NOT NULL CHECK (executor_seq >= 0),
  owner_id     uuid        NOT NULL,
  ref          text        NOT NULL CHECK (ref ~ '^[0-9a-f]{64}$'),
  sealed       bytea       NOT NULL CHECK (octet_length(sealed) BETWEEN 48 AND 4096),
  sig          bytea       NOT NULL CHECK (octet_length(sig) = 64),
  created_at   timestamptz NOT NULL,
  confirmed_at timestamptz NULL,
  confirmed_by uuid        NULL,
  outcome      text        NULL CHECK (outcome IN ('kept', 'refused')),
  CHECK ((confirmed_at IS NULL) = (confirmed_by IS NULL) AND (confirmed_at IS NULL) = (outcome IS NULL)),
  UNIQUE (device_id, owner_id, ref, executor_id, executor_seq)
);

-- the desired state of a central executor reads its open hand-overs on every poll (`agent_hub.central.device_state`)
CREATE INDEX minted_handover_open ON hub.minted_handover (executor_id, executor_seq, created_at)
  WHERE confirmed_at IS NULL;

REVOKE ALL ON hub.minted_handover FROM PUBLIC;
GRANT SELECT, INSERT, UPDATE ON hub.minted_handover TO {writer};
