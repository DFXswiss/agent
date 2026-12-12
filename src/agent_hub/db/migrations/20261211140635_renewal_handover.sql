-- 20261211140635_renewal_handover: the pending renewals runner devices hand to a central executor (ADR-538 step P2)
-- requires: 20261210111730_central_executor
--
-- Rule E-62, ADR-538 section 6 (step P2 of section 7); 02-data-model.md section 2.7, 03-api.md section 4.16a,
-- 04-crypto.md section 4.15b. A renewal of a further subscription holds the provider's new refresh token until the hub
-- confirmed the record's next version (ADR-092 section 2). Once the measurement of the owner is central, only the
-- measuring central executor may write it, so the runner device that holds such a row hands it over: one row here per
-- sender (`device_id`), record, replaced version, central executor and its certification (`executor_seq`, the
-- `platform_seq` of the executor's `device_certify` whose keys the copy is sealed to: an executor certified again
-- under the same device ID gets a new copy), with the two sealed records of the renewal
-- sealed to that executor's device key (`sealed`, HPKE) and signed by the sender (`sig`). The hub holds ciphertext and
-- metadata only, never a key. The executor that wrote the renewal confirms every row of the same sender, record and
-- version (`confirmed_at`, `confirmed_by`, `outcome`), and the sender then deletes its own row.
-- Nothing is deleted (E-66): the writer has no DELETE; the hub inserts a row and sets its confirmation once, nothing
-- else (`agent_hub.central.renewals`). The device and record
-- columns carry no foreign key, like `hub.central_certificate`: the table is hub-wide and every org export carries it
-- completely (`agent_hub.backup.tables`). A new table only: nothing existing changes.

CREATE TABLE hub.renewal_handover (
  id              uuid        PRIMARY KEY,
  device_id       uuid        NOT NULL,
  executor_id     uuid        NOT NULL,
  executor_seq    bigint      NOT NULL CHECK (executor_seq >= 0),
  subscription_id uuid        NOT NULL,
  owner_id        uuid        NOT NULL,
  base_version    bigint      NOT NULL CHECK (base_version >= 0),
  sealed          bytea       NOT NULL CHECK (octet_length(sealed) BETWEEN 48 AND 196608),
  sig             bytea       NOT NULL CHECK (octet_length(sig) = 64),
  created_at      timestamptz NOT NULL,
  confirmed_at    timestamptz NULL,
  confirmed_by    uuid        NULL,
  outcome         text        NULL CHECK (outcome IN ('written', 'gone', 'superseded', 'refused')),
  CHECK ((confirmed_at IS NULL) = (confirmed_by IS NULL) AND (confirmed_at IS NULL) = (outcome IS NULL)),
  UNIQUE (device_id, subscription_id, base_version, executor_id, executor_seq)
);

-- the desired state of a central executor reads its open hand-overs on every poll (`agent_hub.central.device_state`)
CREATE INDEX renewal_handover_open ON hub.renewal_handover (executor_id, executor_seq, created_at)
  WHERE confirmed_at IS NULL;

REVOKE ALL ON hub.renewal_handover FROM PUBLIC;
GRANT SELECT, INSERT, UPDATE ON hub.renewal_handover TO {writer};
