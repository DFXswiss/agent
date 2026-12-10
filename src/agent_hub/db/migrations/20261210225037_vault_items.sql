-- 20261210225037_vault_items: the agent vault: items of personal, workgroup and organization collections with their policy (ADR-101, ADR-904 S1a)
-- requires: 20261210092540_row_history
--
-- One row per vault item (02-data-model.md section 2.7, 04-crypto.md section 4.4a): the sealed record as it was sent
-- (`header_text`, `ct`, `sig`) and the metadata the hub needs for routing only (ADR-003): the collection (`scope` and
-- `scope_id`: `cred` and the owner's user ID for a personal collection, sealed under the owner's `CK`; `wg` or `org`
-- and that scope's ID, sealed under its `WK`/`OK`), the item kind, version and key epoch, the optional expiry, the
-- policy (`policy_wgs` the workgroups that may use the item, `policy_tasks` and `policy_tools` a list or NULL for
-- every task or tool) and the revocation. Name, purpose, tags and every field of the item stay inside `ct`.
--
-- The hub never deletes an item (E-66): a revocation is a mark (`revoked_at`, `revoked_by`) after which no route
-- hands the record to a device; every update and the revocation keep the old values in `hub.row_history` (without
-- `ct`, as for `hub.credential`), selected by the collection's owner (`=scope`: `cred` counts as the owner).

CREATE TABLE hub.vault_item (
  id            uuid        PRIMARY KEY,
  scope         text        NOT NULL CHECK (scope IN ('cred', 'wg', 'org')),
  scope_id      uuid        NOT NULL,
  org_id        uuid        NULL,
  kind          text        NOT NULL
                CHECK (kind IN ('login', 'api_key', 'mailbox', 'ssh_key', 'totp', 'certificate', 'secure_note')),
  version       integer     NOT NULL CHECK (version >= 1),
  epoch         integer     NOT NULL CHECK (epoch >= 1),
  header_text   text        NOT NULL,
  ct            bytea       NOT NULL,
  sig           bytea       NOT NULL CHECK (octet_length(sig) = 64),
  expires_at    timestamptz NULL,
  policy_wgs    jsonb       NOT NULL CHECK (jsonb_typeof(policy_wgs) = 'array'),
  policy_tasks  jsonb       NULL CHECK (policy_tasks IS NULL OR jsonb_typeof(policy_tasks) = 'array'),
  policy_tools  jsonb       NULL CHECK (policy_tools IS NULL OR jsonb_typeof(policy_tools) = 'array'),
  policy_set_at timestamptz NOT NULL,
  policy_set_by uuid        NOT NULL,
  created_at    timestamptz NOT NULL,
  created_by    uuid        NOT NULL,
  updated_at    timestamptz NOT NULL,
  updated_by    uuid        NOT NULL,
  revoked_at    timestamptz NULL,
  revoked_by    uuid        NULL,
  CHECK ((scope = 'cred') = (org_id IS NULL)),
  CHECK ((revoked_at IS NULL) = (revoked_by IS NULL))
);
CREATE INDEX vault_item_collection ON hub.vault_item (scope, scope_id, updated_at DESC, id DESC);
CREATE INDEX vault_item_policy_wgs ON hub.vault_item USING gin (policy_wgs);

CREATE TRIGGER vault_item_history AFTER UPDATE OR DELETE ON hub.vault_item
  FOR EACH ROW EXECUTE FUNCTION hub.keep_row('=scope', 'scope_id', 'id', 'ct', '', '');

REVOKE ALL ON hub.vault_item FROM PUBLIC;
GRANT SELECT, INSERT, UPDATE ON hub.vault_item TO {writer};
