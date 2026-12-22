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

-- E-66: what an update overwrites is kept (`agent_hub.storage.history`); a job is its organization's, an item belongs
-- to the owner its record moves to
CREATE TRIGGER subscription_transfer_history AFTER UPDATE OR DELETE ON hub.subscription_transfer
  FOR EACH ROW EXECUTE FUNCTION hub.keep_row('org', 'org_id', 'id', '', 'items,done,failed', '');
CREATE TRIGGER subscription_transfer_item_history AFTER UPDATE OR DELETE ON hub.subscription_transfer_item
  FOR EACH ROW EXECUTE FUNCTION hub.keep_row('owner', 'to_owner', 'transfer_id,credential_id', '', 'from_owner,to_owner,state,reason', '');

-- the rows of a subscription belong to its owner, now also an organization: their kept rows take kind `owner` (an
-- organization's ID resolves to `org`, a user's to `user`) instead of `user`, so an organization's export carries them
DROP TRIGGER subscription_account_history ON hub.subscription_account;
CREATE TRIGGER subscription_account_history AFTER UPDATE OR DELETE ON hub.subscription_account
  FOR EACH ROW EXECUTE FUNCTION hub.keep_row('owner', 'owner_id', 'credential_id', '', 'account_ref,source', '');
DROP TRIGGER subscription_need_history ON hub.subscription_need;
CREATE TRIGGER subscription_need_history AFTER UPDATE OR DELETE ON hub.subscription_need
  FOR EACH ROW EXECUTE FUNCTION hub.keep_row('owner', 'owner_id', 'credential_id', '', 'cause,blocker,device_id', '');
DROP TRIGGER subscription_quota_history ON hub.subscription_quota;
CREATE TRIGGER subscription_quota_history AFTER UPDATE OR DELETE ON hub.subscription_quota
  FOR EACH ROW EXECUTE FUNCTION hub.keep_row('owner', 'owner_id', 'credential_id', '', 'windows,unreadable', '');
DROP TRIGGER subscription_sample_history ON hub.subscription_sample;
CREATE TRIGGER subscription_sample_history AFTER UPDATE OR DELETE ON hub.subscription_sample
  FOR EACH ROW EXECUTE FUNCTION hub.keep_row('owner', 'owner_id', 'credential_id,bucket', '', '', '');
DROP TRIGGER subscription_usage_history ON hub.subscription_usage;
CREATE TRIGGER subscription_usage_history AFTER UPDATE OR DELETE ON hub.subscription_usage
  FOR EACH ROW EXECUTE FUNCTION hub.keep_row('owner', 'owner_id', 'credential_id,slot,user_id,session_id', '', 'owner_id,org_id', '');
DROP TRIGGER subscription_use_history ON hub.subscription_use;
CREATE TRIGGER subscription_use_history AFTER UPDATE OR DELETE ON hub.subscription_use
  FOR EACH ROW EXECUTE FUNCTION hub.keep_row('owner', 'owner_id', 'credential_id', '', '', '');
DROP TRIGGER mailbox_write_history ON hub.mailbox_write;
CREATE TRIGGER mailbox_write_history AFTER UPDATE OR DELETE ON hub.mailbox_write
  FOR EACH ROW EXECUTE FUNCTION hub.keep_row('owner', 'owner_id', 'credential_id', '', '', '');

REVOKE ALL ON hub.subscription_transfer, hub.subscription_transfer_item FROM PUBLIC;
GRANT SELECT, INSERT, UPDATE ON hub.subscription_transfer, hub.subscription_transfer_item TO {writer};
