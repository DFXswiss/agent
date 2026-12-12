-- 20261212124012_relay_grants: the boot keys of the guests and the session grants of the central model relay (rule E-62, ADR-538 section 3a, step P3 part 2)
-- requires: 20261211210149_device_start_failures
--
-- `relay_key` holds the public boot key a runner reported for a session (outbox item `relay_key`): the key of the
-- guest's control process that answered the session's newest start or resume, 32 bytes. Appended, never changed or
-- deleted (E-66); the newest row of a session counts (`agent_hub.central.relay`).
-- `relay_grant` holds the session grants a central executor issued (`POST /v1/device/relay-grants`): ciphertext sealed
-- to the boot key (04-crypto.md section 4.15c), which the hub cannot open. Appended, never changed or deleted; the
-- newest row of a session and key counts. The device columns carry no foreign key, like `hub.central_certificate`.

CREATE TABLE hub.relay_key (
  id          bigserial   PRIMARY KEY,
  session_id  uuid        NOT NULL REFERENCES hub.session (id),
  device_id   uuid        NOT NULL,
  boot_key    bytea       NOT NULL CHECK (octet_length(boot_key) = 32),
  reported_at timestamptz NOT NULL
);
CREATE INDEX relay_key_session ON hub.relay_key (session_id, reported_at DESC, id DESC);

CREATE TABLE hub.relay_grant (
  grant_id    uuid        PRIMARY KEY,
  session_id  uuid        NOT NULL REFERENCES hub.session (id),
  executor_id uuid        NOT NULL,
  boot_key    bytea       NOT NULL CHECK (octet_length(boot_key) = 32),
  sealed      bytea       NOT NULL CHECK (octet_length(sealed) BETWEEN 48 AND 3072),
  created_at  timestamptz NOT NULL
);
CREATE INDEX relay_grant_session ON hub.relay_grant (session_id, boot_key, created_at DESC, grant_id DESC);

REVOKE ALL ON hub.relay_key, hub.relay_grant FROM PUBLIC;
GRANT SELECT, INSERT ON hub.relay_key, hub.relay_grant TO {writer};
GRANT USAGE ON SEQUENCE hub.relay_key_id_seq TO {writer};
