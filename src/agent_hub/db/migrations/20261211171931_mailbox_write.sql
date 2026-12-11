-- 20261211171931_mailbox_write: the owner's settings of the writing mail operations per mailbox and the mail.send operations held for the owner's confirmation (ADR-904 stage S2a)
-- requires: 20261210092540_row_history
--
-- ADR-904 decisions 8 and 13: the operations `mail.draft`, `mail.send` and `mail.label` act on a mailbox released to a
-- workgroup (ADR-099), and the hub decides every use (rule E-76, `agent_hub.mailboxes.store.use`).
--
-- `hub.mailbox_write` holds the owner's settings of one mailbox, plaintext metadata like the release mirror
-- `hub.mailbox_use`: `business` (a business mailbox serves every task of a workgroup it is released to; without a row,
-- or with false, it is personal and serves only its owner's tasks in a workgroup of the owner's private organization
-- where the owner is the only writer, decision 13) and `confirm` (every `mail.send` waits for the owner's confirmation
-- of the message, decision 8 - an optional setting, off by default, E-11). A mailbox without a row has both off.
--
-- `hub.mailbox_confirm` holds one row per `mail.send` and mailbox the hub held for the mailbox owner's confirmation
-- (keyed by both, so an operation that asks for a second mailbox never borrows the first owner's decision): the
-- operation, the mailbox and its owner, the task, session, workgroup and organization, when it was asked (`asked_at`) and until when it
-- waits (`until`, `agent_hub.mailboxes.store.CONFIRM_SECONDS` later), and the owner's decision (`allow`, `decided_at`,
-- both NULL before). The message itself stays in the operation's sealed parameters (ADR-003).
--
-- The hub never deletes either (E-66): a setting is replaced in place, a confirmation is decided once; every update keeps
-- the old values in `hub.row_history` (selected by the mailbox's owner). No foreign key to `hub.credential`, so a
-- deleted mailbox record takes nothing with it.

CREATE TABLE hub.mailbox_write (
  credential_id uuid        PRIMARY KEY,
  owner_id      uuid        NOT NULL,
  business      boolean     NOT NULL,
  confirm       boolean     NOT NULL,
  set_at        timestamptz NOT NULL
);

CREATE TABLE hub.mailbox_confirm (
  operation_id  uuid        NOT NULL REFERENCES hub.operation (id),
  credential_id uuid        NOT NULL,
  owner_id      uuid        NOT NULL,
  org_id        uuid        NOT NULL,
  wg_id         uuid        NOT NULL,
  task_id       uuid        NOT NULL,
  session_id    uuid        NOT NULL,
  asked_at      timestamptz NOT NULL,
  until         timestamptz NOT NULL,
  allow         boolean     NULL,
  decided_at    timestamptz NULL,
  CHECK ((allow IS NULL) = (decided_at IS NULL)),
  CHECK (until > asked_at),
  PRIMARY KEY (operation_id, credential_id)
);
CREATE INDEX mailbox_confirm_owner ON hub.mailbox_confirm (owner_id, asked_at DESC, operation_id DESC, credential_id DESC);

CREATE TRIGGER mailbox_write_history AFTER UPDATE OR DELETE ON hub.mailbox_write
  FOR EACH ROW EXECUTE FUNCTION hub.keep_row('user', 'owner_id', 'credential_id', '', '', '');
CREATE TRIGGER mailbox_confirm_history AFTER UPDATE OR DELETE ON hub.mailbox_confirm
  FOR EACH ROW EXECUTE FUNCTION hub.keep_row('user', 'owner_id', 'operation_id,credential_id', '', '', '');

REVOKE ALL ON hub.mailbox_write FROM PUBLIC;
REVOKE ALL ON hub.mailbox_confirm FROM PUBLIC;
GRANT SELECT, INSERT, UPDATE ON hub.mailbox_write TO {writer};
GRANT SELECT, INSERT, UPDATE ON hub.mailbox_confirm TO {writer};
