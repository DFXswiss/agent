-- 0064_web_push: push notifications of the installed web app (ADR-456, 02-data-model.md section 2.6;
-- 2026-12-02).
--
-- - `push_key`: the hub's VAPID key pair (RFC 8292), used for nothing but push and apart from the signing key. One row,
--   created by the hub the first time a browser asks for the public key; no operator step on any machine (rule E-50).
-- - `push_subscription`: one row per browser that a user allowed to receive push notifications (the endpoint of the
--   browser vendor's push service and the two keys the payload is encrypted for, RFC 8291). The row lives on the hub,
--   so every device of the user lists and removes every subscription of the account; only the browser's own consent is
--   given on the device. An endpoint is unique: a browser that another user signs in with moves to that user.
--
-- Every change is additive: the previous hub code starts on this schema and never reads the tables.

CREATE TABLE hub.push_key (
  id          smallint    PRIMARY KEY CHECK (id = 1),
  private_key bytea       NOT NULL CHECK (octet_length(private_key) = 32),
  public_key  bytea       NOT NULL CHECK (octet_length(public_key) = 65),
  created_at  timestamptz NOT NULL
);

CREATE TABLE hub.push_subscription (
  id           uuid        PRIMARY KEY,
  user_id      uuid        NOT NULL REFERENCES hub.principal (id) ON DELETE CASCADE,
  endpoint     text        NOT NULL UNIQUE CHECK (octet_length(endpoint) BETWEEN 1 AND 2048),
  service      text        NOT NULL CHECK (service IN ('apple', 'google', 'mozilla', 'microsoft')),
  p256dh       bytea       NOT NULL CHECK (octet_length(p256dh) = 65),
  auth         bytea       NOT NULL CHECK (octet_length(auth) = 16),
  lang         text        NOT NULL CHECK (lang IN ('de', 'en')),
  created_at   timestamptz NOT NULL,
  updated_at   timestamptz NOT NULL,
  last_used_at timestamptz NULL,
  CHECK (created_at <= updated_at)
);
CREATE INDEX push_subscription_user ON hub.push_subscription (user_id, created_at);

REVOKE ALL ON hub.push_key FROM PUBLIC;
GRANT SELECT, INSERT, UPDATE, DELETE ON hub.push_key TO {writer};
REVOKE ALL ON hub.push_subscription FROM PUBLIC;
GRANT SELECT, INSERT, UPDATE, DELETE ON hub.push_subscription TO {writer};
