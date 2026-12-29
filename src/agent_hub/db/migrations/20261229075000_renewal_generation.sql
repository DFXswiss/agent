-- 20261229075000_renewal_generation: a handed-over renewal names its login, and the kind of its record is kept (ADR-538)
-- requires: 20261211140635_renewal_handover
-- requires: 20261210092540_row_history
--
-- ADR-538 section 7 step P2, 02-data-model.md section 2.7, 04-crypto.md section 4.15c. A subscription record that is
-- deleted and created again under its ID reaches its old versions again. The rows of `hub.renewal_handover` were
-- unique per sender, record, replaced version, executor and certification, so the renewal of the new login found the
-- row of the former one, was not stored and got the former one's confirmation.
--
-- - `generation`: the digest of the signature of the record the renewal replaces, 64 lower-case hex digits, and
--   `generation_sig`, the sender's signature over it. Both NULL for a hand-over of a runner that names none, so for
--   every row from before this migration: which login it was of is not known, and nothing is made up.
-- - The rows are unique per generation as well; two rows without one count as the same (`NULLS NOT DISTINCT`), as
--   before. The new key holds the old one, so every row there is fits it.
-- - `kind`: the kind of the record when it was handed over. The hub read it from the present credential, which is gone
--   after a deletion and may be of the other kind once the ID is used again.
--
-- The kind of the rows there are. A hand-over is stored only while its record exists, so its kind is the one of the
-- record that existed at `created_at`: the present credential when that is not newer than the row, else the first
-- record of the ID that was removed after it (rule E-66 keeps the kind of every removed record in `hub.row_history`).
-- The second kind is handed over since pull request 4253, so not every row is of the first one. A row neither names
-- stays NULL, and so does one before which a record of the same ID and another kind was removed, because it may be
-- the renewal of that one. The hub lists such a row only to an executor that takes every kind.
--
-- No row is deleted (E-66). The previous hub code names the old key in its `ON CONFLICT`, which no index matches any
-- more: until the new code runs, and after a rollback, it answers a hand-over with an error, stores nothing, and the
-- sender keeps its row and asks again with its next tick. It lists and confirms the rows there are as before.

ALTER TABLE hub.renewal_handover
  ADD COLUMN kind text NULL CHECK (kind <> ''),
  ADD COLUMN generation text NULL CHECK (generation ~ '^[0-9a-f]{64}$'),
  ADD COLUMN generation_sig bytea NULL CHECK (octet_length(generation_sig) = 64),
  ADD CONSTRAINT renewal_handover_generation CHECK ((generation IS NULL) = (generation_sig IS NULL));

UPDATE hub.renewal_handover h SET kind = COALESCE(
  (SELECT c.kind FROM hub.credential c WHERE c.id = h.subscription_id AND c.created_at <= h.created_at),
  (SELECT r.old_values ->> 'kind' FROM hub.row_history r
    WHERE r.table_name = 'credential' AND r.op = 'delete' AND r.row_key ->> 'id' = h.subscription_id::text
      AND r.changed_at >= h.created_at
    ORDER BY r.changed_at LIMIT 1));

UPDATE hub.renewal_handover h SET kind = NULL
 WHERE EXISTS (SELECT 1 FROM hub.row_history r
   WHERE r.table_name = 'credential' AND r.op = 'delete' AND r.row_key ->> 'id' = h.subscription_id::text
     AND r.changed_at < h.created_at AND r.old_values ->> 'kind' <> h.kind);

DO $$
DECLARE
  former text;
BEGIN
  SELECT conname INTO STRICT former FROM pg_constraint
   WHERE conrelid = 'hub.renewal_handover'::regclass AND contype = 'u';
  EXECUTE format('ALTER TABLE hub.renewal_handover DROP CONSTRAINT %I', former);
END $$;

ALTER TABLE hub.renewal_handover ADD CONSTRAINT renewal_handover_once
  UNIQUE NULLS NOT DISTINCT (device_id, subscription_id, base_version, generation, executor_id, executor_seq);
