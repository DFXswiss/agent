-- 0106_central_executor: the central certificate and the routing of operations to a central executor (rule E-62,
-- ADR-538 sections 1 and 4, step P1; 02-data-model.md section 2.7, 03-api.md sections 4.16a and 8.3).
--
-- `central_certificate` holds the root-signed central certificates of platform devices (04-crypto.md section 4.15a):
-- the device and the platform-log head `seq` at which the root saw it certified, with the root's signature. Every
-- certificate is kept, one row per device and `seq`; only the newest of a device (its highest `seq`) counts. The writer
-- may only insert: no certificate is changed or deleted (E-66). The hub never holds a key: it checks the signature with
-- the root's public key and judges the validity against its verified platform log.
-- `operation.executor_id` names the central executor the hub routed an accepted operation to (NULL: the session's
-- device executes it, as before). The device column carries no foreign key, like `hub.platform_key_wrap`: the table is
-- hub-wide and every org export carries it completely (`agent_hub.backup.tables`). A new table and a new nullable column
-- only: nothing existing changes, and an older runner never sees either.

CREATE TABLE hub.central_certificate (
  device_id  uuid        NOT NULL,
  seq        bigint      NOT NULL CHECK (seq >= 0),
  sig        bytea       NOT NULL CHECK (octet_length(sig) = 64),
  created_at timestamptz NOT NULL,
  PRIMARY KEY (device_id, seq)
);

ALTER TABLE hub.operation ADD COLUMN executor_id uuid NULL;
-- the desired state reads both on every poll (`agent_hub.central.device_state`): only routed rows are indexed
CREATE INDEX operation_executor_open ON hub.operation (executor_id, decided_at)
  WHERE executor_id IS NOT NULL AND state IN ('accepted', 'executing');
CREATE INDEX operation_routed ON hub.operation (device_id, decided_at) WHERE executor_id IS NOT NULL;

REVOKE ALL ON hub.central_certificate FROM PUBLIC;
GRANT SELECT, INSERT ON hub.central_certificate TO {writer};
