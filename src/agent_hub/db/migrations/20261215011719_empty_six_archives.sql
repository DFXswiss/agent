-- 20261215011719_empty_six_archives: empty each of the six archives that holds rows, once (the owner's decision of 2026-12-15)
-- requires: 20261210092541_removed_archives
-- requires: 20261214104832_drop_unneeded_archives
-- requires: 20261214151831_restore_archives
--
-- The owner's decision of 2026-12-15, verbatim: „löschen“ (ADR-111 addendum 2026-12-15, KONZEPT E-66 amendment of
-- 2026-12-15). The owner took it after being shown, measured on production, that no page and no API of the hub reads
-- these rows; the only reader is the org export. It is a deviation from the rule that the hub never deletes such data
-- (CONTRIBUTING.md, REVIEW.md), declared in the pull request that adds this migration, for exactly these six archives,
-- once, by this migration.
--
-- Production recorded `20261214104832_drop_unneeded_archives` without running it (`RECORDED_ONLY`, #1224), so its
-- six archives kept every row. This migration empties each of the six archives `context_chunk_removed`,
-- `attachment_chunk_removed`, `outbox_receipt_removed`, `metric_sample_removed`, `metric_rollup_removed` and
-- `request_nonce_removed` that holds a row (`EXISTS`, which reads one row, not the table), and leaves an empty one
-- untouched. On DEV and STG an archive that has collected rows since its restore is emptied as well; an empty one is
-- not touched; a fresh database changes nothing.
--
-- How: TRUNCATE by the owner role. TRUNCATE keeps the table with its whole catalog - columns, identity, export index,
-- triggers, owner, grants - and gives it new, empty files: the files of the heap, the TOAST table and every index go
-- back to the file system at the commit, without VACUUM FULL. The append-only guard refuses TRUNCATE (trigger
-- `<archive>_no_truncate`, `hub.refuse_change()`, ENABLE ALWAYS), so for an archive with rows exactly that trigger is
-- disabled, the table truncated and the trigger enabled always again, in this one transaction; the last step checks
-- that every append-only trigger of the six archives is enabled always and fails the migration otherwise. A drop and
-- create would have to rebuild that whole catalog by hand; TRUNCATE leaves it as it is, the smaller risk.
--
-- Not touched: the copy triggers on the live tables and their functions `hub.<table>_removed()` - full copies, or
-- narrowed by `20261214164822_narrow_archives` (#1215, an earlier ID applied before or in the same run) - and
-- `context_object_removed`, `attachment_object_removed`, every live table, the audit, the events, `hub.row_history`.
-- Locks: ACCESS EXCLUSIVE on an archive with rows, inside the transaction of `agent-hub migrate` while the hub is
-- stopped, within the runner's `lock_timeout`. The rows cannot be brought back except from a copy taken before, such as
-- the restore point the release takes before a pending migration (ADR-618 section 1).

DO $do$
DECLARE
  archive text;
  present regclass;
  has_rows boolean;
BEGIN
  FOREACH archive IN ARRAY ARRAY['context_chunk_removed', 'attachment_chunk_removed', 'outbox_receipt_removed',
      'metric_sample_removed', 'metric_rollup_removed', 'request_nonce_removed'] LOOP
    present := pg_catalog.to_regclass('hub.' || archive);
    CONTINUE WHEN present IS NULL;
    EXECUTE pg_catalog.format('SELECT EXISTS (SELECT 1 FROM %s)', present) INTO has_rows;
    CONTINUE WHEN NOT has_rows;
    EXECUTE pg_catalog.format('ALTER TABLE %s DISABLE TRIGGER %I', present, archive || '_no_truncate');
    EXECUTE pg_catalog.format('TRUNCATE %s', present);
    EXECUTE pg_catalog.format('ALTER TABLE %s ENABLE ALWAYS TRIGGER %I', present, archive || '_no_truncate');
  END LOOP;
  IF EXISTS (SELECT 1 FROM pg_catalog.pg_trigger t JOIN pg_catalog.pg_class c ON c.oid = t.tgrelid
      JOIN pg_catalog.pg_namespace n ON n.oid = c.relnamespace
      WHERE n.nspname = 'hub' AND (t.tgname LIKE '%\_removed\_no\_change' OR t.tgname LIKE '%\_removed\_no\_truncate')
        AND t.tgenabled <> 'A') THEN
    RAISE EXCEPTION 'empty_six_archives: an append-only trigger of an archive is not enabled always';
  END IF;
END
$do$;
