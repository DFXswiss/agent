-- 20261212154500_direct_messages: direct messages between members: the sealed message, who to whom, read time; never deleted
-- requires: 20261211141501_monitor
--
-- ADR-1050: a member writes to another member of an organization both belong to (`agent_hub.directmessages`). The
-- hub keeps the signed, sealed message as it came (`header`, `ct`, `sig`: it holds no key that opens it) with the
-- metadata it needs: the organization, the sender person, the principal that signed (the person or one of its
-- agents), the recipient person, the reply reference and its thread, its receive time, the ciphertext size and the
-- time the recipient read it. The user columns carry no foreign key (like `hub.audit` and the community).
--
-- Rule E-66 (the hub does not delete): a row is never deleted or changed; the one change is `read_at`, set once from
-- null. The trigger refuses everything else, also under `session_replication_role = replica` (`ENABLE ALWAYS`).
--
-- `notification.kind` gains `message.direct` (ADR-1050 C5). As in `20261211180947_work_watchers`, the migration
-- reads the kinds the check admits in the database it runs on and adds its one to them, so a kind another migration
-- admitted (whatever its ID) stays. NOT VALID as before: the existing rows are not scanned.
--
-- Additive: the previous hub code starts on this schema and ignores the new table.

CREATE TABLE hub.direct_message (
  id           uuid        PRIMARY KEY,
  org_id       uuid        NOT NULL,
  sender_id    uuid        NOT NULL,
  author_id    uuid        NOT NULL,
  recipient_id uuid        NOT NULL,
  reply_to     uuid        NULL,
  thread_id    uuid        NOT NULL,
  created_at   timestamptz NOT NULL,
  ct_bytes     integer     NOT NULL CHECK (ct_bytes BETWEEN 1 AND 16384),
  header       jsonb       NOT NULL,
  ct           bytea       NOT NULL CHECK (octet_length(ct) = ct_bytes),
  sig          bytea       NOT NULL CHECK (octet_length(sig) = 64),
  read_at      timestamptz NULL,
  CHECK (recipient_id <> sender_id),
  CHECK (reply_to IS NOT NULL OR thread_id = id)
);
CREATE INDEX direct_message_received ON hub.direct_message (org_id, recipient_id, sender_id, created_at DESC, id DESC);
CREATE INDEX direct_message_sent ON hub.direct_message (org_id, sender_id, recipient_id, created_at DESC, id DESC);
CREATE INDEX direct_message_thread ON hub.direct_message (thread_id);

CREATE FUNCTION hub.direct_message_kept() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
  IF TG_OP <> 'UPDATE' THEN
    RAISE EXCEPTION 'a direct message is never removed' USING ERRCODE = 'P0001';
  END IF;
  IF OLD.read_at IS NOT NULL OR NEW.read_at IS NULL
     OR (to_jsonb(NEW) - 'read_at') IS DISTINCT FROM (to_jsonb(OLD) - 'read_at') THEN
    RAISE EXCEPTION 'only the read time of a direct message is set, once' USING ERRCODE = 'P0001';
  END IF;
  RETURN NEW;
END $$;
REVOKE ALL ON FUNCTION hub.direct_message_kept() FROM PUBLIC;
CREATE TRIGGER direct_message_kept BEFORE UPDATE OR DELETE ON hub.direct_message
  FOR EACH ROW EXECUTE FUNCTION hub.direct_message_kept();
CREATE TRIGGER direct_message_no_truncate BEFORE TRUNCATE ON hub.direct_message
  FOR EACH STATEMENT EXECUTE FUNCTION hub.direct_message_kept();
ALTER TABLE hub.direct_message ENABLE ALWAYS TRIGGER direct_message_kept;
ALTER TABLE hub.direct_message ENABLE ALWAYS TRIGGER direct_message_no_truncate;

REVOKE ALL ON hub.direct_message FROM PUBLIC;
GRANT SELECT, INSERT, UPDATE ON hub.direct_message TO {writer};

DO $kinds$
DECLARE
  admitted text;
BEGIN
  SELECT string_agg(quote_literal(kind), ', ' ORDER BY kind) INTO STRICT admitted FROM (
    SELECT named[1] AS kind
      FROM pg_constraint c, regexp_matches(pg_get_constraintdef(c.oid), '''([a-z_.]+)''::text', 'g') AS named
     WHERE c.conrelid = 'hub.notification'::regclass AND c.conname = 'notification_kind_check'
    UNION
    SELECT 'message.direct'
  ) kinds;
  ALTER TABLE hub.notification DROP CONSTRAINT notification_kind_check;
  EXECUTE 'ALTER TABLE hub.notification ADD CONSTRAINT notification_kind_check CHECK (kind IN (' || admitted
    || ')) NOT VALID';
END
$kinds$;
