-- 20261215011719_empty_six_archives: delete every row of the six archives once (the owner's decision of 2026-12-15) and create them again empty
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
-- Why a migration of its own: production recorded `20261214104832_drop_unneeded_archives` without running it
-- (`agent_hub.db.migrate.RECORDED_ONLY`, #1224) in its release of 2026-12-15, and `20261214151831_restore_archives`
-- changed nothing there, so the six archives kept every row. A migration that is applied once never runs again; this
-- one deletes the rows on every database it reaches.
--
-- For each of the six archives `context_chunk_removed`, `attachment_chunk_removed`, `outbox_receipt_removed`,
-- `metric_sample_removed`, `metric_rollup_removed` and `request_nonce_removed`: DROP TABLE, which removes every row and
-- gives the files of the table, its TOAST table and its indexes back at the commit (no VACUUM FULL; DELETE and TRUNCATE
-- are refused by the append-only guard `hub.refuse_change()`, ENABLE ALWAYS, also for the owner), then CREATE TABLE
-- again, empty, exactly as `20261210092541_removed_archives` made the table: the columns, the identity `removed_seq`,
-- the export index, the append-only triggers (ENABLE ALWAYS), the owner (the role that migrates) and the grants. The
-- column `received_through` of `metric_rollup_removed`, which `20261214164822_narrow_archives` adds, is added again when
-- the table had it; any other column the table has and this migration does not know makes the migration fail before
-- anything changes.
--
-- Not touched: the AFTER DELETE triggers on the live tables and their functions `hub.<table>_removed()` - full copies
-- as `20261214151831_restore_archives` made them, or narrowed by `20261214164822_narrow_archives` (decision B of
-- 2026-12-14), which may run before this migration in the same run or in an earlier one. A plpgsql function names its
-- table only in its text, so DROP TABLE leaves the function and the trigger as they are, and both write into the new
-- table from the next delete on. No delete of a live table runs between the drop and the create: all of this is one
-- transaction of `agent-hub migrate`, and the hub is stopped while it runs. Kept: `context_object_removed` and
-- `attachment_object_removed` (the metadata of removed objects), every live table, the audit, the events and
-- `hub.row_history`.
--
-- Database states: production (the drop recorded, the restore applied, the archives full): their rows go. DEV and STG
-- (the drop ran, the restore applied, the archives filled again since): the rows they took since the restore go too, by
-- the same decision. A fresh database: the archives are empty and stay empty. A failed release rolls all of it back.
--
-- Locks: ACCESS EXCLUSIVE on each archive for the drop and the create; no live table is locked, rewritten or scanned.
-- The rows cannot be brought back except from a copy taken before: the restore point the release takes before a
-- pending migration (ADR-618 section 1).

DO $do$
DECLARE
  expected CONSTANT jsonb := jsonb_build_object(
    'context_chunk_removed', jsonb_build_array('removed_seq', 'removed_at', 'object_id', 'chunk_index', 'ct', 'sha256'),
    'attachment_chunk_removed', jsonb_build_array('removed_seq', 'removed_at', 'object_id', 'chunk_index', 'ct', 'sha256'),
    'outbox_receipt_removed', jsonb_build_array('removed_seq', 'removed_at', 'device_id', 'origin_seq', 'item_kind',
      'item_sha256', 'status', 'error', 'received_at'),
    'metric_sample_removed', jsonb_build_array('removed_seq', 'removed_at', 'entity_kind', 'entity_id', 'ts', 'device_id',
      'cpu_ratio', 'mem_used_bytes', 'mem_limit_bytes', 'disk_used_bytes', 'disk_limit_bytes', 'net_rx_bytes',
      'net_tx_bytes', 'uptime_seconds', 'reachable', 'state', 'free_vm_slots', 'free_mem_bytes', 'received_at',
      'session_id', 'cpus', 'guest_mem_total_bytes', 'guest_mem_available_bytes', 'mem_reserve_bytes', 'swap_total_bytes',
      'mem_psi_some_avg10', 'mem_psi_some_avg60', 'mem_psi_full_avg10', 'mem_psi_full_avg60', 'oom_kills', 'mem_state',
      'mem_alarms', 'cpu_busy_ratio', 'cpu_job_busy_ratio', 'cpu_psi_some_avg10', 'cpu_psi_some_total_usec', 'load1',
      'cpu_probe'),
    'metric_rollup_removed', jsonb_build_array('removed_seq', 'removed_at', 'entity_kind', 'entity_id', 'ts', 'device_id',
      'samples', 'cpu_ratio_avg', 'cpu_ratio_max', 'mem_used_bytes_avg', 'mem_used_bytes_max', 'mem_limit_bytes_avg',
      'mem_limit_bytes_max', 'disk_used_bytes_avg', 'disk_used_bytes_max', 'disk_limit_bytes_avg', 'disk_limit_bytes_max',
      'free_vm_slots_avg', 'free_vm_slots_max', 'free_mem_bytes_avg', 'free_mem_bytes_max', 'net_rx_bytes',
      'net_tx_bytes', 'uptime_seconds', 'reachable', 'state', 'cpu_busy_ratio_avg', 'cpu_busy_ratio_max',
      'cpu_job_busy_ratio_avg', 'cpu_job_busy_ratio_max', 'cpu_psi_some_avg10_avg', 'cpu_psi_some_avg10_max',
      'load1_avg', 'load1_max', 'cpu_psi_some_total_usec', 'guest_mem_total_bytes_avg', 'guest_mem_total_bytes_max',
      'guest_mem_available_bytes_avg', 'guest_mem_available_bytes_max', 'swap_total_bytes_avg', 'swap_total_bytes_max',
      'mem_psi_some_avg10_avg', 'mem_psi_some_avg10_max', 'mem_psi_full_avg10_avg', 'mem_psi_full_avg10_max',
      'mem_psi_some_avg60_avg', 'mem_psi_some_avg60_max', 'mem_psi_full_avg60_avg', 'mem_psi_full_avg60_max',
      'oom_kills', 'received_through'),
    'request_nonce_removed', jsonb_build_array('removed_seq', 'removed_at', 'key_id', 'nonce', 'seen_at', 'owner_kind',
      'owner_id'));
  archive text;
  unknown text;
BEGIN
  FOR archive IN SELECT jsonb_object_keys(expected) LOOP
    SELECT string_agg(a.attname::text, ', ') INTO unknown FROM pg_catalog.pg_attribute a
      WHERE a.attrelid = pg_catalog.to_regclass('hub.' || archive) AND a.attnum > 0 AND NOT a.attisdropped
        AND NOT expected -> archive ? a.attname::text;
    IF unknown IS NOT NULL THEN
      RAISE EXCEPTION 'empty_archives: hub.% has columns this migration does not know: %', archive, unknown;
    END IF;
  END LOOP;
END
$do$;

DROP TABLE IF EXISTS hub.context_chunk_removed;
CREATE TABLE hub.context_chunk_removed (
  removed_seq bigint      GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
  removed_at  timestamptz NOT NULL DEFAULT now(),
  object_id   uuid        NULL,
  chunk_index integer     NULL,
  ct          bytea       NULL,
  sha256      bytea       NULL
);
CREATE INDEX context_chunk_removed_export ON hub.context_chunk_removed (object_id);
CREATE TRIGGER context_chunk_removed_no_change BEFORE UPDATE OR DELETE ON hub.context_chunk_removed
  FOR EACH ROW EXECUTE FUNCTION hub.refuse_change();
CREATE TRIGGER context_chunk_removed_no_truncate BEFORE TRUNCATE ON hub.context_chunk_removed
  FOR EACH STATEMENT EXECUTE FUNCTION hub.refuse_change();
ALTER TABLE hub.context_chunk_removed ENABLE ALWAYS TRIGGER context_chunk_removed_no_change;
ALTER TABLE hub.context_chunk_removed ENABLE ALWAYS TRIGGER context_chunk_removed_no_truncate;
REVOKE ALL ON hub.context_chunk_removed FROM PUBLIC;
GRANT SELECT ON hub.context_chunk_removed TO {writer};

DROP TABLE IF EXISTS hub.attachment_chunk_removed;
CREATE TABLE hub.attachment_chunk_removed (
  removed_seq bigint      GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
  removed_at  timestamptz NOT NULL DEFAULT now(),
  object_id   uuid        NULL,
  chunk_index integer     NULL,
  ct          bytea       NULL,
  sha256      bytea       NULL
);
CREATE INDEX attachment_chunk_removed_export ON hub.attachment_chunk_removed (object_id);
CREATE TRIGGER attachment_chunk_removed_no_change BEFORE UPDATE OR DELETE ON hub.attachment_chunk_removed
  FOR EACH ROW EXECUTE FUNCTION hub.refuse_change();
CREATE TRIGGER attachment_chunk_removed_no_truncate BEFORE TRUNCATE ON hub.attachment_chunk_removed
  FOR EACH STATEMENT EXECUTE FUNCTION hub.refuse_change();
ALTER TABLE hub.attachment_chunk_removed ENABLE ALWAYS TRIGGER attachment_chunk_removed_no_change;
ALTER TABLE hub.attachment_chunk_removed ENABLE ALWAYS TRIGGER attachment_chunk_removed_no_truncate;
REVOKE ALL ON hub.attachment_chunk_removed FROM PUBLIC;
GRANT SELECT ON hub.attachment_chunk_removed TO {writer};

DROP TABLE IF EXISTS hub.outbox_receipt_removed;
CREATE TABLE hub.outbox_receipt_removed (
  removed_seq bigint      GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
  removed_at  timestamptz NOT NULL DEFAULT now(),
  device_id   uuid        NULL,
  origin_seq  bigint      NULL,
  item_kind   text        NULL,
  item_sha256 bytea       NULL,
  status      text        NULL,
  error       text        NULL,
  received_at timestamptz NULL
);
CREATE INDEX outbox_receipt_removed_export ON hub.outbox_receipt_removed (device_id);
CREATE TRIGGER outbox_receipt_removed_no_change BEFORE UPDATE OR DELETE ON hub.outbox_receipt_removed
  FOR EACH ROW EXECUTE FUNCTION hub.refuse_change();
CREATE TRIGGER outbox_receipt_removed_no_truncate BEFORE TRUNCATE ON hub.outbox_receipt_removed
  FOR EACH STATEMENT EXECUTE FUNCTION hub.refuse_change();
ALTER TABLE hub.outbox_receipt_removed ENABLE ALWAYS TRIGGER outbox_receipt_removed_no_change;
ALTER TABLE hub.outbox_receipt_removed ENABLE ALWAYS TRIGGER outbox_receipt_removed_no_truncate;
REVOKE ALL ON hub.outbox_receipt_removed FROM PUBLIC;
GRANT SELECT ON hub.outbox_receipt_removed TO {writer};

DROP TABLE IF EXISTS hub.metric_sample_removed;
CREATE TABLE hub.metric_sample_removed (
  removed_seq               bigint      GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
  removed_at                timestamptz NOT NULL DEFAULT now(),
  entity_kind               text        NULL,
  entity_id                 text        NULL,
  ts                        timestamptz NULL,
  device_id                 uuid        NULL,
  cpu_ratio                 real        NULL,
  mem_used_bytes            bigint      NULL,
  mem_limit_bytes           bigint      NULL,
  disk_used_bytes           bigint      NULL,
  disk_limit_bytes          bigint      NULL,
  net_rx_bytes              bigint      NULL,
  net_tx_bytes              bigint      NULL,
  uptime_seconds            bigint      NULL,
  reachable                 boolean     NULL,
  state                     text        NULL,
  free_vm_slots             integer     NULL,
  free_mem_bytes            bigint      NULL,
  received_at               timestamptz NULL,
  session_id                uuid        NULL,
  cpus                      smallint    NULL,
  guest_mem_total_bytes     bigint      NULL,
  guest_mem_available_bytes bigint      NULL,
  mem_reserve_bytes         bigint      NULL,
  swap_total_bytes          bigint      NULL,
  mem_psi_some_avg10        real        NULL,
  mem_psi_some_avg60        real        NULL,
  mem_psi_full_avg10        real        NULL,
  mem_psi_full_avg60        real        NULL,
  oom_kills                 bigint      NULL,
  mem_state                 text        NULL,
  mem_alarms                text[]      NULL,
  cpu_busy_ratio            real        NULL,
  cpu_job_busy_ratio        real        NULL,
  cpu_psi_some_avg10        real        NULL,
  cpu_psi_some_total_usec   bigint      NULL,
  load1                     real        NULL,
  cpu_probe                 text        NULL
);
CREATE INDEX metric_sample_removed_export ON hub.metric_sample_removed (device_id);
CREATE TRIGGER metric_sample_removed_no_change BEFORE UPDATE OR DELETE ON hub.metric_sample_removed
  FOR EACH ROW EXECUTE FUNCTION hub.refuse_change();
CREATE TRIGGER metric_sample_removed_no_truncate BEFORE TRUNCATE ON hub.metric_sample_removed
  FOR EACH STATEMENT EXECUTE FUNCTION hub.refuse_change();
ALTER TABLE hub.metric_sample_removed ENABLE ALWAYS TRIGGER metric_sample_removed_no_change;
ALTER TABLE hub.metric_sample_removed ENABLE ALWAYS TRIGGER metric_sample_removed_no_truncate;
REVOKE ALL ON hub.metric_sample_removed FROM PUBLIC;
GRANT SELECT ON hub.metric_sample_removed TO {writer};

DO $do$
DECLARE
  had_through boolean := EXISTS (SELECT 1 FROM pg_catalog.pg_attribute a
    WHERE a.attrelid = pg_catalog.to_regclass('hub.metric_rollup_removed') AND a.attname = 'received_through'
      AND NOT a.attisdropped);
BEGIN
DROP TABLE IF EXISTS hub.metric_rollup_removed;
CREATE TABLE hub.metric_rollup_removed (
  removed_seq                   bigint      GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
  removed_at                    timestamptz NOT NULL DEFAULT now(),
  entity_kind                   text        NULL,
  entity_id                     text        NULL,
  ts                            timestamptz NULL,
  device_id                     uuid        NULL,
  samples                       integer     NULL,
  cpu_ratio_avg                 real        NULL,
  cpu_ratio_max                 real        NULL,
  mem_used_bytes_avg            bigint      NULL,
  mem_used_bytes_max            bigint      NULL,
  mem_limit_bytes_avg           bigint      NULL,
  mem_limit_bytes_max           bigint      NULL,
  disk_used_bytes_avg           bigint      NULL,
  disk_used_bytes_max           bigint      NULL,
  disk_limit_bytes_avg          bigint      NULL,
  disk_limit_bytes_max          bigint      NULL,
  free_vm_slots_avg             real        NULL,
  free_vm_slots_max             integer     NULL,
  free_mem_bytes_avg            bigint      NULL,
  free_mem_bytes_max            bigint      NULL,
  net_rx_bytes                  bigint      NULL,
  net_tx_bytes                  bigint      NULL,
  uptime_seconds                bigint      NULL,
  reachable                     boolean     NULL,
  state                         text        NULL,
  cpu_busy_ratio_avg            real        NULL,
  cpu_busy_ratio_max            real        NULL,
  cpu_job_busy_ratio_avg        real        NULL,
  cpu_job_busy_ratio_max        real        NULL,
  cpu_psi_some_avg10_avg        real        NULL,
  cpu_psi_some_avg10_max        real        NULL,
  load1_avg                     real        NULL,
  load1_max                     real        NULL,
  cpu_psi_some_total_usec       bigint      NULL,
  guest_mem_total_bytes_avg     bigint      NULL,
  guest_mem_total_bytes_max     bigint      NULL,
  guest_mem_available_bytes_avg bigint      NULL,
  guest_mem_available_bytes_max bigint      NULL,
  swap_total_bytes_avg          bigint      NULL,
  swap_total_bytes_max          bigint      NULL,
  mem_psi_some_avg10_avg        real        NULL,
  mem_psi_some_avg10_max        real        NULL,
  mem_psi_full_avg10_avg        real        NULL,
  mem_psi_full_avg10_max        real        NULL,
  mem_psi_some_avg60_avg        real        NULL,
  mem_psi_some_avg60_max        real        NULL,
  mem_psi_full_avg60_avg        real        NULL,
  mem_psi_full_avg60_max        real        NULL,
  oom_kills                     bigint      NULL
);
IF had_through THEN
  -- the column of `20261214164822_narrow_archives`, whose copy trigger writes it
  ALTER TABLE hub.metric_rollup_removed ADD COLUMN received_through timestamptz NULL;
END IF;
END
$do$;
CREATE INDEX metric_rollup_removed_export ON hub.metric_rollup_removed (device_id);
CREATE TRIGGER metric_rollup_removed_no_change BEFORE UPDATE OR DELETE ON hub.metric_rollup_removed
  FOR EACH ROW EXECUTE FUNCTION hub.refuse_change();
CREATE TRIGGER metric_rollup_removed_no_truncate BEFORE TRUNCATE ON hub.metric_rollup_removed
  FOR EACH STATEMENT EXECUTE FUNCTION hub.refuse_change();
ALTER TABLE hub.metric_rollup_removed ENABLE ALWAYS TRIGGER metric_rollup_removed_no_change;
ALTER TABLE hub.metric_rollup_removed ENABLE ALWAYS TRIGGER metric_rollup_removed_no_truncate;
REVOKE ALL ON hub.metric_rollup_removed FROM PUBLIC;
GRANT SELECT ON hub.metric_rollup_removed TO {writer};

DROP TABLE IF EXISTS hub.request_nonce_removed;
CREATE TABLE hub.request_nonce_removed (
  removed_seq bigint      GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
  removed_at  timestamptz NOT NULL DEFAULT now(),
  key_id      text        NULL,
  nonce       text        NULL,
  seen_at     timestamptz NULL,
  owner_kind  text        NULL,
  owner_id    uuid        NULL
);
CREATE INDEX request_nonce_removed_export ON hub.request_nonce_removed (owner_kind, owner_id);
CREATE TRIGGER request_nonce_removed_no_change BEFORE UPDATE OR DELETE ON hub.request_nonce_removed
  FOR EACH ROW EXECUTE FUNCTION hub.refuse_change();
CREATE TRIGGER request_nonce_removed_no_truncate BEFORE TRUNCATE ON hub.request_nonce_removed
  FOR EACH STATEMENT EXECUTE FUNCTION hub.refuse_change();
ALTER TABLE hub.request_nonce_removed ENABLE ALWAYS TRIGGER request_nonce_removed_no_change;
ALTER TABLE hub.request_nonce_removed ENABLE ALWAYS TRIGGER request_nonce_removed_no_truncate;
REVOKE ALL ON hub.request_nonce_removed FROM PUBLIC;
GRANT SELECT ON hub.request_nonce_removed TO {writer};
