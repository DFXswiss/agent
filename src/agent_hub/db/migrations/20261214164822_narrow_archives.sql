-- 20261214164822_narrow_archives: archive only what the hub must keep: the last checkpoint of a session and unrolled samples, no receipts, no nonces
-- requires: 20261210092541_removed_archives
-- requires: 20261214104832_drop_unneeded_archives
-- requires: 20261214151831_restore_archives
--
-- The owner's decision B of 2026-12-14, verbatim: „der hub speichert alles was der hub bekommt, nicht was local
-- passiert“, „diese Dinge löschen“, „wir müssen aufhören dumme sachen zu speichern, dann reicht die platte locker“
-- (KONZEPT E-66, amendment B of 2026-12-14; ADR-111 addendum B 2026-12-14). Not needed: checkpoint chunks superseded
-- within the same session, outbox receipts (`dfx_key_state` included), request nonces, metric samples that have a
-- rollup. Kept: the last checkpoint of each session, attachments, rollups, metric samples without a rollup.
--
-- From now on the AFTER DELETE triggers of `20261210092541_removed_archives` copy, wherever their archive exists:
--
-- - `context_chunk` -> `context_chunk_removed`: a chunk unless its object is a complete context checkpoint of a session
--   that a newer complete context checkpoint of the same session supersedes, live or archived (object IDs are UUIDv7
--   of the session's device, ADR-072). The predicate is that of the class `checkpoint-superseded` of
--   `agent-hub storage-cleanup` (`agent_hub.storage.classes.SUPERSEDED`, #1127), inverted. The trigger becomes a
--   deferred constraint trigger: the predicate needs the object in `context_object_removed`, so the decision waits
--   for the commit, when every delete of the transaction is done, whatever the order of the deletes (a chunk deleted
--   before its object) and of the AFTER triggers of a cascade.
-- - `metric_sample` -> `metric_sample_removed`: a sample unless the rollup of its 5-minute bucket took it in: it counts
--   for a rollup (`agent_hub.monitoring.rollup.RAN`), it arrived within 6 h of the bucket's start (the rollup pass
--   recomputes a bucket only while it starts within the raw retention of 7 h) and a live rollup of the bucket exists -
--   the predicate of the class `sample-archive` (#1127, `classes.folded`) on the live rollups, inverted. A work VM
--   sample that did not run, a late sample and a sample of a bucket without a rollup are copied; #1127's class
--   `sample-unrolled-expired` keeps them 90 days. A rollup of the sample's bucket can be archived already only when the
--   sample stayed live for more than 90 days; such a sample is copied, and the class `sample-archive` takes it.
-- - `outbox_receipt`, `request_nonce`: nothing; the trigger and its function are dropped, the archive and its rows stay
--   (the classes `receipt-archive` and `nonce-archive` of #1127 remove the rows).
-- - `attachment_object`, `attachment_chunk`, `context_object`, `metric_rollup`: unchanged.
--
-- No stored row is deleted, no audit row is touched. This migration runs after
-- `20261214151831_restore_archives`, which creates the six archives with their full-copy triggers wherever they are
-- missing, so it finds them on every database:
--
-- - production (`main`, the archives with their rows; the operator step of the runbook hub-storage section 8 marks
--   `20261214104832_drop_unneeded_archives` applied, the restore changes nothing): the four triggers change as above,
--   every archived row stays;
-- - DEV and STG (the drop ran, the restore created the archives again, empty): the same;
-- - a release that runs the whole chain without the operator step: the drop removes the archives with their rows, the
--   restore creates them empty, and this migration narrows them.
--
-- The `to_regclass` guards below only keep a run on a schema without an archive harmless.
--
-- Idempotent: each step looks at the catalog first; a second run changes nothing and takes no lock on a live table.
--
-- Locks: no live table is rewritten or scanned. Replacing a trigger function takes no table lock. DROP TRIGGER and
-- CREATE CONSTRAINT TRIGGER hold the ACCESS EXCLUSIVE lock of `context_chunk`, `outbox_receipt` or `request_nonce` for
-- the catalog change, within the runner's `lock_timeout`. The two indexes scan only the archive
-- `context_object_removed` (the metadata of removed objects) under its SHARE lock: the trigger finds an object and the
-- newer checkpoints of its session by them instead of reading the whole archive for every chunk.

CREATE INDEX IF NOT EXISTS context_object_removed_id ON hub.context_object_removed (id);
CREATE INDEX IF NOT EXISTS context_object_removed_session ON hub.context_object_removed (session_id, id)
  WHERE kind = 'context' AND state = 'complete';

DO $do$
BEGIN
  IF pg_catalog.to_regclass('hub.context_chunk_removed') IS NOT NULL THEN
    EXECUTE $sql$
      CREATE OR REPLACE FUNCTION hub.context_chunk_removed() RETURNS trigger
        LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, pg_temp AS $f$
      BEGIN
        IF EXISTS (SELECT 1 FROM hub.context_object_removed r WHERE r.id = OLD.object_id AND r.kind = 'context'
            AND r.state = 'complete' AND r.session_id IS NOT NULL
            AND NOT EXISTS (SELECT 1 FROM hub.context_object o WHERE o.id = r.id)
            AND (EXISTS (SELECT 1 FROM hub.context_object n WHERE n.session_id = r.session_id AND n.kind = 'context'
                  AND n.state = 'complete' AND n.id > r.id)
              OR EXISTS (SELECT 1 FROM hub.context_object_removed n WHERE n.session_id = r.session_id
                  AND n.kind = 'context' AND n.state = 'complete' AND n.id > r.id))) THEN
          RETURN NULL;
        END IF;
        INSERT INTO hub.context_chunk_removed (object_id, chunk_index, ct, sha256)
          VALUES (OLD.object_id, OLD.chunk_index, OLD.ct, OLD.sha256);
        RETURN NULL;
      END
      $f$
    $sql$;
    REVOKE ALL ON FUNCTION hub.context_chunk_removed() FROM PUBLIC;
    IF NOT EXISTS (SELECT 1 FROM pg_catalog.pg_trigger t WHERE t.tgrelid = 'hub.context_chunk'::regclass
        AND t.tgname = 'context_chunk_removed' AND t.tgdeferrable AND t.tginitdeferred) THEN
      DROP TRIGGER IF EXISTS context_chunk_removed ON hub.context_chunk;
      CREATE CONSTRAINT TRIGGER context_chunk_removed AFTER DELETE ON hub.context_chunk
        DEFERRABLE INITIALLY DEFERRED FOR EACH ROW EXECUTE FUNCTION hub.context_chunk_removed();
    END IF;
  END IF;

  IF pg_catalog.to_regclass('hub.metric_sample_removed') IS NOT NULL THEN
    EXECUTE $sql$
      CREATE OR REPLACE FUNCTION hub.metric_sample_removed() RETURNS trigger
        LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, pg_temp AS $f$
      DECLARE
        bucket timestamptz := pg_catalog.to_timestamp(pg_catalog.floor(EXTRACT(epoch FROM OLD.ts) / 300) * 300);
      BEGIN
        IF (OLD.entity_kind <> 'workvm' OR OLD.state IS NULL OR OLD.state IN ('starting', 'running'))
            AND OLD.received_at < bucket + pg_catalog.make_interval(secs => 21600)
            AND EXISTS (SELECT 1 FROM hub.metric_rollup r WHERE r.entity_kind = OLD.entity_kind
              AND r.entity_id = OLD.entity_id AND r.ts = bucket) THEN
          RETURN NULL;
        END IF;
        INSERT INTO hub.metric_sample_removed (entity_kind, entity_id, ts, device_id, cpu_ratio, mem_used_bytes, mem_limit_bytes, disk_used_bytes, disk_limit_bytes, net_rx_bytes, net_tx_bytes, uptime_seconds, reachable, state, free_vm_slots, free_mem_bytes, received_at, session_id, cpus, guest_mem_total_bytes, guest_mem_available_bytes, mem_reserve_bytes, swap_total_bytes, mem_psi_some_avg10, mem_psi_some_avg60, mem_psi_full_avg10, mem_psi_full_avg60, oom_kills, mem_state, mem_alarms, cpu_busy_ratio, cpu_job_busy_ratio, cpu_psi_some_avg10, cpu_psi_some_total_usec, load1, cpu_probe)
          VALUES (OLD.entity_kind, OLD.entity_id, OLD.ts, OLD.device_id, OLD.cpu_ratio, OLD.mem_used_bytes, OLD.mem_limit_bytes, OLD.disk_used_bytes, OLD.disk_limit_bytes, OLD.net_rx_bytes, OLD.net_tx_bytes, OLD.uptime_seconds, OLD.reachable, OLD.state, OLD.free_vm_slots, OLD.free_mem_bytes, OLD.received_at, OLD.session_id, OLD.cpus, OLD.guest_mem_total_bytes, OLD.guest_mem_available_bytes, OLD.mem_reserve_bytes, OLD.swap_total_bytes, OLD.mem_psi_some_avg10, OLD.mem_psi_some_avg60, OLD.mem_psi_full_avg10, OLD.mem_psi_full_avg60, OLD.oom_kills, OLD.mem_state, OLD.mem_alarms, OLD.cpu_busy_ratio, OLD.cpu_job_busy_ratio, OLD.cpu_psi_some_avg10, OLD.cpu_psi_some_total_usec, OLD.load1, OLD.cpu_probe);
        RETURN NULL;
      END
      $f$
    $sql$;
    REVOKE ALL ON FUNCTION hub.metric_sample_removed() FROM PUBLIC;
  END IF;

  IF EXISTS (SELECT 1 FROM pg_catalog.pg_trigger t WHERE t.tgrelid = 'hub.outbox_receipt'::regclass
      AND t.tgname = 'outbox_receipt_removed') THEN
    DROP TRIGGER outbox_receipt_removed ON hub.outbox_receipt;
  END IF;
  DROP FUNCTION IF EXISTS hub.outbox_receipt_removed();

  IF EXISTS (SELECT 1 FROM pg_catalog.pg_trigger t WHERE t.tgrelid = 'hub.request_nonce'::regclass
      AND t.tgname = 'request_nonce_removed') THEN
    DROP TRIGGER request_nonce_removed ON hub.request_nonce;
  END IF;
  DROP FUNCTION IF EXISTS hub.request_nonce_removed();
END
$do$;
