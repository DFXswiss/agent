-- 20261214104832_drop_unneeded_archives: drop the six archives of rows nothing reads and nothing needs (owner's decision of 2026-12-14, KONZEPT E-66 amendment)
-- requires: 20261210092541_removed_archives
--
-- The owner's decision of 2026-12-14, verbatim: „es zu wenig Speicherplatz auf der Festplatte hat, dann ist das nur der
-- Fall, weil Dinge gespeichert wurden, die nicht gespeichert gehören. diese Dinge löschen.“ (ADR-111 addendum
-- 2026-12-14). The archives of `20261210092541_removed_archives` for the chunks of checkpoints, logs and attachments,
-- the outbox receipts, the raw samples, the rollups and the request nonces hold rows no API and no reader reads (the
-- replay check, the resend check, the charts and the restore of a checkpoint read only the live tables); only the org
-- export copied them. Each is dropped here with the AFTER DELETE trigger that filled it and its trigger function, so the
-- retention jobs of these tables delete again (`agent_hub.storage.history.EXEMPT`, class `deleted`).
--
-- Kept: `context_object_removed` and `attachment_object_removed` (the metadata of what existed, no content, small), the
-- owner columns of `hub.request_nonce` with their trigger (the export of the live nonces selects by them), and every
-- row of every live table, of `hub.audit`, the platform log, `hub.event` and `hub.row_history`.
--
-- Locks: DROP TRIGGER takes a SHARE ROW EXCLUSIVE lock on the live table for the moment of the catalog change, DROP
-- TABLE the archive's ACCESS EXCLUSIVE lock; no live table is rewritten or scanned, and the files of the dropped tables
-- go back to the file system at the commit (no VACUUM FULL). The previous hub code runs on this schema unchanged: its
-- deletes no longer copy, and its export refuses to run against it (its rules name the dropped tables) until the new
-- code runs, as with every changed table.

DROP TRIGGER context_chunk_removed ON hub.context_chunk;
DROP TABLE hub.context_chunk_removed;
DROP FUNCTION hub.context_chunk_removed();

DROP TRIGGER attachment_chunk_removed ON hub.attachment_chunk;
DROP TABLE hub.attachment_chunk_removed;
DROP FUNCTION hub.attachment_chunk_removed();

DROP TRIGGER outbox_receipt_removed ON hub.outbox_receipt;
DROP TABLE hub.outbox_receipt_removed;
DROP FUNCTION hub.outbox_receipt_removed();

DROP TRIGGER metric_sample_removed ON hub.metric_sample;
DROP TABLE hub.metric_sample_removed;
DROP FUNCTION hub.metric_sample_removed();

DROP TRIGGER metric_rollup_removed ON hub.metric_rollup;
DROP TABLE hub.metric_rollup_removed;
DROP FUNCTION hub.metric_rollup_removed();

DROP TRIGGER request_nonce_removed ON hub.request_nonce;
DROP TABLE hub.request_nonce_removed;
DROP FUNCTION hub.request_nonce_removed();
