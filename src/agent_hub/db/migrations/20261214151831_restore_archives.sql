-- 20261214151831_restore_archives: create again the six archives of 20261210092541_removed_archives wherever they are missing; a no-op where they exist (ADR-111 addendum 2026-12-14)
-- requires: 20261214104832_drop_unneeded_archives
-- requires: 20261210092541_removed_archives
--
-- The owner decided on 2026-12-14 (decision B, a narrower cleanup instead of the full drop of #1133), verbatim: „der
-- hub speichert alles was der hub bekommt, nicht was local passiert“, „diese Dinge löschen“.
-- `20261214104832_drop_unneeded_archives` stays as merged (a migration on develop never changes): it drops the archives
-- of the chunks of checkpoints, logs and attachments, the outbox receipts, the raw samples, the rollups and the request
-- nonces with their AFTER DELETE triggers and trigger functions wherever it runs - DEV and STG ran it, and production
-- runs it with the release that carries #1133 unless the operator step of the runbook hub-storage (section 8) marks it
-- applied there beforehand. This migration creates each archive again exactly as `20261210092541_removed_archives` did:
-- the same columns, the export index, the trigger function (SECURITY DEFINER, fixed search_path), the AFTER DELETE
-- trigger on the live table, the append-only triggers (`hub.refuse_change()`, ENABLE ALWAYS) and the grants.
--
-- Idempotent: where the archives exist with their rows (production after the operator step), no table is created or
-- rewritten and every row stays (CREATE TABLE IF NOT EXISTS, CREATE INDEX IF NOT EXISTS, CREATE OR REPLACE FUNCTION,
-- DROP TRIGGER IF EXISTS before each CREATE TRIGGER, REVOKE and GRANT again). Where the drop ran, the archives start
-- empty and fill again from the next delete; the rows the drop removed are lost.

CREATE TABLE IF NOT EXISTS hub.context_chunk_removed (
  removed_seq bigint      GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
  removed_at  timestamptz NOT NULL DEFAULT now(),
  object_id   uuid        NULL,
  chunk_index integer     NULL,
  ct          bytea       NULL,
  sha256      bytea       NULL
);
CREATE INDEX IF NOT EXISTS context_chunk_removed_export ON hub.context_chunk_removed (object_id);
CREATE OR REPLACE FUNCTION hub.context_chunk_removed() RETURNS trigger
  LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, pg_temp AS $$
BEGIN
  INSERT INTO hub.context_chunk_removed (object_id, chunk_index, ct, sha256)
    VALUES (OLD.object_id, OLD.chunk_index, OLD.ct, OLD.sha256);
  RETURN NULL;
END
$$;
REVOKE ALL ON FUNCTION hub.context_chunk_removed() FROM PUBLIC;
DROP TRIGGER IF EXISTS context_chunk_removed ON hub.context_chunk;
CREATE TRIGGER context_chunk_removed AFTER DELETE ON hub.context_chunk
  FOR EACH ROW EXECUTE FUNCTION hub.context_chunk_removed();
DROP TRIGGER IF EXISTS context_chunk_removed_no_change ON hub.context_chunk_removed;
CREATE TRIGGER context_chunk_removed_no_change BEFORE UPDATE OR DELETE ON hub.context_chunk_removed
  FOR EACH ROW EXECUTE FUNCTION hub.refuse_change();
DROP TRIGGER IF EXISTS context_chunk_removed_no_truncate ON hub.context_chunk_removed;
CREATE TRIGGER context_chunk_removed_no_truncate BEFORE TRUNCATE ON hub.context_chunk_removed
  FOR EACH STATEMENT EXECUTE FUNCTION hub.refuse_change();
ALTER TABLE hub.context_chunk_removed ENABLE ALWAYS TRIGGER context_chunk_removed_no_change;
ALTER TABLE hub.context_chunk_removed ENABLE ALWAYS TRIGGER context_chunk_removed_no_truncate;
REVOKE ALL ON hub.context_chunk_removed FROM PUBLIC;
GRANT SELECT ON hub.context_chunk_removed TO {writer};

CREATE TABLE IF NOT EXISTS hub.attachment_chunk_removed (
  removed_seq bigint      GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
  removed_at  timestamptz NOT NULL DEFAULT now(),
  object_id   uuid        NULL,
  chunk_index integer     NULL,
  ct          bytea       NULL,
  sha256      bytea       NULL
);
CREATE INDEX IF NOT EXISTS attachment_chunk_removed_export ON hub.attachment_chunk_removed (object_id);
CREATE OR REPLACE FUNCTION hub.attachment_chunk_removed() RETURNS trigger
  LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, pg_temp AS $$
BEGIN
  INSERT INTO hub.attachment_chunk_removed (object_id, chunk_index, ct, sha256)
    VALUES (OLD.object_id, OLD.chunk_index, OLD.ct, OLD.sha256);
  RETURN NULL;
END
$$;
REVOKE ALL ON FUNCTION hub.attachment_chunk_removed() FROM PUBLIC;
DROP TRIGGER IF EXISTS attachment_chunk_removed ON hub.attachment_chunk;
CREATE TRIGGER attachment_chunk_removed AFTER DELETE ON hub.attachment_chunk
  FOR EACH ROW EXECUTE FUNCTION hub.attachment_chunk_removed();
DROP TRIGGER IF EXISTS attachment_chunk_removed_no_change ON hub.attachment_chunk_removed;
CREATE TRIGGER attachment_chunk_removed_no_change BEFORE UPDATE OR DELETE ON hub.attachment_chunk_removed
  FOR EACH ROW EXECUTE FUNCTION hub.refuse_change();
DROP TRIGGER IF EXISTS attachment_chunk_removed_no_truncate ON hub.attachment_chunk_removed;
CREATE TRIGGER attachment_chunk_removed_no_truncate BEFORE TRUNCATE ON hub.attachment_chunk_removed
  FOR EACH STATEMENT EXECUTE FUNCTION hub.refuse_change();
ALTER TABLE hub.attachment_chunk_removed ENABLE ALWAYS TRIGGER attachment_chunk_removed_no_change;
ALTER TABLE hub.attachment_chunk_removed ENABLE ALWAYS TRIGGER attachment_chunk_removed_no_truncate;
REVOKE ALL ON hub.attachment_chunk_removed FROM PUBLIC;
GRANT SELECT ON hub.attachment_chunk_removed TO {writer};

CREATE TABLE IF NOT EXISTS hub.outbox_receipt_removed (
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
CREATE INDEX IF NOT EXISTS outbox_receipt_removed_export ON hub.outbox_receipt_removed (device_id);
CREATE OR REPLACE FUNCTION hub.outbox_receipt_removed() RETURNS trigger
  LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, pg_temp AS $$
BEGIN
  INSERT INTO hub.outbox_receipt_removed (device_id, origin_seq, item_kind, item_sha256, status, error, received_at)
    VALUES (OLD.device_id, OLD.origin_seq, OLD.item_kind, OLD.item_sha256, OLD.status, OLD.error, OLD.received_at);
  RETURN NULL;
END
$$;
REVOKE ALL ON FUNCTION hub.outbox_receipt_removed() FROM PUBLIC;
DROP TRIGGER IF EXISTS outbox_receipt_removed ON hub.outbox_receipt;
CREATE TRIGGER outbox_receipt_removed AFTER DELETE ON hub.outbox_receipt
  FOR EACH ROW EXECUTE FUNCTION hub.outbox_receipt_removed();
DROP TRIGGER IF EXISTS outbox_receipt_removed_no_change ON hub.outbox_receipt_removed;
CREATE TRIGGER outbox_receipt_removed_no_change BEFORE UPDATE OR DELETE ON hub.outbox_receipt_removed
  FOR EACH ROW EXECUTE FUNCTION hub.refuse_change();
DROP TRIGGER IF EXISTS outbox_receipt_removed_no_truncate ON hub.outbox_receipt_removed;
CREATE TRIGGER outbox_receipt_removed_no_truncate BEFORE TRUNCATE ON hub.outbox_receipt_removed
  FOR EACH STATEMENT EXECUTE FUNCTION hub.refuse_change();
ALTER TABLE hub.outbox_receipt_removed ENABLE ALWAYS TRIGGER outbox_receipt_removed_no_change;
ALTER TABLE hub.outbox_receipt_removed ENABLE ALWAYS TRIGGER outbox_receipt_removed_no_truncate;
REVOKE ALL ON hub.outbox_receipt_removed FROM PUBLIC;
GRANT SELECT ON hub.outbox_receipt_removed TO {writer};

CREATE TABLE IF NOT EXISTS hub.metric_sample_removed (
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
CREATE INDEX IF NOT EXISTS metric_sample_removed_export ON hub.metric_sample_removed (device_id);
CREATE OR REPLACE FUNCTION hub.metric_sample_removed() RETURNS trigger
  LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, pg_temp AS $$
BEGIN
  INSERT INTO hub.metric_sample_removed (entity_kind, entity_id, ts, device_id, cpu_ratio, mem_used_bytes, mem_limit_bytes, disk_used_bytes, disk_limit_bytes, net_rx_bytes, net_tx_bytes, uptime_seconds, reachable, state, free_vm_slots, free_mem_bytes, received_at, session_id, cpus, guest_mem_total_bytes, guest_mem_available_bytes, mem_reserve_bytes, swap_total_bytes, mem_psi_some_avg10, mem_psi_some_avg60, mem_psi_full_avg10, mem_psi_full_avg60, oom_kills, mem_state, mem_alarms, cpu_busy_ratio, cpu_job_busy_ratio, cpu_psi_some_avg10, cpu_psi_some_total_usec, load1, cpu_probe)
    VALUES (OLD.entity_kind, OLD.entity_id, OLD.ts, OLD.device_id, OLD.cpu_ratio, OLD.mem_used_bytes, OLD.mem_limit_bytes, OLD.disk_used_bytes, OLD.disk_limit_bytes, OLD.net_rx_bytes, OLD.net_tx_bytes, OLD.uptime_seconds, OLD.reachable, OLD.state, OLD.free_vm_slots, OLD.free_mem_bytes, OLD.received_at, OLD.session_id, OLD.cpus, OLD.guest_mem_total_bytes, OLD.guest_mem_available_bytes, OLD.mem_reserve_bytes, OLD.swap_total_bytes, OLD.mem_psi_some_avg10, OLD.mem_psi_some_avg60, OLD.mem_psi_full_avg10, OLD.mem_psi_full_avg60, OLD.oom_kills, OLD.mem_state, OLD.mem_alarms, OLD.cpu_busy_ratio, OLD.cpu_job_busy_ratio, OLD.cpu_psi_some_avg10, OLD.cpu_psi_some_total_usec, OLD.load1, OLD.cpu_probe);
  RETURN NULL;
END
$$;
REVOKE ALL ON FUNCTION hub.metric_sample_removed() FROM PUBLIC;
DROP TRIGGER IF EXISTS metric_sample_removed ON hub.metric_sample;
CREATE TRIGGER metric_sample_removed AFTER DELETE ON hub.metric_sample
  FOR EACH ROW EXECUTE FUNCTION hub.metric_sample_removed();
DROP TRIGGER IF EXISTS metric_sample_removed_no_change ON hub.metric_sample_removed;
CREATE TRIGGER metric_sample_removed_no_change BEFORE UPDATE OR DELETE ON hub.metric_sample_removed
  FOR EACH ROW EXECUTE FUNCTION hub.refuse_change();
DROP TRIGGER IF EXISTS metric_sample_removed_no_truncate ON hub.metric_sample_removed;
CREATE TRIGGER metric_sample_removed_no_truncate BEFORE TRUNCATE ON hub.metric_sample_removed
  FOR EACH STATEMENT EXECUTE FUNCTION hub.refuse_change();
ALTER TABLE hub.metric_sample_removed ENABLE ALWAYS TRIGGER metric_sample_removed_no_change;
ALTER TABLE hub.metric_sample_removed ENABLE ALWAYS TRIGGER metric_sample_removed_no_truncate;
REVOKE ALL ON hub.metric_sample_removed FROM PUBLIC;
GRANT SELECT ON hub.metric_sample_removed TO {writer};

CREATE TABLE IF NOT EXISTS hub.metric_rollup_removed (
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
CREATE INDEX IF NOT EXISTS metric_rollup_removed_export ON hub.metric_rollup_removed (device_id);
CREATE OR REPLACE FUNCTION hub.metric_rollup_removed() RETURNS trigger
  LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, pg_temp AS $$
BEGIN
  INSERT INTO hub.metric_rollup_removed (entity_kind, entity_id, ts, device_id, samples, cpu_ratio_avg, cpu_ratio_max, mem_used_bytes_avg, mem_used_bytes_max, mem_limit_bytes_avg, mem_limit_bytes_max, disk_used_bytes_avg, disk_used_bytes_max, disk_limit_bytes_avg, disk_limit_bytes_max, free_vm_slots_avg, free_vm_slots_max, free_mem_bytes_avg, free_mem_bytes_max, net_rx_bytes, net_tx_bytes, uptime_seconds, reachable, state, cpu_busy_ratio_avg, cpu_busy_ratio_max, cpu_job_busy_ratio_avg, cpu_job_busy_ratio_max, cpu_psi_some_avg10_avg, cpu_psi_some_avg10_max, load1_avg, load1_max, cpu_psi_some_total_usec, guest_mem_total_bytes_avg, guest_mem_total_bytes_max, guest_mem_available_bytes_avg, guest_mem_available_bytes_max, swap_total_bytes_avg, swap_total_bytes_max, mem_psi_some_avg10_avg, mem_psi_some_avg10_max, mem_psi_full_avg10_avg, mem_psi_full_avg10_max, mem_psi_some_avg60_avg, mem_psi_some_avg60_max, mem_psi_full_avg60_avg, mem_psi_full_avg60_max, oom_kills)
    VALUES (OLD.entity_kind, OLD.entity_id, OLD.ts, OLD.device_id, OLD.samples, OLD.cpu_ratio_avg, OLD.cpu_ratio_max, OLD.mem_used_bytes_avg, OLD.mem_used_bytes_max, OLD.mem_limit_bytes_avg, OLD.mem_limit_bytes_max, OLD.disk_used_bytes_avg, OLD.disk_used_bytes_max, OLD.disk_limit_bytes_avg, OLD.disk_limit_bytes_max, OLD.free_vm_slots_avg, OLD.free_vm_slots_max, OLD.free_mem_bytes_avg, OLD.free_mem_bytes_max, OLD.net_rx_bytes, OLD.net_tx_bytes, OLD.uptime_seconds, OLD.reachable, OLD.state, OLD.cpu_busy_ratio_avg, OLD.cpu_busy_ratio_max, OLD.cpu_job_busy_ratio_avg, OLD.cpu_job_busy_ratio_max, OLD.cpu_psi_some_avg10_avg, OLD.cpu_psi_some_avg10_max, OLD.load1_avg, OLD.load1_max, OLD.cpu_psi_some_total_usec, OLD.guest_mem_total_bytes_avg, OLD.guest_mem_total_bytes_max, OLD.guest_mem_available_bytes_avg, OLD.guest_mem_available_bytes_max, OLD.swap_total_bytes_avg, OLD.swap_total_bytes_max, OLD.mem_psi_some_avg10_avg, OLD.mem_psi_some_avg10_max, OLD.mem_psi_full_avg10_avg, OLD.mem_psi_full_avg10_max, OLD.mem_psi_some_avg60_avg, OLD.mem_psi_some_avg60_max, OLD.mem_psi_full_avg60_avg, OLD.mem_psi_full_avg60_max, OLD.oom_kills);
  RETURN NULL;
END
$$;
REVOKE ALL ON FUNCTION hub.metric_rollup_removed() FROM PUBLIC;
DROP TRIGGER IF EXISTS metric_rollup_removed ON hub.metric_rollup;
CREATE TRIGGER metric_rollup_removed AFTER DELETE ON hub.metric_rollup
  FOR EACH ROW EXECUTE FUNCTION hub.metric_rollup_removed();
DROP TRIGGER IF EXISTS metric_rollup_removed_no_change ON hub.metric_rollup_removed;
CREATE TRIGGER metric_rollup_removed_no_change BEFORE UPDATE OR DELETE ON hub.metric_rollup_removed
  FOR EACH ROW EXECUTE FUNCTION hub.refuse_change();
DROP TRIGGER IF EXISTS metric_rollup_removed_no_truncate ON hub.metric_rollup_removed;
CREATE TRIGGER metric_rollup_removed_no_truncate BEFORE TRUNCATE ON hub.metric_rollup_removed
  FOR EACH STATEMENT EXECUTE FUNCTION hub.refuse_change();
ALTER TABLE hub.metric_rollup_removed ENABLE ALWAYS TRIGGER metric_rollup_removed_no_change;
ALTER TABLE hub.metric_rollup_removed ENABLE ALWAYS TRIGGER metric_rollup_removed_no_truncate;
REVOKE ALL ON hub.metric_rollup_removed FROM PUBLIC;
GRANT SELECT ON hub.metric_rollup_removed TO {writer};

CREATE TABLE IF NOT EXISTS hub.request_nonce_removed (
  removed_seq bigint      GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
  removed_at  timestamptz NOT NULL DEFAULT now(),
  key_id      text        NULL,
  nonce       text        NULL,
  seen_at     timestamptz NULL,
  owner_kind  text        NULL,
  owner_id    uuid        NULL
);
CREATE INDEX IF NOT EXISTS request_nonce_removed_export ON hub.request_nonce_removed (owner_kind, owner_id);
CREATE OR REPLACE FUNCTION hub.request_nonce_removed() RETURNS trigger
  LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, pg_temp AS $$
BEGIN
  INSERT INTO hub.request_nonce_removed (key_id, nonce, seen_at, owner_kind, owner_id)
    VALUES (OLD.key_id, OLD.nonce, OLD.seen_at, OLD.owner_kind, OLD.owner_id);
  RETURN NULL;
END
$$;
REVOKE ALL ON FUNCTION hub.request_nonce_removed() FROM PUBLIC;
DROP TRIGGER IF EXISTS request_nonce_removed ON hub.request_nonce;
CREATE TRIGGER request_nonce_removed AFTER DELETE ON hub.request_nonce
  FOR EACH ROW EXECUTE FUNCTION hub.request_nonce_removed();
DROP TRIGGER IF EXISTS request_nonce_removed_no_change ON hub.request_nonce_removed;
CREATE TRIGGER request_nonce_removed_no_change BEFORE UPDATE OR DELETE ON hub.request_nonce_removed
  FOR EACH ROW EXECUTE FUNCTION hub.refuse_change();
DROP TRIGGER IF EXISTS request_nonce_removed_no_truncate ON hub.request_nonce_removed;
CREATE TRIGGER request_nonce_removed_no_truncate BEFORE TRUNCATE ON hub.request_nonce_removed
  FOR EACH STATEMENT EXECUTE FUNCTION hub.refuse_change();
ALTER TABLE hub.request_nonce_removed ENABLE ALWAYS TRIGGER request_nonce_removed_no_change;
ALTER TABLE hub.request_nonce_removed ENABLE ALWAYS TRIGGER request_nonce_removed_no_truncate;
REVOKE ALL ON hub.request_nonce_removed FROM PUBLIC;
GRANT SELECT ON hub.request_nonce_removed TO {writer};
