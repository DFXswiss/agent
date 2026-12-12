-- 20261211171931_mailbox_write: the owner's settings of the writing mail operations per mailbox (ADR-904 stage S2a)
-- requires: 20261210092540_row_history
--
-- ADR-904 decisions 8 and 13: the operations `mail.draft`, `mail.send` and `mail.label` act on a mailbox released to a
-- workgroup (ADR-099), and the hub decides every use (rule E-76, `agent_hub.mailboxes.writing.use`).
--
-- `hub.mailbox_write` holds the owner's settings of one mailbox, plaintext metadata like the release mirror
-- `hub.mailbox_use`: `business` (a business mailbox serves every task of a workgroup it is released to; without a row,
-- or with false, it is personal and serves only its owner's own tasks in a workgroup of the owner's private organization
-- where the owner is the only writer, decision 13) and `confirm` (every `mail.send` waits for the owner's confirmation
-- of the message, decision 8 - an optional setting, off by default, E-11). A mailbox without a row has both off.
--
-- A `mail.send` held for the owner's confirmation is held in the one hold of stage S2b (`hub.vault_send` with the
-- subject `mailbox`, migration `20261212090949_hold_subjects`), never in a table of its own.
--
-- The hub never deletes (E-66): a setting is replaced in place; every update keeps the old values in `hub.row_history`
-- (selected by the mailbox's owner). No foreign key to `hub.credential`, so a deleted mailbox record takes nothing with
-- it.

CREATE TABLE hub.mailbox_write (
  credential_id uuid        PRIMARY KEY,
  owner_id      uuid        NOT NULL,
  business      boolean     NOT NULL,
  confirm       boolean     NOT NULL,
  set_at        timestamptz NOT NULL
);

CREATE TRIGGER mailbox_write_history AFTER UPDATE OR DELETE ON hub.mailbox_write
  FOR EACH ROW EXECUTE FUNCTION hub.keep_row('user', 'owner_id', 'credential_id', '', '', '');

REVOKE ALL ON hub.mailbox_write FROM PUBLIC;
GRANT SELECT, INSERT, UPDATE ON hub.mailbox_write TO {writer};
