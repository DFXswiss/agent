-- 20261212130514_central_secrets: the operator's secrets sealed to the central executors (rule E-62, ADR-538 sections 1, 2 and 5, step P3)
-- requires: 20261212130513_relay_grants
--
-- `central_secret` holds one version of one secret of the operator for one recipient central executor
-- (`agent_hub.central.secrets`, 04-crypto.md section 4.15d): the platform key of DFX access, the management key of
-- the DFX key issuer, and the tokens of the operator's pool. `sealed` is HPKE ciphertext to the recipient's device
-- key, `sig` the platform root's signature; the hub opens nothing. Appended, never changed or deleted (E-66); the
-- newest version of a secret counts. The device column carries no foreign key, like `hub.central_certificate`.

CREATE TABLE hub.central_secret (
  id         uuid        NOT NULL,
  version    integer     NOT NULL CHECK (version >= 1),
  device_id  uuid        NOT NULL,
  kind       text        NOT NULL CHECK (kind IN ('platform_model_key', 'platform_management_key', 'operator_subscription')),
  name       text        NOT NULL CHECK (name ~ '^[A-Za-z0-9._-]+$' AND length(name) <= 64),
  created_at timestamptz NOT NULL,
  sealed     bytea       NOT NULL CHECK (octet_length(sealed) BETWEEN 48 AND 6144),
  sig        bytea       NOT NULL CHECK (octet_length(sig) = 64),
  stored_at  timestamptz NOT NULL,
  PRIMARY KEY (id, version, device_id)
);
CREATE INDEX central_secret_device ON hub.central_secret (device_id, id, version DESC);

REVOKE ALL ON hub.central_secret FROM PUBLIC;
GRANT SELECT, INSERT ON hub.central_secret TO {writer};
