-- 20261211193612_vault_telegram: the telegram_account kind, the owner's confirmation per message of telegram.send and the sends the hub held or allowed (ADR-904 stage S2b)
-- requires: 20261211055448_vault_ssh_confirm
--
-- ADR-904 stage S2b (rows 2d and 2e, decisions 8 and 13): `telegram.find` and `telegram.send` act as the owner's
-- Telegram account, an agent vault item of the new kind `telegram_account` (the app's api_id and api_hash and a signed-in
-- MTProto session, sealed like every item). The hub decides every use (rule E-76, `agent_hub.vault.store.use` with the
-- tool `telegram`).
--
-- `hub.vault_item.kind` takes `telegram_account`. `send_confirm_by` is the owner's optional confirmation per message
-- (decision 8, E-11: off by default, NULL): the user who switched it on, for whom every `telegram.send` with the item
-- then waits. Plaintext metadata the hub decides with, like the policy.
--
-- `hub.vault_send` holds one row per `telegram.send` and item the hub was asked about (keyed by both, so an operation
-- that asks for a second item never borrows a decision of the first): the operation, the item, the task, session,
-- workgroup and organization and when it was asked (`asked_at`) - the hub's rate bound counts these rows
-- (`agent_hub.vault.telegram.MAX_SENDS_PER_MINUTE`). A send held for a confirmation also names the user it waits for
-- (`confirm_by`), until when (`until`, `agent_hub.vault.telegram.CONFIRM_SECONDS` later) and that user's decision
-- (`allow`, `decided_at`, both NULL before). The chat and the text stay in the operation's sealed parameters (ADR-003).
--
-- The hub never deletes (E-66): a send is decided once, an update keeps the old values in `hub.row_history` (selected by
-- the workgroup of the operation, like the operation itself).

ALTER TABLE hub.vault_item DROP CONSTRAINT vault_item_kind_check;
ALTER TABLE hub.vault_item
  ADD CONSTRAINT vault_item_kind_check CHECK (
    kind IN ('login', 'api_key', 'mailbox', 'ssh_key', 'totp', 'certificate', 'secure_note', 'telegram_account')
  ),
  ADD COLUMN send_confirm_by uuid NULL;

CREATE TABLE hub.vault_send (
  operation_id uuid        NOT NULL REFERENCES hub.operation (id),
  item_id      uuid        NOT NULL REFERENCES hub.vault_item (id),
  org_id       uuid        NOT NULL,
  wg_id        uuid        NOT NULL,
  task_id      uuid        NOT NULL,
  session_id   uuid        NOT NULL,
  asked_at     timestamptz NOT NULL,
  confirm_by   uuid        NULL,
  until        timestamptz NULL,
  allow        boolean     NULL,
  decided_at   timestamptz NULL,
  CHECK ((confirm_by IS NULL) = (until IS NULL)),
  CHECK (until IS NULL OR until > asked_at),
  CHECK ((allow IS NULL) = (decided_at IS NULL)),
  CHECK (allow IS NULL OR confirm_by IS NOT NULL),
  PRIMARY KEY (operation_id, item_id)
);
CREATE INDEX vault_send_item ON hub.vault_send (item_id, asked_at DESC);
CREATE INDEX vault_send_confirm ON hub.vault_send (confirm_by, asked_at DESC, operation_id DESC, item_id DESC)
  WHERE confirm_by IS NOT NULL;

CREATE TRIGGER vault_send_history AFTER UPDATE OR DELETE ON hub.vault_send
  FOR EACH ROW EXECUTE FUNCTION hub.keep_row('wg', 'wg_id', 'operation_id,item_id', '', '', '');

REVOKE ALL ON hub.vault_send FROM PUBLIC;
GRANT SELECT, INSERT, UPDATE ON hub.vault_send TO {writer};
