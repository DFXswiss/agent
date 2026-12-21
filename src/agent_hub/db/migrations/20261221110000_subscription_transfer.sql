-- 20261221110000_subscription_transfer: transfer jobs of subscriptions between a user and an organization (ADR-1892)
-- requires: 20261220024000_vm_taken_at
--
-- ADR-1892 section 4: an admin's client moves its own further subscriptions to the organization (or, as the rollback,
-- the former owner moves them back), one record at a time; the hub keeps the job and one row per record with its
-- state, which every admin of the organization reads. The records themselves stay rows of `hub.credential` (same ID,
-- new owner); nothing here holds a key or a secret. The hub never deletes these rows (E-66): the writer holds no DELETE
-- right. New tables, and one widened check: an organization may own a `claude_subscription` record (never primary)
-- besides its company `github` records; an older hub never writes one, and nothing it stored breaks the new check.

ALTER TABLE hub.credential DROP CONSTRAINT credential_org_check;
ALTER TABLE hub.credential ADD CONSTRAINT credential_org_check
  CHECK (owner_kind = 'user' OR (kind IN ('github', 'claude_subscription') AND NOT is_primary));

CREATE TABLE hub.subscription_transfer (
  id          uuid        PRIMARY KEY,
  org_id      uuid        NOT NULL REFERENCES hub.org (id),
  started_by  uuid        NOT NULL REFERENCES hub.principal (id),
  direction   text        NOT NULL CHECK (direction IN ('to_org', 'to_user')),
  filter      text        NOT NULL CHECK (char_length(filter) <= 200),
  items       integer     NOT NULL CHECK (items BETWEEN 1 AND 200),
  done        integer     NOT NULL DEFAULT 0 CHECK (done >= 0),
  failed      integer     NOT NULL DEFAULT 0 CHECK (failed >= 0),
  created_at  timestamptz NOT NULL,
  updated_at  timestamptz NOT NULL
);
CREATE INDEX subscription_transfer_org ON hub.subscription_transfer (org_id, created_at DESC, id DESC);

CREATE TABLE hub.subscription_transfer_item (
  transfer_id   uuid        NOT NULL REFERENCES hub.subscription_transfer (id),
  credential_id uuid        NOT NULL,
  from_owner    uuid        NOT NULL,
  to_owner      uuid        NOT NULL,
  state         text        NOT NULL CHECK (state IN ('pending', 'done', 'failed')),
  reason        text        NULL CHECK (reason IS NULL OR char_length(reason) <= 64),
  updated_at    timestamptz NOT NULL,
  PRIMARY KEY (transfer_id, credential_id)
);
CREATE INDEX subscription_transfer_item_credential ON hub.subscription_transfer_item (credential_id);
CREATE INDEX subscription_transfer_item_pending ON hub.subscription_transfer_item (to_owner) WHERE state = 'pending';

REVOKE ALL ON hub.subscription_transfer, hub.subscription_transfer_item FROM PUBLIC;
GRANT SELECT, INSERT, UPDATE ON hub.subscription_transfer, hub.subscription_transfer_item TO {writer};
