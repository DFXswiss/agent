-- 0071_platform_key: the platform key `PK_e` and the users' credential keys sealed for it (rule E-50, ADR-470,
-- 04-crypto.md section 4.15, 02-data-model.md section 2.7).
--
-- `platform_key` holds the root-signed certificate of each epoch (the X25519 public key `kem` and the platform-log head
-- `seq` the root saw), `platform_key_wrap` the epoch sealed to each certified platform device (wrapped by the root,
-- `wrapped_by` NULL, or by a certified platform device holding it), `platform_cred_wrap` a user's credential key `CK`
-- of epoch `cred_epoch` sealed to the platform key of `platform_epoch` by a platform device that holds the key (or the
-- user). The hub never holds `PK` or `CK`: every row is ciphertext and a signature it checks with public keys only.
-- The user and device columns carry no foreign key (like `hub.community_wrap`): the rows are hub-wide and every org
-- export carries the tables completely (`agent_hub.backup.tables`). New tables only: nothing existing changes, and an
-- older hub or runner ignores them.

CREATE TABLE hub.platform_key (
  epoch      integer     PRIMARY KEY CHECK (epoch >= 1),
  kem        bytea       NOT NULL CHECK (octet_length(kem) = 32),
  seq        bigint      NOT NULL CHECK (seq >= 0),
  sig        bytea       NOT NULL CHECK (octet_length(sig) = 64),
  created_at timestamptz NOT NULL
);

CREATE TABLE hub.platform_key_wrap (
  epoch      integer     NOT NULL REFERENCES hub.platform_key (epoch),
  device_id  uuid        NOT NULL,
  wrap       bytea       NOT NULL,
  wrapped_by uuid        NULL,
  sig        bytea       NOT NULL CHECK (octet_length(sig) = 64),
  created_at timestamptz NOT NULL,
  PRIMARY KEY (epoch, device_id)
);
CREATE INDEX platform_key_wrap_device ON hub.platform_key_wrap (device_id);

CREATE TABLE hub.platform_cred_wrap (
  user_id        uuid        NOT NULL,
  cred_epoch     integer     NOT NULL CHECK (cred_epoch >= 1),
  platform_epoch integer     NOT NULL REFERENCES hub.platform_key (epoch),
  wrap           bytea       NOT NULL,
  wrapped_by     uuid        NOT NULL,
  sig            bytea       NOT NULL CHECK (octet_length(sig) = 64),
  created_at     timestamptz NOT NULL,
  PRIMARY KEY (user_id, cred_epoch, platform_epoch)
);
CREATE INDEX platform_cred_wrap_epoch ON hub.platform_cred_wrap (platform_epoch, user_id, cred_epoch);

REVOKE ALL ON hub.platform_key, hub.platform_key_wrap, hub.platform_cred_wrap FROM PUBLIC;
GRANT SELECT, INSERT, UPDATE, DELETE ON hub.platform_key, hub.platform_key_wrap, hub.platform_cred_wrap TO {writer};
