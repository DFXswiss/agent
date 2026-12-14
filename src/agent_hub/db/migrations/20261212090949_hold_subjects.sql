-- 20261212090949_hold_subjects: one hold for the owner confirmation of a send, for vault items and mailboxes (ADR-904 stages S2a and S2b)
-- requires: 20261211193612_vault_telegram
--
-- ADR-904 decision 8: the owner's optional confirmation per message holds a send at the hub until the confirming user
-- decides it. Stage S2b holds `telegram.send` with a vault item in `hub.vault_send`; stage S2a's `mail.send` with a
-- mailbox record is held in the same table (`agent_hub.vault.hold`), so there is one hold, one list
-- (`GET /v1/me/vault-confirmations`) and one decision (`PUT /v1/vault/items/<id>/confirmations/<operation>`, the
-- subject as `<id>`) for both.
--
-- A hold is keyed by its operation and its subject: `subject` names the kind (`vault_item`: the item `item_id`, as
-- before; `mailbox`: the mailbox record `mailbox_id`, a `hub.credential` of kind mailbox), and `subject_id` is the one
-- of the two that is set, so an operation that asks for a second item or mailbox is held there anew and only that subject's
-- confirming user decides it. Every row of S2b stays as it was (`subject` `vault_item`, `subject_id` = `item_id`). A
-- mailbox row is always a hold (`confirm_by` the mailbox's owner, `until` set); it is never counted by the rate bound
-- of `telegram.send`, which counts rows of one item. No foreign key to `hub.credential`, so a deleted mailbox record
-- takes nothing with it (as `hub.mailbox_use`).
--
-- The hub never deletes (E-66): a hold is decided once; an update keeps the old values in `hub.row_history`, keyed by
-- operation and subject now and selected by the operation's workgroup as before.

-- `subject_id` is a plain column (a backup restores every column of a row; a generated column takes no value) that a
-- trigger before every insert sets to the one ID that is set, so an insert of the previous hub release during a
-- rollout (S2b's, which names no subject) and a restored row get it alike; a check holds it there. The existing rows
-- get theirs while the history trigger is away, so filling the new column writes no history row: it changes no value a
-- row had.

DROP TRIGGER vault_send_history ON hub.vault_send;

ALTER TABLE hub.vault_send
  DROP CONSTRAINT vault_send_pkey,
  ALTER COLUMN item_id DROP NOT NULL,
  ADD COLUMN subject text NOT NULL DEFAULT 'vault_item',
  ADD COLUMN mailbox_id uuid NULL,
  ADD COLUMN subject_id uuid NULL;
UPDATE hub.vault_send SET subject_id = item_id;
ALTER TABLE hub.vault_send
  ALTER COLUMN subject_id SET NOT NULL,
  ADD CONSTRAINT vault_send_subject_check CHECK (subject IN ('vault_item', 'mailbox')),
  ADD CONSTRAINT vault_send_subject_item CHECK ((subject = 'vault_item') = (item_id IS NOT NULL)),
  ADD CONSTRAINT vault_send_subject_mailbox CHECK ((subject = 'mailbox') = (mailbox_id IS NOT NULL)),
  ADD CONSTRAINT vault_send_subject_id CHECK (subject_id = COALESCE(item_id, mailbox_id)),
  ADD CONSTRAINT vault_send_mailbox_held CHECK (subject <> 'mailbox' OR confirm_by IS NOT NULL);
ALTER TABLE hub.vault_send ADD PRIMARY KEY (operation_id, subject_id);

CREATE FUNCTION hub.vault_send_subject() RETURNS trigger
  LANGUAGE plpgsql SET search_path = pg_catalog, pg_temp AS $$
BEGIN
  NEW.subject_id := COALESCE(NEW.item_id, NEW.mailbox_id);
  RETURN NEW;
END
$$;
REVOKE ALL ON FUNCTION hub.vault_send_subject() FROM PUBLIC;
CREATE TRIGGER vault_send_subject BEFORE INSERT ON hub.vault_send
  FOR EACH ROW EXECUTE FUNCTION hub.vault_send_subject();

DROP INDEX hub.vault_send_confirm;
CREATE INDEX vault_send_confirm ON hub.vault_send (confirm_by, asked_at DESC, operation_id DESC, subject_id DESC)
  WHERE confirm_by IS NOT NULL;

CREATE TRIGGER vault_send_history AFTER UPDATE OR DELETE ON hub.vault_send
  FOR EACH ROW EXECUTE FUNCTION hub.keep_row('wg', 'wg_id', 'operation_id,subject_id', '', '', '');
