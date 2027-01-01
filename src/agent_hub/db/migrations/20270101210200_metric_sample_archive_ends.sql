-- 20270101210200_metric_sample_archive_ends: a raw sample the monitoring removes is no longer copied, and the archive of these copies is emptied once (ADR-3022)
-- requires: 20261219200000_disk_series
-- requires: 20261214164822_narrow_archives
--
-- `hub.metric_sample_removed` takes a copy of every raw sample the rollup pass removes without having summed it up: a
-- work VM that did not run, or a sample that came after its bucket was final. No page and no API reads them, only the
-- export of an organization. Like the receipts and nonces (`20261214164822_narrow_archives`) the samples get no copy any
-- more: the copy trigger and its function go. The raw samples stay 7 hours, the 5-minute and two-hour rollups as they
-- are.
--
-- The archive stays as a table with its columns, grants and append-only guard, so an export and a restore of before
-- still fit, and it is emptied as `20261215011719_empty_six_archives` emptied it: TRUNCATE by the owner role, which
-- gives the space back to the file system at the commit, with exactly the trigger `metric_sample_removed_no_truncate`
-- disabled in this transaction. An empty archive is not touched. The rows come back only from a copy taken before, such
-- as the restore point of the release.

DROP TRIGGER IF EXISTS metric_sample_removed ON hub.metric_sample;
DROP FUNCTION IF EXISTS hub.metric_sample_removed();

DO $do$
BEGIN
  IF EXISTS (SELECT 1 FROM hub.metric_sample_removed) THEN
    ALTER TABLE hub.metric_sample_removed DISABLE TRIGGER metric_sample_removed_no_truncate;
    TRUNCATE hub.metric_sample_removed;
    ALTER TABLE hub.metric_sample_removed ENABLE ALWAYS TRIGGER metric_sample_removed_no_truncate;
  END IF;
  IF EXISTS (SELECT 1 FROM pg_catalog.pg_trigger t WHERE t.tgrelid = 'hub.metric_sample_removed'::regclass
      AND NOT t.tgisinternal AND t.tgenabled <> 'A') THEN
    RAISE EXCEPTION 'metric_sample_archive_ends: an append-only trigger of the archive is not enabled always';
  END IF;
END
$do$;
